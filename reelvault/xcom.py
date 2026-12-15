"""X (Twitter) home-timeline discovery and retrieval.

X's current web client is a Relay app served from `abs.twimg.com/x-web/`. Two
things differ from the Meta platforms:

* persisted query ids live in JS chunks as ``params:{id:`...`,name:`...`}``
  written with **backtick** template literals, not quotes
* GraphQL needs the public web bearer token *plus* the ``ct0`` cookie echoed
  back as the ``x-csrf-token`` header

The timeline schema is also new: media hangs off ``media_entities2`` as
``ApiMediaEntity`` rather than the old ``legacy.extended_entities``.

Cookie values are never logged.
"""

import gzip
import http.cookiejar
import json
import logging
import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .session import AuthError

log = logging.getLogger(__name__)

HOME_URL = 'https://x.com/home'
GRAPHQL = 'https://x.com/i/api/graphql/{qid}/{name}'
ASSET_BASE = 'https://abs.twimg.com/x-web/x-web/'

USER_AGENT = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/131.0.0.0 Safari/537.36')

# Public web bearer. Not a secret and not account-specific; X rejects GraphQL
# calls that omit it.
BEARER = ('AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D'
          '1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA')

REQUIRED_COOKIES = ('auth_token', 'ct0')

ENTRY_RE = re.compile(r'https://abs\.twimg\.com/x-web/x-web/entry-client-[A-Za-z0-9]+\.js')
CHUNK_RE = re.compile(r'"(assets/[A-Za-z0-9._/-]+\.js)"')
PARAMS_RE = re.compile(
    r'params:\{id:`([^`]+)`,metadata:\{\},name:`([^`]+)`,operationKind:`query`')

# Relay provider flags the timeline query declares.
PROVIDERS = (
    'xclientsfeaturesappviewerisloggedin',
    'replydownvoteenabled',
    'xclientsfeaturestweetcomponentspostctapostctafetchenabled',
    'xclientsfeaturestweetcomponentsgrokanalyzepost',
    'timelineuserbioautotranslation',
    'xclientsfeaturestranslationgroktranslatedpostenabled',
    'xclientsfeaturestranslationnoteautotranslationenabled',
    'xclientsfeaturestweetliveeventpostcontextliveeventpostcontextenabled',
    'xclientsfeaturestweetsportspostcontextenabled',
)

STATUS_RE = re.compile(r'^(https://x\.com/([^/]+)/status/(\d+))')


def iter_dicts(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from iter_dicts(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from iter_dicts(v)


class XSession:
    def __init__(self, cookie_path):
        self.cookie_path = str(cookie_path)
        self.jar = self._load_cookies(self.cookie_path)
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))
        self.ct0 = self._cookie('ct0')
        self._query_ids = None

    @staticmethod
    def _load_cookies(path):
        jar = http.cookiejar.MozillaCookieJar(path)
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
        except FileNotFoundError:
            raise AuthError(f'Cookie file not found: {path}')
        except http.cookiejar.LoadError as exc:
            raise AuthError(f'Cookie file is not in Netscape/cookies.txt format: {path} ({exc})')
        names = {c.name for c in jar if 'x.com' in (c.domain or '')
                 or 'twitter.com' in (c.domain or '')}
        missing = [n for n in REQUIRED_COOKIES if n not in names]
        if missing:
            raise AuthError(
                f'Cookie file is missing required X cookie(s): {", ".join(missing)}. '
                'Export cookies.txt again while logged in to x.com.')
        log.info('Loaded %d X cookies', len(names))
        return jar

    def _cookie(self, name):
        for c in self.jar:
            if c.name == name:
                return c.value
        raise AuthError(f'Cookie {name} not present')

    def _raw(self, url, accept='*/*'):
        req = urllib.request.Request(url, headers={
            'User-Agent': USER_AGENT, 'Accept': accept,
            'Accept-Language': 'en-US,en;q=0.9', 'Accept-Encoding': 'gzip',
        })
        try:
            r = self.opener.open(req, timeout=60)
            raw, code = r.read(), r.getcode()
        except urllib.error.HTTPError as exc:
            raw, code = exc.read(), exc.code
        except urllib.error.URLError as exc:
            raise AuthError(f'Network error contacting X: {exc.reason}')
        if raw[:2] == b'\x1f\x8b':
            try:
                raw = gzip.decompress(raw)
            except OSError:
                pass
        return code, raw.decode('utf-8', 'replace')

    # -- auth / query ids -------------------------------------------------

    def authenticate(self):
        """Confirm the session is logged in by issuing the timeline query."""
        qid = self.query_id('HomeTimeline')
        data = self.post_graphql(qid, 'HomeTimeline', self.timeline_vars(count=1))
        home = (data.get('data') or {}).get('home')
        if not home:
            raise AuthError(
                'X returned no home timeline. The cookies are expired or invalid; '
                'export a fresh cookies.txt from a logged-in browser session.')
        log.info('Authenticated to X (timeline id %s)',
                 (home.get('home_timeline_urt') or {}).get('id'))
        return data

    def query_id(self, name):
        """Scrape a persisted query id out of the x-web JS chunks."""
        if self._query_ids and name in self._query_ids:
            return self._query_ids[name]
        code, html = self._raw(HOME_URL, 'text/html')
        if code != 200:
            raise AuthError(f'x.com/home returned HTTP {code}')
        m = ENTRY_RE.search(html)
        if not m:
            raise AuthError('Could not find X\'s entry-client bundle; the site layout changed.')
        code, entry = self._raw(m.group(0))
        chunks = sorted(set(CHUNK_RE.findall(entry)))
        log.info('Scanning %d X JS chunks for persisted query ids', len(chunks))

        found = {}

        def scan(rel):
            if name in found:
                return
            try:
                c, body = self._raw(ASSET_BASE + rel)
            except AuthError:
                return
            if c != 200:
                return
            for qid, op in PARAMS_RE.findall(body):
                found[op] = qid

        with ThreadPoolExecutor(10) as ex:
            list(ex.map(scan, chunks))

        self._query_ids = found
        if name not in found:
            raise AuthError(
                f'Could not find the persisted query id for {name} in X\'s JS chunks. '
                'X has probably renamed or retired the query.')
        log.info('Resolved %s -> %s', name, found[name])
        return found[name]

    @staticmethod
    def timeline_vars(count=20, cursor=None):
        v = {
            'count': count, 'cursor': cursor, 'enableRanking': True,
            'requestContext': 'launch', 'seenTweetIds': [], 'tag': None, 'topicIds': [],
        }
        for p in PROVIDERS:
            v[f'__relay_internal__pv__{p}relayprovider'] = (
                p == 'xclientsfeaturesappviewerisloggedin')
        return v

    def post_graphql(self, qid, name, variables):
        url = GRAPHQL.format(qid=qid, name=name)
        headers = {
            'User-Agent': USER_AGENT, 'Accept': '*/*',
            'Accept-Language': 'en-US,en;q=0.9', 'Accept-Encoding': 'gzip',
            'Authorization': 'Bearer ' + BEARER,
            'x-csrf-token': self.ct0,
            'x-twitter-auth-type': 'OAuth2Session',
            'x-twitter-active-user': 'yes',
            'x-twitter-client-language': 'en',
            'Referer': HOME_URL, 'Origin': 'https://x.com',
            'Content-Type': 'application/json',
        }
        body = json.dumps({'variables': variables, 'queryId': qid}).encode()
        req = urllib.request.Request(url, data=body, headers=headers, method='POST')
        try:
            r = self.opener.open(req, timeout=90)
            raw, code = r.read(), r.getcode()
        except urllib.error.HTTPError as exc:
            raw, code = exc.read(), exc.code
        except urllib.error.URLError as exc:
            raise AuthError(f'Network error during X GraphQL request: {exc.reason}')
        if raw[:2] == b'\x1f\x8b':
            raw = gzip.decompress(raw)
        text = raw.decode('utf-8', 'replace')
        if code == 429:
            raise AuthError('X is rate-limiting this session (HTTP 429). Wait and retry.')
        if code in (401, 403):
            raise AuthError(
                f'X rejected the request (HTTP {code}). Cookies are likely expired — '
                'export a fresh cookies.txt from a logged-in browser session.')
        if code != 200:
            raise AuthError(f'X GraphQL request failed with HTTP {code}')
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise AuthError(f'Could not parse X GraphQL response: {exc}')
        if data.get('errors') and not data.get('data'):
            msg = (data['errors'][0] or {}).get('message')
            raise AuthError(f'X GraphQL error: {str(msg)[:200]}')
        return data


def _status_url(expanded):
    m = STATUS_RE.match(expanded or '')
    return (m.group(1), m.group(2), m.group(3)) if m else (None, None, None)


class XDiscoverer:
    """Finds video posts in the authenticated home timeline."""

    def __init__(self, session):
        self.session = session
        self.qid = None

    def home_videos(self, limit=2, max_pages=5):
        if self.qid is None:
            self.qid = self.session.query_id('HomeTimeline')
        cursor, seen, produced, page = None, set(), 0, 0

        while produced < limit and page < max_pages:
            page += 1
            data = self.session.post_graphql(
                self.qid, 'HomeTimeline', self.session.timeline_vars(20, cursor))
            next_cursor, kinds = None, {}

            for node in iter_dicts(data):
                if node.get('__typename') == 'TimelineTimelineCursor' \
                        and node.get('cursor_type') == 'Bottom':
                    next_cursor = node.get('value')
                if node.get('__typename') != 'ApiMediaEntity':
                    continue
                kind = node.get('type')
                kinds[kind] = kinds.get(kind, 0) + 1
                if kind not in ('video', 'animated_gif'):
                    continue
                url, handle, tid = _status_url(node.get('expanded_url'))
                if not url or tid in seen:
                    continue
                seen.add(tid)
                info = node.get('original_info') or {}
                yield {
                    'post_id': f'x_{tid}',
                    'platform': 'x',
                    'type': 'video',
                    'permalink': url,
                    'created_at': None,
                    'actor': {'name': f'@{handle}', 'username': handle,
                              'url': f'https://x.com/{handle}/'},
                    'text': None,
                    'photos': [],
                    # yt-dlp is pointed at the status page: the timeline payload
                    # carries no playable variant URLs (ext_playlists is empty).
                    'videos': [{'id': node.get('id_str'), 'url': url,
                                'width': info.get('width'), 'height': info.get('height')}],
                    'links': [],
                    'attachment_styles': [kind],
                    'sponsored': False,
                    'source': 'home',
                }
                produced += 1
                if produced >= limit:
                    return
            log.info('X home page %d: media %s', page, kinds or '{}')
            cursor = next_cursor
            if not cursor:
                log.info('No further cursor; stopping')
                break
