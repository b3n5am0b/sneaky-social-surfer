"""Cookie storage.

The cookies the user pastes here are live session credentials: a leaked
Instagram ``sessionid`` grants full account access with no MFA prompt. So:

* files are written 0600 inside a 0700 directory;
* nothing in this module ever returns, logs or echoes a cookie *value*;
* ``redact`` exists so subprocess argv and error strings can be logged safely.

A paste is also normalised on the way in. Browser extensions emit HttpOnly
cookies as ``#HttpOnly_.instagram.com<TAB>...``, and Python's MozillaCookieJar
treats any line starting with ``#`` as a comment -- so an unmodified export
silently loses ``sessionid``, which is HttpOnly, and the session looks logged
out for no visible reason.
"""

import logging
import os
import re
import tempfile
from pathlib import Path

from .platforms import facebook_session, instagram_session, reddit_api

log = logging.getLogger(__name__)

NETSCAPE_HEADER = '# Netscape HTTP Cookie File\n'

HTTP_ONLY_PREFIX = '#HttpOnly_'

# Which cookie domains belong to which platform. X and TikTok are listed so a
# combined paste routes them to a file now and their adapters can be added
# later without the user re-exporting anything.
DOMAIN_MAP = {
    'reddit': ('reddit.com', 'redd.it'),
    'instagram': ('instagram.com', 'cdninstagram.com'),
    'facebook': ('facebook.com', 'fb.com', 'fbcdn.net', 'messenger.com'),
    'x': ('x.com', 'twitter.com'),
    'tiktok': ('tiktok.com',),
    'youtube': ('youtube.com', 'youtu.be', 'googlevideo.com'),
}

# Cookie names that prove a logged-in session, taken from the platform modules
# so there is one source of truth. ``any`` platforms need one of the names;
# the rest need all of them.
REQUIRED_ALL = {
    'instagram': instagram_session.REQUIRED_COOKIES,
    'facebook': facebook_session.REQUIRED_COOKIES,
}
REQUIRED_ANY = {
    'reddit': reddit_api.REQUIRED_ANY,
    # Either name identifies a signed-in Google session; which one you get
    # depends on whether the export came from a __Secure- aware browser.
    'youtube': ('SID', '__Secure-3PSID'),
}


class CookieError(ValueError):
    """The pasted text is not a usable cookies.txt."""


def redact(text, *paths):
    """Make a string safe to log: cookie file paths become ``<cookies.txt>``."""
    out = str(text)
    for path in paths:
        if path:
            out = out.replace(str(path), '<cookies.txt>')
    # The lookbehind stops an already-redacted '<cookies.txt>' being wrapped again.
    return re.sub(r'(?<!<)[\w./-]*cookies[\w.-]*\.txt', '<cookies.txt>', out)


def mask(value, keep=4):
    """Mask an account id for logging. Never used on cookie values."""
    s = str(value or '')
    return f'{s[:keep]}...{s[-2:]}' if len(s) > keep + 4 else '(hidden)'


def platform_for_domain(domain):
    """Map a cookie domain onto a platform name, or None."""
    host = (domain or '').lstrip('.').lower()
    for platform, suffixes in DOMAIN_MAP.items():
        if any(host == s or host.endswith('.' + s) for s in suffixes):
            return platform
    return None


def parse(text):
    """Split a Netscape cookies.txt into (platform -> list of lines).

    Unknown domains are dropped rather than written somewhere arbitrary.
    """
    if not text or not text.strip():
        raise CookieError('The pasted cookie file is empty.')

    by_platform, seen_tabs = {}, 0
    for raw in text.splitlines():
        line = raw.strip('\r\n')
        if line.startswith(HTTP_ONLY_PREFIX):
            line = line[len(HTTP_ONLY_PREFIX):]
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        fields = line.split('\t')
        if len(fields) < 7:
            # Some exports use runs of spaces instead of tabs.
            fields = re.split(r'\s{1,}', stripped)
            if len(fields) < 7:
                continue
            line = '\t'.join(fields[:6] + ['\t'.join(fields[6:])])
        seen_tabs += 1
        platform = platform_for_domain(fields[0])
        if platform:
            by_platform.setdefault(platform, []).append(line)

    if not seen_tabs:
        raise CookieError(
            'That does not look like a Netscape cookies.txt file (no tab-separated cookie '
            'lines found). Export it with a "Get cookies.txt" style browser extension.')
    if not by_platform:
        raise CookieError(
            'The file parsed, but none of its cookies belong to a platform Sneaky Social Surfer '
            f'knows: {", ".join(sorted(DOMAIN_MAP))}.')
    return by_platform


def missing_cookies(platform, lines):
    """Required cookie names absent from these lines. Names only, no values."""
    names = set()
    for line in lines:
        fields = line.split('\t')
        if len(fields) >= 6:
            names.add(fields[5])
    required_any = REQUIRED_ANY.get(platform)
    if required_any:
        return [] if names & set(required_any) else [' or '.join(required_any)]
    return [n for n in REQUIRED_ALL.get(platform, ()) if n not in names]


class CookieStore:
    """One cookies.txt per platform, under ``<vault>/cookies/``."""

    def __init__(self, cookie_dir):
        self.dir = Path(cookie_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)

    def path(self, platform):
        return self.dir / f'{platform}.txt'

    def exists(self, platform):
        path = self.path(platform)
        return path.exists() and path.stat().st_size > 0

    def info(self, platform):
        """Metadata only -- cookie count and mtime, never any value."""
        path = self.path(platform)
        if not path.exists():
            return {'present': False, 'cookie_count': 0, 'updated_at': None}
        lines = [
            ln for ln in path.read_text(encoding='utf-8', errors='replace').splitlines()
            if ln.strip() and not ln.strip().startswith('#')
        ]
        return {
            'present': bool(lines),
            'cookie_count': len(lines),
            'updated_at': int(path.stat().st_mtime),
        }

    def _write_lines(self, platform, lines):
        path = self.path(platform)
        # Write via a private temp file in the same directory so a reader never
        # sees a half-written credential file, and the final file is never
        # world-readable even for an instant.
        fd, tmp = tempfile.mkstemp(dir=str(self.dir), prefix=f'.{platform}.', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                fh.write(NETSCAPE_HEADER)
                fh.write('# Written by Sneaky Social Surfer. Do not share.\n')
                fh.write('\n'.join(lines) + '\n')
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        log.info('Stored %d %s cookie(s) in <cookies.txt>', len(lines), platform)
        return len(lines)

    def write(self, platform, text):
        """Store one platform's cookies from a paste.

        The paste is filtered by domain, so pasting a combined export into a
        single platform's box still does the right thing.
        """
        by_platform = parse(text)
        lines = by_platform.get(platform)
        if not lines:
            found = ', '.join(sorted(by_platform))
            raise CookieError(
                f'No {platform} cookies in that file (found: {found}). Export cookies.txt '
                f'while logged in to {DOMAIN_MAP[platform][0]}.')
        missing = missing_cookies(platform, lines)
        count = self._write_lines(platform, lines)
        return {'platform': platform, 'cookie_count': count, 'missing': missing}

    def write_combined(self, text):
        """Store every platform found in one combined paste or upload."""
        results = []
        for platform, lines in sorted(parse(text).items()):
            if platform not in REQUIRED_ALL and platform not in REQUIRED_ANY:
                log.info('Skipping %d %s cookie(s): no adapter in v1', len(lines), platform)
                continue
            missing = missing_cookies(platform, lines)
            count = self._write_lines(platform, lines)
            results.append({'platform': platform, 'cookie_count': count, 'missing': missing})
        if not results:
            raise CookieError(
                'That file had no cookies for Reddit, Instagram or Facebook.')
        return results

    def delete(self, platform):
        self.path(platform).unlink(missing_ok=True)
