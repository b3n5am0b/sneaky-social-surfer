"""Authenticated Instagram session built from a browser-exported cookies.txt.

Instagram's web client ("Polaris") is a Relay application much like Facebook's
Comet, but with three differences that matter here:

* persisted-query modules are suffixed ``_instagramRelayOperation`` rather than
  ``_facebookRelayOperation``
* requests go to ``/graphql/query`` and need an ``X-IG-App-ID`` header
* responses are plain single-document JSON -- no @defer/@stream stitching

The legacy ``/api/v1/...`` REST endpoints are *not* usable from a plain web
session any more: they either return the SPA HTML shell or HTTP 429, so this
module does not rely on them.

Cookie *values* are never logged or included in any output produced here.
"""

import gzip
import http.cookiejar
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
import zlib

from ..errors import AuthError, ChallengeRequired, RateLimited, SchemaError

log = logging.getLogger(__name__)

HOME_URL = 'https://www.instagram.com/'
GRAPHQL_URL = 'https://www.instagram.com/graphql/query'

USER_AGENT = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/131.0.0.0 Safari/537.36')

# Public web app id. Not a secret and not account-specific, but Instagram
# rejects GraphQL calls that omit it.
IG_APP_ID = '936619743392459'

# Cookies that must be present for a logged-in session.
REQUIRED_COOKIES = ('sessionid', 'ds_user_id')

# Instagram registers persisted queries under this suffix.
DOC_TEMPLATE_RE = re.compile(
    r'__d\("([A-Za-z0-9_]+)_instagramRelayOperation",\[\],\(?function'
    r'\([^)]*\)\{\s*\w+\.exports="(\d+)"')

JS_BUNDLE_RE = re.compile(r'https://static\.cdninstagram\.com/rsrc\.php/[^"\s\\]+?\.js')

PROVIDER_RE = re.compile(r'(__relay_internal__pv__[A-Za-z0-9]*relayprovider)":(true|false)')


class IGSessionTokens:
    """Per-session tokens scraped from the logged-in homepage."""

    def __init__(self, html):
        self.fb_dtsg = self._first(html, [
            r'"DTSGInitialData",\[\],\{"token":"([^"]+)"',
            r'"DTSGInitData",\[\],\{"token":"([^"]+)"',
        ])
        self.lsd = self._first(html, [r'"LSD",\[\],\{"token":"([^"]+)"'])
        self.rev = self._first(html, [r'"__spin_r":(\d+)', r'"rollout_hash":"?(\d+)'])
        self.spin_b = self._first(html, [r'"__spin_b":"([^"]+)"'], required=False) or 'trunk'
        self.spin_t = self._first(html, [r'"__spin_t":(\d+)'], required=False) or '0'
        self.hsi = self._first(html, [r'"hsi":"(\d+)"'], required=False) or ''

    @staticmethod
    def _first(html, patterns, required=True):
        for pat in patterns:
            m = re.search(pat, html, re.S)
            if m:
                return m.group(1)
        if required:
            raise AuthError(
                'Could not extract a required session token from the Instagram homepage. '
                'The page layout likely changed, or the session is not fully logged in.')
        return None


class InstagramSession:
    """Thin authenticated HTTP client for instagram.com."""

    def __init__(self, cookie_path):
        self.cookie_path = str(cookie_path)
        self.jar = self._load_cookies(self.cookie_path)
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))
        self.user_id = self._cookie('ds_user_id')
        self.device_id = self._cookie('ig_did', required=False) or ''
        self.username = None
        self.tokens = None
        self.providers = {}
        self._home_html = None
        self._doc_ids = None
        self._scanned_all = False

    # -- cookies ---------------------------------------------------------

    @staticmethod
    def _load_cookies(path):
        jar = http.cookiejar.MozillaCookieJar(path)
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
        except FileNotFoundError:
            raise AuthError(f'Cookie file not found: {path}') from None
        except http.cookiejar.LoadError as exc:
            raise AuthError(
                f'Cookie file is not in Netscape/cookies.txt format: {path} ({exc}). '
                'Export it again with a "Get cookies.txt" style browser extension.') from exc

        names = {c.name for c in jar if 'instagram.com' in (c.domain or '')}
        missing = [n for n in REQUIRED_COOKIES if n not in names]
        if missing:
            raise AuthError(
                f'Cookie file is missing required Instagram cookie(s): {", ".join(missing)}. '
                'Export cookies.txt again while logged in to instagram.com.')
        log.info('Loaded %d Instagram cookies (%s)', len(names), ', '.join(sorted(names)))
        return jar

    def _cookie(self, name, required=True):
        for c in self.jar:
            if c.name == name:
                return c.value
        if required:
            raise AuthError(f'Cookie {name} not present')
        return None

    # -- HTTP ------------------------------------------------------------

    def _headers(self, extra=None):
        h = {
            'User-Agent': USER_AGENT,
            'Accept': ('text/html,application/xhtml+xml,application/xml;q=0.9,'
                       'image/avif,image/webp,*/*;q=0.8'),
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept-Encoding': 'gzip, deflate',
            'Sec-Fetch-Dest': 'document',
            'Sec-Fetch-Mode': 'navigate',
            'Sec-Fetch-Site': 'none',
            'Upgrade-Insecure-Requests': '1',
        }
        if extra:
            h.update(extra)
        return h

    @staticmethod
    def _decode(raw, resp):
        enc = (resp.headers.get('Content-Encoding') or '').lower()
        if raw[:2] == b'\x1f\x8b' or enc == 'gzip':
            try:
                raw = gzip.decompress(raw)
            except OSError:
                pass
        elif enc == 'deflate':
            try:
                raw = zlib.decompress(raw)
            except zlib.error:
                raw = zlib.decompress(raw, -zlib.MAX_WBITS)
        return raw.decode('utf-8', 'replace')

    def get(self, url, extra_headers=None):
        req = urllib.request.Request(url, headers=self._headers(extra_headers))
        try:
            resp = self.opener.open(req, timeout=60)
            return resp.getcode(), resp.geturl(), self._decode(resp.read(), resp)
        except urllib.error.HTTPError as exc:
            return exc.code, url, self._decode(exc.read(), exc)
        except urllib.error.URLError as exc:
            raise AuthError(f'Network error contacting Instagram: {exc.reason}') from exc

    def post_graphql(self, friendly_name, doc_id, variables, referer=HOME_URL):
        """POST a persisted GraphQL query and return the decoded JSON document."""
        if self.tokens is None:
            raise AuthError('Session not authenticated; call authenticate() first')
        t = self.tokens
        form = {
            'av': self.user_id,
            '__d': 'www',
            '__user': '0',
            '__a': '1',
            '__req': 'a',
            '__ccg': 'EXCELLENT',
            'dpr': '1',
            '__rev': t.rev,
            '__s': '::',
            '__hsi': t.hsi,
            '__comet_req': '7',
            'fb_dtsg': t.fb_dtsg,
            'jazoest': '0',
            'lsd': t.lsd,
            '__spin_r': t.rev,
            '__spin_b': t.spin_b,
            '__spin_t': t.spin_t,
            'fb_api_caller_class': 'RelayModern',
            'fb_api_req_friendly_name': friendly_name,
            'variables': json.dumps(variables, separators=(',', ':')),
            'server_timestamps': 'true',
            'doc_id': str(doc_id),
        }
        headers = {
            'User-Agent': USER_AGENT,
            'Accept': '*/*',
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept-Encoding': 'gzip, deflate',
            'Content-Type': 'application/x-www-form-urlencoded',
            'Origin': 'https://www.instagram.com',
            'Referer': referer,
            'X-CSRFToken': self._cookie('csrftoken', required=False) or '',
            'X-IG-App-ID': IG_APP_ID,
            'X-FB-LSD': t.lsd,
            'X-FB-Friendly-Name': friendly_name,
            'X-ASBD-ID': '359341',
            'Sec-Fetch-Dest': 'empty',
            'Sec-Fetch-Mode': 'cors',
            'Sec-Fetch-Site': 'same-origin',
        }
        req = urllib.request.Request(
            GRAPHQL_URL, data=urllib.parse.urlencode(form).encode(), headers=headers)
        try:
            resp = self.opener.open(req, timeout=90)
            body = self._decode(resp.read(), resp)
            code = resp.getcode()
        except urllib.error.HTTPError as exc:
            body, code = self._decode(exc.read(), exc), exc.code
        except urllib.error.URLError as exc:
            raise AuthError(f'Network error during GraphQL request: {exc.reason}') from exc

        if code == 429:
            raise RateLimited(
                'Instagram is rate-limiting this session (HTTP 429). Wait several minutes '
                'before retrying; requesting fewer items per page also helps.')
        if code != 200:
            raise AuthError(f'GraphQL request failed with HTTP {code}')
        if body.lstrip().startswith('<'):
            raise AuthError(
                'Instagram returned an HTML page instead of JSON for a GraphQL request. '
                'The session is probably logged out, or the persisted query id has been '
                'retired.')

        # Instagram answers with one JSON document; be tolerant of a trailing
        # newline-delimited chunk anyway.
        try:
            data = json.loads(body.split('\n', 1)[0])
        except json.JSONDecodeError as exc:
            raise AuthError(f'Could not parse Instagram GraphQL response: {exc}') from exc

        errors = data.get('errors')
        if errors:
            first = errors[0] if isinstance(errors, list) and errors else errors
            msg = (first or {}).get('message') if isinstance(first, dict) else str(first)
            raise AuthError(f'Instagram GraphQL error: {str(msg)[:200]}')
        return data

    # -- auth ------------------------------------------------------------

    def authenticate(self):
        """Fetch the homepage, verify we are logged in and scrape session state."""
        code, final_url, html = self.get(HOME_URL)
        if code == 429:
            raise RateLimited(
                'Instagram is rate-limiting this session (HTTP 429). Wait several minutes '
                'and try again.')
        if code != 200:
            raise AuthError(f'Instagram homepage returned HTTP {code}')

        lowered = final_url.lower()
        if 'challenge' in lowered:
            raise ChallengeRequired(
                'Instagram redirected to a security challenge. Resolve it in a normal '
                'browser, then export cookies.txt again. (This tool will not try to '
                'bypass it.)')
        if 'accounts/login' in lowered:
            raise AuthError(
                f'Instagram redirected to {final_url.split("?")[0]} — cookies are expired '
                'or invalid. Export a fresh cookies.txt from a logged-in browser.')

        m = re.search(r'"xdt_viewer":\{"user":\{"username":"([^"]*)","id":"(\d+)"', html)
        if not m:
            m2 = re.search(r'"appScopedIdentity":"(\d+)"', html)
            if not m2 or m2.group(1) == '0':
                raise AuthError(
                    'Instagram served a logged-out page. The cookies are expired or invalid; '
                    'export a fresh cookies.txt from a logged-in browser session.')
            viewer_id = m2.group(1)
        else:
            self.username = m.group(1)
            viewer_id = m.group(2)

        if viewer_id != self.user_id:
            log.warning('Session user id does not match the ds_user_id cookie; '
                        'using the session one.')
            self.user_id = viewer_id

        if re.search(r'/challenge/|"checkpoint_url"', html):
            raise ChallengeRequired(
                'Instagram is showing a security checkpoint for this session. Resolve it in '
                'a normal browser, then export cookies.txt again. (This tool will not try to '
                'bypass it.)')

        self.tokens = IGSessionTokens(html)
        self.providers = {k: v == 'true' for k, v in PROVIDER_RE.findall(html)}
        self._home_html = html
        uid = self.user_id or ''
        log.info('Authenticated as user id %s',
                 f'{uid[:4]}...{uid[-2:]}' if len(uid) > 8 else '(hidden)')
        log.info('Scraped %d Relay provider flags', len(self.providers))
        return html

    @property
    def home_html(self):
        if self._home_html is None:
            self.authenticate()
        return self._home_html

    def provider_vars(self, names):
        """Build the ``__relay_internal__pv__*`` variables a query declares.

        Flags absent from the homepage payload default to False, which is what
        Relay sends for an unset gatekeeper.
        """
        out = {}
        for name in names:
            key = f'__relay_internal__pv__{name}relayprovider'
            out[key] = self.providers.get(key, False)
        return out

    # -- persisted query ids ---------------------------------------------

    def discover_doc_ids(self, want=None):
        """Scrape Relay persisted-query ids out of the page's JS bundles.

        Instagram rotates these, so they are resolved at runtime rather than
        hardcoded. Instagram's homepage references several hundred bundles, so
        when ``want`` names the queries the caller actually needs the scan stops
        as soon as they have all been found. Results accumulate in a per-session
        cache.
        """
        want = set(want or ())
        if self._doc_ids is None:
            self._doc_ids = {}
        ops = self._doc_ids
        if want and want.issubset(ops):
            return ops
        if not want and self._scanned_all:
            return ops

        html = self.home_html.replace('\\/', '/')
        urls = sorted(set(JS_BUNDLE_RE.findall(html)))
        log.info('Scanning up to %d JS bundles for persisted query ids', len(urls))
        scanned = 0
        for url in urls:
            try:
                code, _, body = self.get(url, {'Accept': '*/*', 'Sec-Fetch-Dest': 'script',
                                               'Sec-Fetch-Mode': 'no-cors',
                                               'Sec-Fetch-Site': 'cross-site'})
            except AuthError:
                continue
            scanned += 1
            if code != 200:
                continue
            for name, doc_id in DOC_TEMPLATE_RE.findall(body):
                ops[name] = doc_id
            if want and want.issubset(ops):
                break
        else:
            self._scanned_all = True
        log.info('Resolved %d persisted query ids after %d bundle(s)', len(ops), scanned)
        return ops

    def prime_doc_ids(self, mapping):
        """Seed the persisted-query cache from a previous session.

        Added while porting: a cookie rotation builds a new session, and
        re-scanning the bundles from cold costs minutes.
        """
        if mapping:
            self._doc_ids = dict(mapping) | dict(self._doc_ids or {})

    def known_doc_ids(self):
        """The ids resolved so far, for the caller to cache."""
        return dict(self._doc_ids or {})

    def doc_id(self, query_name):
        """Resolve one persisted query id, with a clear error if it is gone."""
        ops = self.discover_doc_ids(want=[query_name])
        doc = ops.get(query_name)
        if not doc:
            raise SchemaError(
                f'Could not find the persisted query id for {query_name} in Instagram\'s '
                'JS bundles. Instagram has probably renamed or retired the query, which '
                'means this part of the tool needs updating.')
        log.info('Resolved %s -> doc_id %s', query_name, doc)
        return doc
