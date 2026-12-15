"""TikTok home-page discovery and retrieval.

Important limitation up front: the supplied cookie file has **no `sessionid`**,
so this is a guest session. There is no personalised "For You" feed to read --
TikTok only personalises for logged-in users.

What is reachable is the item set TikTok server-renders into the home page,
embedded as JSON under ``__UNIVERSAL_DATA_FOR_REHYDRATION__`` →
``webapp.updated-items``. Those are real posts with ids and authors, so a
canonical URL can be built for each and handed to yt-dlp.

The ``/api/recommend/item_list/`` endpoint that would return the real feed
requires TikTok's signed request parameters (``X-Bogus`` / ``_signature``),
which this POC does not attempt to generate.

Cookie values are never logged.
"""

import gzip
import http.cookiejar
import json
import logging
import re
import urllib.error
import urllib.request

from .session import AuthError

log = logging.getLogger(__name__)

HOME_URL = 'https://www.tiktok.com/'
USER_AGENT = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/131.0.0.0 Safari/537.36')

UNIVERSAL_RE = re.compile(
    r'__UNIVERSAL_DATA_FOR_REHYDRATION__[^>]*>(.*?)</script>', re.S)


class TikTokSession:
    def __init__(self, cookie_path):
        self.cookie_path = str(cookie_path)
        self.jar = self._load_cookies(self.cookie_path)
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))
        self.logged_in = any(c.name == 'sessionid' for c in self.jar)

    @staticmethod
    def _load_cookies(path):
        jar = http.cookiejar.MozillaCookieJar(path)
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
        except FileNotFoundError:
            raise AuthError(f'Cookie file not found: {path}')
        except http.cookiejar.LoadError as exc:
            raise AuthError(f'Cookie file is not in Netscape/cookies.txt format: {path} ({exc})')
        names = {c.name for c in jar if 'tiktok.com' in (c.domain or '')}
        if not names:
            raise AuthError(f'Cookie file contains no tiktok.com cookies: {path}')
        log.info('Loaded %d TikTok cookies', len(names))
        return jar

    def get(self, url):
        req = urllib.request.Request(url, headers={
            'User-Agent': USER_AGENT,
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept-Encoding': 'gzip',
            'Referer': HOME_URL,
            'Upgrade-Insecure-Requests': '1',
        })
        try:
            r = self.opener.open(req, timeout=60)
            raw, code, final = r.read(), r.getcode(), r.geturl()
        except urllib.error.HTTPError as exc:
            raw, code, final = exc.read(), exc.code, url
        except urllib.error.URLError as exc:
            raise AuthError(f'Network error contacting TikTok: {exc.reason}')
        if raw[:2] == b'\x1f\x8b':
            try:
                raw = gzip.decompress(raw)
            except OSError:
                pass
        return code, final, raw.decode('utf-8', 'replace')

    def universal_data(self):
        """Fetch the home page and return its embedded JSON scope."""
        code, final, html = self.get(HOME_URL)
        if code != 200:
            raise AuthError(f'TikTok home returned HTTP {code}')
        if '/login' in final or 'captcha-verify' in final:
            raise AuthError(
                f'TikTok redirected to {final.split("?")[0]} — a CAPTCHA or login wall is '
                'in the way. Resolve it in a real browser, then export cookies again. '
                '(This tool will not try to bypass it.)')
        m = UNIVERSAL_RE.search(html)
        if not m:
            raise AuthError(
                'TikTok home page carried no __UNIVERSAL_DATA_FOR_REHYDRATION__ payload. '
                'The page layout changed, or the request was served a bot wall.')
        try:
            return json.loads(m.group(1)).get('__DEFAULT_SCOPE__') or {}
        except json.JSONDecodeError as exc:
            raise AuthError(f'Could not parse TikTok embedded payload: {exc}')

    def authenticate(self):
        scope = self.universal_data()
        ctx = scope.get('webapp.app-context') or {}
        if not self.logged_in:
            log.warning('No TikTok sessionid cookie — operating as a GUEST. '
                        'There is no personalised For You feed for guests.')
        log.info('TikTok reachable (region %s, guest=%s)',
                 ctx.get('clusterRegion') or '?', not self.logged_in)
        return scope


def video_url(author, video_id):
    return f'https://www.tiktok.com/@{author}/video/{video_id}'


def parse_item(item):
    author = (item.get('author') or {})
    handle = author.get('uniqueId') if isinstance(author, dict) else None
    vid = item.get('id')
    if not handle or not vid:
        return None
    video = item.get('video') or {}
    stats = item.get('stats') or {}
    return {
        'post_id': f'tt_{vid}',
        'platform': 'tiktok',
        'type': 'video',
        'permalink': video_url(handle, vid),
        'created_at': int(item.get('createTime') or 0) or None,
        'actor': {'name': author.get('nickname') or handle, 'username': handle,
                  'url': f'https://www.tiktok.com/@{handle}'},
        'text': item.get('desc') or None,
        'photos': [],
        # The embedded payload's playAddr is often blank for guests, so yt-dlp
        # is pointed at the post page and resolves the stream itself.
        'videos': [{'id': video.get('id') or vid, 'url': video_url(handle, vid),
                    'width': video.get('width'), 'height': video.get('height'),
                    'duration': video.get('duration')}],
        'links': [],
        'attachment_styles': ['video'],
        'sponsored': False,
        'source': 'home_embedded',
        'like_count': stats.get('diggCount'),
        'comment_count': stats.get('commentCount'),
    }


class TikTokDiscoverer:
    def __init__(self, session):
        self.session = session

    def home(self, limit=2):
        scope = self.session.authenticate()
        raw_items = scope.get('webapp.updated-items')
        items, skipped = [], 0
        for entry in raw_items if isinstance(raw_items, list) else []:
            # An empty playAddr means TikTok is not serving a video stream for
            # this post to this session -- yt-dlp then finds only the music
            # track and would write an audio file. Skip those.
            if not ((entry.get('video') or {}).get('playAddr') or '').strip():
                skipped += 1
                continue
            parsed = parse_item(entry)
            if parsed:
                items.append(parsed)
            if len(items) >= limit:
                break
        if skipped:
            log.info('Skipped %d embedded item(s) with no playable video stream', skipped)
        log.info('Home page embedded %d usable item(s)', len(items))
        if not items:
            raise AuthError(
                'TikTok home page embedded no playable items. For a guest session this '
                'is expected to be fragile — the real feed needs a logged-in session and '
                "TikTok's signed request parameters.")
        return items
