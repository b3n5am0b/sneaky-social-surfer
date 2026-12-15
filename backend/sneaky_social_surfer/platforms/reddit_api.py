"""Reddit discovery and retrieval.

Reddit is by far the easiest of the platforms here: appending ``.json`` to any
listing URL returns that listing as JSON, with no persisted queries, no tokens
and no HTML scraping. The session cookies are only needed for *personalised*
listings (your own home feed and your custom feeds).

Cookie values are never logged.
"""

import gzip
import html
import http.cookiejar
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request

from ..errors import AuthError, NotFound, RateLimited

log = logging.getLogger(__name__)

BASE = 'https://www.reddit.com'
USER_AGENT = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/131.0.0.0 Safari/537.36')

# Either cookie identifies a logged-in session.
REQUIRED_ANY = ('reddit_session', 'token_v2')

MULTI_RE = re.compile(r'/user/([^/]+)/m/([^/?#]+)', re.I)


class RedditSession:
    def __init__(self, cookie_path):
        self.cookie_path = str(cookie_path)
        self.jar = self._load_cookies(self.cookie_path)
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))
        self.username = None

    @staticmethod
    def _load_cookies(path):
        jar = http.cookiejar.MozillaCookieJar(path)
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
        except FileNotFoundError:
            raise AuthError(f'Cookie file not found: {path}') from None
        except http.cookiejar.LoadError as exc:
            raise AuthError(
                f'Cookie file is not in Netscape/cookies.txt format: {path} ({exc})'
            ) from exc
        names = {c.name for c in jar if 'reddit.com' in (c.domain or '')}
        if not any(n in names for n in REQUIRED_ANY):
            raise AuthError(
                'Cookie file has no Reddit session cookie '
                f'({" or ".join(REQUIRED_ANY)}). Export it again while logged in.')
        log.info('Loaded %d Reddit cookies', len(names))
        return jar

    def get_json(self, path, **params):
        url = path if path.startswith('http') else BASE + path
        if params:
            url += ('&' if '?' in url else '?') + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={
            'User-Agent': USER_AGENT,
            'Accept': 'application/json',
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept-Encoding': 'gzip',
        })
        try:
            resp = self.opener.open(req, timeout=45)
            raw, code = resp.read(), resp.getcode()
        except urllib.error.HTTPError as exc:
            raw, code = exc.read(), exc.code
        except urllib.error.URLError as exc:
            raise AuthError(f'Network error contacting Reddit: {exc.reason}') from exc
        if raw[:2] == b'\x1f\x8b':
            raw = gzip.decompress(raw)
        if code == 429:
            raise RateLimited(
                'Reddit is rate-limiting this session (HTTP 429). Wait and retry.')
        if code == 403:
            raise AuthError(f'Reddit refused {url.split("?")[0]} (HTTP 403). '
                            'Cookies may be expired, or that listing is not public.')
        if code == 404:
            raise NotFound(f'Reddit has no listing at {url.split("?")[0]}.')
        if code != 200:
            raise AuthError(f'Reddit returned HTTP {code} for {url.split("?")[0]}')
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AuthError(f'Could not parse Reddit response as JSON: {exc}') from exc

    def authenticate(self):
        """Confirm the cookies identify a logged-in account."""
        me = self.get_json('/api/me.json')
        data = me.get('data') if isinstance(me, dict) else None
        if not data or not data.get('name'):
            raise AuthError(
                'Reddit served a logged-out response. Cookies are expired or invalid; '
                'export a fresh cookies.txt from a logged-in browser session.')
        self.username = data['name']
        log.info('Authenticated as u/%s', self.username)
        return data

    def list_custom_feeds(self):
        """Discover the account's own custom feeds (multireddits)."""
        feeds = self.get_json('/api/multi/mine.json')
        out = []
        for m in feeds if isinstance(feeds, list) else []:
            d = m.get('data') or {}
            out.append({
                'name': d.get('name'),
                'path': d.get('path'),
                'subreddits': [s.get('name') for s in (d.get('subreddits') or [])],
            })
        return out


# -- normalisation -------------------------------------------------------

def _unescape(url):
    return html.unescape(url or '')


def _gallery_media(post):
    """Collect gallery children in their displayed order."""
    photos, videos = [], []
    meta = post.get('media_metadata') or {}
    items = (post.get('gallery_data') or {}).get('items') or []
    # Fall back to metadata order if gallery_data is absent.
    ids = [i.get('media_id') for i in items] or list(meta)
    for mid in ids:
        entry = meta.get(mid) or {}
        best = entry.get('s') or {}
        if best.get('u'):
            photos.append({'id': mid, 'image_url': _unescape(best['u']),
                           'width': best.get('x'), 'height': best.get('y')})
        elif best.get('mp4'):
            videos.append({'id': mid, 'url': None, 'cdn_url': _unescape(best['mp4'])})
        elif best.get('gif'):
            photos.append({'id': mid, 'image_url': _unescape(best['gif'])})
    return photos, videos


def classify(post):
    if post.get('is_gallery'):
        return 'album'
    if post.get('is_video') or (post.get('secure_media') or {}).get('reddit_video'):
        return 'video'
    hint = post.get('post_hint')
    if hint == 'image':
        return 'photo'
    if hint in ('hosted:video', 'rich:video'):
        return 'video'
    if post.get('url', '').lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.webp')):
        return 'photo'
    if post.get('is_self'):
        return 'text'
    return 'link'


def parse_post(post, source=None):
    """Turn a Reddit post into the shared item shape."""
    pid = post.get('id')
    permalink = BASE + (post.get('permalink') or '')
    kind = classify(post)
    photos, videos, links = [], [], []

    if kind == 'album':
        photos, videos = _gallery_media(post)
    elif kind == 'video':
        rv = (post.get('secure_media') or {}).get('reddit_video') or {}
        videos = [{
            'id': pid,
            # yt-dlp is pointed at the post page: Reddit serves video and audio
            # as separate DASH streams that need merging.
            'url': permalink,
            'cdn_url': _unescape(rv.get('fallback_url')),
            'width': rv.get('width'),
            'height': rv.get('height'),
            'duration': rv.get('duration'),
        }]
    elif kind == 'photo':
        src = ((post.get('preview') or {}).get('images') or [{}])[0].get('source') or {}
        photos = [{'id': pid, 'image_url': _unescape(post.get('url')),
                   'width': src.get('width'), 'height': src.get('height')}]
    elif kind == 'link':
        links = [{'url': post.get('url'), 'title': post.get('title')}]

    return {
        'post_id': f'rd_{pid}',
        'platform': 'reddit',
        'type': kind,
        'permalink': permalink,
        'created_at': int(post.get('created_utc') or 0) or None,
        'actor': {'name': f"u/{post.get('author')}", 'username': post.get('author'),
                  'url': f"{BASE}/user/{post.get('author')}/"},
        'subreddit': post.get('subreddit'),
        'title': post.get('title'),
        'text': post.get('selftext') or None,
        'photos': photos,
        'videos': videos,
        'links': links,
        'attachment_styles': [post.get('post_hint') or kind],
        'sponsored': bool(post.get('promoted')),
        'source': source,
        'like_count': post.get('score'),
        'comment_count': post.get('num_comments'),
    }


def _listing_items(payload, source, limit):
    out = []
    for child in ((payload.get('data') or {}).get('children') or []):
        post = child.get('data') or {}
        if not post.get('id') or post.get('promoted'):
            continue
        out.append(parse_post(post, source))
        if len(out) >= limit:
            break
    return out


class RedditDiscoverer:
    def __init__(self, session):
        self.session = session

    def home(self, limit=3):
        """The personalised home feed.

        ``/best.json`` is the logged-in home listing. An account with no
        subscriptions gets an empty listing there -- which is exactly what the
        website shows too -- so fall back to r/popular, the same thing Reddit
        puts on an empty home page.
        """
        payload = self.session.get_json('/best.json', limit=max(limit, 10))
        items = _listing_items(payload, 'home', limit)
        if items:
            return items
        log.info('Personalised home feed is empty (no subscriptions); '
                 'falling back to r/popular, which is what the site shows there')
        payload = self.session.get_json('/r/popular.json', limit=max(limit, 10))
        return _listing_items(payload, 'home:popular', limit)

    def custom_feed(self, target, limit=3):
        """A named custom feed (multireddit), by name or URL."""
        m = MULTI_RE.search(target or '')
        if m:
            path = f'/user/{m.group(1)}/m/{m.group(2)}/.json'
        else:
            user = self.session.username or (self.session.authenticate() or {}).get('name')
            path = f'/user/{user}/m/{(target or "").strip("/")}/.json'
        log.info('Reading custom feed %s', path)
        payload = self.session.get_json(path, limit=max(limit, 10))
        return _listing_items(payload, 'custom_feed', limit)
