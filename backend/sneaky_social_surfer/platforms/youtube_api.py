"""YouTube discovery, through yt-dlp.

YouTube has no listing format as civil as Reddit's ``.json``, and its InnerTube
API needs a context blob, a rotating key and a per-surface browse id. yt-dlp
already models all of that, is already a dependency here because it does the
downloading, and is maintained against YouTube's churn far more attentively
than this POC could be. So discovery is ``--flat-playlist``: one subprocess
per source, returning ids, titles and thumbnails without touching a single
video stream.

Cookie values are never logged; the cookie path is redacted out of every error.
"""

import json
import logging
import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from ..cookies import redact
from ..errors import AuthError, NotFound, RateLimited

log = logging.getLogger(__name__)

# The surfaces worth pulling. All three need cookies: logged out, YouTube
# serves a generic trending page instead.
FEEDS = {
    'home': 'https://www.youtube.com/',
    'subscriptions': 'https://www.youtube.com/feed/subscriptions',
}

# Shorts are capped at 3 minutes. Anything at or under that which YouTube did
# not explicitly file under /shorts/ is still short enough to prefetch.
SHORT_MAX_SECONDS = 180

RATE_LIMIT_HINTS = ('429', 'too many requests', 'rate-limit')
# yt-dlp's wording for a channel that is not there. Checked after the auth
# hints: a dead session can also produce a 404, and calling that a bad handle
# would have the user delete a channel that was spelled correctly.
NOT_FOUND_HINTS = ('does not exist', 'not found', 'http error 404',
                   'unable to recognize tab page', 'has not uploaded')
AUTH_HINTS = ('sign in', 'login required', 'not a bot', 'cookies are no longer valid',
              'account cookies are invalid')


@contextmanager
def _cookie_copy(cookie_path):
    """Hand yt-dlp a throwaway copy of the cookie jar.

    yt-dlp writes the jar back to --cookies on exit. With the API's health
    check and the worker's fetch both shelling out, two processes end up
    rewriting one file and rotating Google's __Secure-3PSIDTS against each
    other, which kills the session -- YouTube then serves empty personalised
    feeds with no error at all. A copy per call makes that impossible and
    leaves the user's export untouched.
    """
    handle, temp = tempfile.mkstemp(prefix='ytcookies-', suffix='.txt')
    try:
        os.close(handle)
        shutil.copyfile(str(cookie_path), temp)
        os.chmod(temp, 0o600)
        yield temp
    finally:
        Path(temp).unlink(missing_ok=True)


def _run(argv, cookie_path, timeout):
    """Run yt-dlp and return stdout, mapping its failures onto our errors."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise AuthError('YouTube discovery timed out.') from exc

    if proc.returncode != 0:
        detail = redact(proc.stderr.strip().splitlines()[-1] if proc.stderr.strip()
                        else f'yt-dlp exited {proc.returncode}', cookie_path)
        lowered = detail.lower()
        if any(hint in lowered for hint in RATE_LIMIT_HINTS):
            raise RateLimited(f'YouTube is rate-limiting this session: {detail}')
        if any(hint in lowered for hint in AUTH_HINTS):
            raise AuthError(
                f'YouTube rejected the session cookies: {detail}. Export cookies.txt '
                'again from a logged-in browser.')
        if any(hint in lowered for hint in NOT_FOUND_HINTS):
            raise NotFound(f'YouTube has nothing at this address: {detail}')
        raise AuthError(f'YouTube discovery failed: {detail}')
    return proc.stdout


def flat_playlist(cookie_path, url, limit, timeout=120):
    """One listing, without resolving any single video."""
    with _cookie_copy(cookie_path) as jar:
        argv = [
            'yt-dlp', '--cookies', jar,
            '--flat-playlist', '--dump-single-json',
            '--playlist-items', f'1:{max(1, limit)}',
            '--no-warnings', '--ignore-config',
            '--extractor-args', 'youtubetab:approximate_date',
            url,
        ]
        out = _run(argv, cookie_path, timeout)
    try:
        return json.loads(out or '{}')
    except json.JSONDecodeError as exc:
        raise AuthError('YouTube returned a listing this build cannot parse.') from exc


def account_name(cookie_path, timeout=60):
    """The signed-in account's name, used as the health check.

    The subscriptions feed is the cheapest page that only exists for a logged-in
    session: logged out, yt-dlp fails outright rather than quietly serving
    something generic.
    """
    data = flat_playlist(cookie_path, FEEDS['subscriptions'], 5, timeout)
    if not data.get('entries'):
        # yt-dlp exits 0 here: YouTube serves the page shell with no
        # personalised rows rather than refusing, so an empty feed is the only
        # signal that the session is gone.
        raise AuthError(
            'YouTube served an empty subscriptions feed, which means this session is '
            'not signed in. Export cookies.txt again from a logged-in browser.')
    # Not data['title']: on the subscriptions feed that is the literal string
    # "subscriptions", which reads as an account name and is not one.
    return data.get('channel') or data.get('uploader')


def is_short(entry):
    """Shorts get prefetched; everything else is fetched on demand."""
    url = entry.get('url') or ''
    if '/shorts/' in url:
        return True
    duration = entry.get('duration')
    return duration is not None and duration <= SHORT_MAX_SECONDS


def best_thumbnail(entry):
    """The largest thumbnail offered, which is the one worth storing."""
    thumbs = [t for t in (entry.get('thumbnails') or []) if t.get('url')]
    if not thumbs:
        video_id = entry.get('id')
        return f'https://i.ytimg.com/vi/{video_id}/hqdefault.jpg' if video_id else None
    return max(thumbs, key=lambda t: (t.get('width') or 0) * (t.get('height') or 0))['url']


def watch_url(entry):
    """The canonical permalink, never a signed stream URL."""
    url = entry.get('url') or ''
    if url.startswith('http'):
        return url
    video_id = entry.get('id')
    return f'https://www.youtube.com/watch?v={video_id}' if video_id else None
