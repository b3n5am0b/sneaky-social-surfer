"""Authenticated Facebook session built from a browser-exported cookies.txt.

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

from ..errors import AuthError, ChallengeRequired, RateLimited

log = logging.getLogger(__name__)

HOME_URL = 'https://www.facebook.com/'
GRAPHQL_URL = 'https://www.facebook.com/api/graphql/'

USER_AGENT = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/131.0.0.0 Safari/537.36')

# Cookies that must be present for a logged-in session.
REQUIRED_COOKIES = ('c_user', 'xs')

DOC_TEMPLATE_RE = re.compile(
    r'__d\("([A-Za-z0-9_]+)_facebookRelayOperation",\[\],\(?function'
    r'\([^)]*\)\{\s*\w+\.exports="(\d+)"')


class SessionTokens:
    """Per-session tokens scraped from the logged-in homepage."""

    def __init__(self, html):
        self.fb_dtsg = self._first(html, [
            r'"DTSGInitialData".*?"token":"([^"]+)"',
            r'"DTSGInitData".*?"token":"([^"]+)"',
            r'name="fb_dtsg" value="([^"]+)"',
        ])
        self.lsd = self._first(html, [r'"LSD",\[\],\{"token":"([^"]+)"'])
        self.rev = self._first(html, [r'"__spin_r":(\d+)', r'"client_revision":(\d+)'])
        self.spin_b = self._first(html, [r'"__spin_b":"([^"]+)"'], required=False) or 'trunk'
        self.spin_t = self._first(html, [r'"__spin_t":(\d+)'], required=False) or '0'
        self.jazoest = self._first(html, [r'jazoest[=":]+(\d+)'], required=False) or '0'
        self.haste_session = self._first(
            html, [r'"haste_session":"([^"]+)"'], required=False) or ''

    @staticmethod
    def _first(html, patterns, required=True):
        for pat in patterns:
            m = re.search(pat, html, re.S)
            if m:
                return m.group(1)
        if required:
            raise AuthError(
                'Could not extract a required session token from the Facebook homepage. '
                'The page layout likely changed, or the session is not fully logged in.')
        return None


class FacebookSession:
    """Thin authenticated HTTP client for facebook.com."""

    def __init__(self, cookie_path):
        self.cookie_path = str(cookie_path)
        self.jar = self._load_cookies(self.cookie_path)
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar),
            NoRedirectToLogin(),
        )
        self.user_id = self._cookie('c_user')
        self.tokens = None
        self._home_html = None
        self._doc_ids = None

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

        names = {c.name for c in jar if 'facebook.com' in (c.domain or '')}
        missing = [n for n in REQUIRED_COOKIES if n not in names]
        if missing:
            raise AuthError(
                f'Cookie file is missing required Facebook cookie(s): {", ".join(missing)}. '
                'Export cookies.txt again while logged in to facebook.com.')
        log.info('Loaded %d Facebook cookies (%s)', len(names), ', '.join(sorted(names)))
        return jar

    def _cookie(self, name):
        for c in self.jar:
            if c.name == name:
                return c.value
        raise AuthError(f'Cookie {name} not present')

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
            'Sec-Fetch-User': '?1',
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
            raise AuthError(f'Network error contacting Facebook: {exc.reason}') from exc

    def post_graphql(self, friendly_name, doc_id, variables):
        """POST a persisted GraphQL query. Returns the raw (possibly multi-chunk) body."""
        if self.tokens is None:
            raise AuthError('Session not authenticated; call authenticate() first')
        t = self.tokens
        form = {
            'av': self.user_id,
            '__user': self.user_id,
            '__a': '1',
            '__comet_req': '15',
            'fb_dtsg': t.fb_dtsg,
            'jazoest': t.jazoest,
            'lsd': t.lsd,
            '__spin_r': t.rev,
            '__spin_b': t.spin_b,
            '__spin_t': t.spin_t,
            '__rev': t.rev,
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
            'Origin': 'https://www.facebook.com',
            'Referer': HOME_URL,
            'X-FB-Friendly-Name': friendly_name,
            'X-FB-LSD': t.lsd,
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
                'Facebook is rate-limiting this session (HTTP 429). Back off before '
                'retrying.')
        if code != 200:
            raise AuthError(f'GraphQL request failed with HTTP {code}')
        if '"__ar":1' not in body and 'login' in body[:400].lower():
            raise AuthError('Facebook returned a login page for a GraphQL request; '
                            'cookies are likely expired.')
        return body

    # -- auth ------------------------------------------------------------

    def authenticate(self):
        """Fetch the homepage, verify we are logged in and scrape session tokens."""
        code, final_url, html = self.get(HOME_URL)
        if code == 429:
            raise RateLimited(
                'Facebook is rate-limiting this session (HTTP 429). Back off before '
                'retrying.')
        if code != 200:
            raise AuthError(f'Facebook homepage returned HTTP {code}')

        lowered_url = final_url.lower()
        if 'checkpoint' in lowered_url:
            raise ChallengeRequired(
                'Facebook redirected to a security checkpoint. Resolve it in a normal '
                'browser, then export cookies.txt again. (This tool will not try to '
                'bypass it.)')
        if 'login' in lowered_url:
            raise AuthError(
                f'Facebook redirected to {final_url.split("?")[0]} — cookies are expired, '
                'invalid, or the account needs a manual security check in a real browser.')

        m = re.search(r'"USER_ID":"(\d+)"', html)
        if not m or m.group(1) == '0':
            raise AuthError(
                'Facebook served a logged-out page. The cookies are expired or invalid; '
                'export a fresh cookies.txt from a logged-in browser session.')
        if m.group(1) != self.user_id:
            log.warning('Session user id does not match the c_user cookie; using the session one.')
            self.user_id = m.group(1)

        if re.search(r'/checkpoint/|"checkpoint_root"', html):
            raise ChallengeRequired(
                'Facebook is showing a security checkpoint for this session. Resolve it in a '
                'normal browser, then export cookies.txt again. (This tool will not try to '
                'bypass it.)')

        self.tokens = SessionTokens(html)
        self._home_html = html
        uid = self.user_id or ''
        log.info('Authenticated as user id %s',
                 f'{uid[:4]}...{uid[-2:]}' if len(uid) > 8 else '(hidden)')
        return html

    @property
    def home_html(self):
        if self._home_html is None:
            self.authenticate()
        return self._home_html

    # -- persisted query ids ---------------------------------------------

    def prime_doc_ids(self, mapping):
        """Seed the persisted-query cache from a previous session.

        Added while porting: scanning every bundle again after a cookie
        rotation costs minutes for ids that have almost certainly not moved.
        """
        if mapping:
            self._doc_ids = dict(mapping) | dict(self._doc_ids or {})

    def known_doc_ids(self):
        """The ids resolved so far, for the caller to cache."""
        return dict(self._doc_ids or {})

    def _scan_bundles(self, html):
        """Scrape Relay persisted-query ids (doc_id) out of one page's JS bundles."""
        urls = sorted(set(re.findall(
            r'https://static\.xx\.fbcdn\.net/rsrc\.php/[^"\\]+?\.js', html)))
        log.info('Scanning %d JS bundles for persisted query ids', len(urls))
        ops = {}
        for url in urls:
            try:
                code, _, body = self.get(url, {'Accept': '*/*', 'Sec-Fetch-Dest': 'script',
                                               'Sec-Fetch-Mode': 'no-cors',
                                               'Sec-Fetch-Site': 'cross-site'})
            except AuthError:
                continue
            if code != 200:
                continue
            for name, doc_id in DOC_TEMPLATE_RE.findall(body):
                ops[name] = doc_id
        log.info('Resolved %d persisted query ids', len(ops))
        return ops

    def discover_doc_ids(self):
        """The ids referenced by the homepage.

        Facebook rotates these constantly, so they are resolved at runtime
        rather than hardcoded. Results are cached per session; a primed cache
        is trusted, which is the accepted trade for not paying a minutes-long
        rescan on every rebuild.
        """
        if self._doc_ids:
            return self._doc_ids
        self._doc_ids = self._scan_bundles(self.home_html)
        return self._doc_ids

    def doc_ids_from(self, html, want=()):
        """Resolve ids from another page's bundles, merging into the cache.

        Each page loads its own bundles, so a query the homepage never issues
        -- the saved-reels pagination, for one -- is simply not in the
        homepage's set and has to be looked for where it is used.
        """
        known = self._doc_ids or {}
        if want and all(name in known for name in want):
            return known
        self._doc_ids = dict(known) | self._scan_bundles(html)
        return self._doc_ids


class NoRedirectToLogin(urllib.request.HTTPRedirectHandler):
    """Allow redirects but keep the final URL visible for login detection."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, newurl)
