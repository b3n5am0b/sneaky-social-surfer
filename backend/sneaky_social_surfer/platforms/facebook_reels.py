"""Discovery of reels published by a specific creator (profile or Page).

Unlike the news feed, a creator's ``/<handle>/reels/`` tab embeds its first
batch of reels directly in the page's Relay payload, so the initial set needs no
GraphQL pagination at all.

Note that ``gallery-dl`` has no Facebook *reels* extractor (it covers photos,
sets, albums and plain videos only), so reel discovery is done here and the
download is delegated to ``yt-dlp``.
"""

import logging
import re

from ..errors import AuthError, NotFound
from .facebook_feed import iter_dicts

log = logging.getLogger(__name__)

REEL_ID_RE = re.compile(r'/reel/(\d+)')
HANDLE_RE = re.compile(r'^https?://(?:[\w-]+\.)?facebook\.com/([^/?#]+)', re.I)
PROFILE_ID_RE = re.compile(r'profile\.php\?id=(\d+)')


def normalise_handle(target):
    """Accept a bare handle, a profile URL, or a /reels/ URL.

    Accounts with no vanity URL address every tab as ``profile.php?id=N``;
    the following tab hands us plenty of those, so they are kept whole rather
    than rejected.
    """
    target = (target or '').strip()
    if not target:
        raise ValueError('empty creator handle')
    numeric = PROFILE_ID_RE.search(target)
    if numeric:
        return f'profile.php?id={numeric.group(1)}'
    m = HANDLE_RE.match(target)
    handle = m.group(1) if m else target.strip('/')
    # Strip tab suffixes a user may have pasted.
    handle = handle.split('?')[0].split('#')[0]
    if handle.lower() in ('profile.php', 'people'):
        raise ValueError(f'not a usable creator reference: {target}')
    return handle


def reels_url(handle):
    if handle.startswith('profile.php?id='):
        return f'https://www.facebook.com/{handle}&sk=reels'
    return f'https://www.facebook.com/{handle}/reels/'


def extract_reels(html_or_chunks, owner_hint=None):
    """Pull reel descriptors out of a reels-tab payload.

    Accepts either raw HTML (initial page load) or already-parsed GraphQL chunks.
    """
    if isinstance(html_or_chunks, str):
        blobs = re.findall(
            r'<script type="application/json"[^>]*>(.*?)</script>', html_or_chunks, re.S)
        import json
        docs = []
        for blob in blobs:
            try:
                docs.append(json.loads(blob))
            except json.JSONDecodeError:
                continue
    else:
        docs = html_or_chunks

    reels = {}
    for doc in docs:
        for node in iter_dicts(doc):
            if node.get('__typename') != 'Video':
                continue
            vid = node.get('id') or node.get('video_id')
            if not vid:
                continue
            permalink = node.get('permalink_url') or node.get('shareable_url') or ''
            # Only short-form video (reels), not regular page videos.
            if not REEL_ID_RE.search(permalink or ''):
                continue
            if vid in reels:
                continue
            owner = (node.get('owner') or {}).get('name') or owner_hint
            reels[vid] = {
                'post_id': vid,
                'story_id': vid,
                'type': 'reel',
                'permalink': permalink,
                'created_at': node.get('publish_time') or node.get('created_time'),
                'actor': {'name': owner, 'id': (node.get('owner') or {}).get('id'), 'url': None},
                'text': None,
                'photos': [],
                'videos': [{
                    'kind': 'video',
                    'id': vid,
                    'url': permalink,
                    'direct_url': None,
                    'thumbnail_url': None,
                    'duration_ms': node.get('playable_duration_in_ms'),
                    'width': node.get('width'),
                    'height': node.get('height'),
                    'is_live': node.get('is_live_streaming'),
                }],
                'links': [],
                'attachment_styles': ['reel'],
                'sponsored': False,
                'source': 'creator_reels_tab',
            }
    return list(reels.values())


def fetch_reels(session, target, limit=10, owner_hint=None):
    """Read one creator's reels tab. Returns a list, empty if they have none.

    Walking a followed-accounts list means landing on plenty of accounts that
    simply do not post reels, so "none here" is an ordinary result and not an
    error. Only a broken session raises.
    """
    handle = normalise_handle(target)
    url = reels_url(handle)

    code, final_url, body = session.get(url)
    if code == 404:
        raise NotFound(f'Facebook has no page at "{handle}".')
    if code != 200:
        raise AuthError(f'Reels tab for "{handle}" returned HTTP {code}')
    if '/login' in final_url or 'login' in final_url.lower().split('/')[-1]:
        raise AuthError('Facebook redirected to login; cookies are likely expired.')

    title = re.search(r'<title[^>]*>(.*?)</title>', body, re.S)
    page_name = (title.group(1).replace(' | Facebook', '').strip()
                 if title else handle)
    if page_name.endswith(' Reels'):
        page_name = page_name[:-len(' Reels')]

    reels = extract_reels(body, owner_hint=owner_hint or page_name)
    return reels[:limit]


class CreatorReelsDiscoverer:
    def __init__(self, session):
        self.session = session

    def discover(self, target, limit=10):
        """Yield reels published by one creator, newest-first as Facebook orders them."""
        handle = normalise_handle(target)
        log.info('Fetching reels tab for %s', handle)
        reels = fetch_reels(self.session, target, limit)
        log.info('Found %d reel(s) embedded in the reels tab', len(reels))

        if not reels:
            # An explicitly configured creator source producing nothing is
            # worth saying out loud; the following-list walk uses fetch_reels
            # directly and treats the same result as ordinary.
            #
            # NotFound, not AuthError: Facebook serves HTTP 200 for a handle
            # that does not exist, so an empty reels tab is the only
            # not-found signal there is. Calling it an auth failure marked
            # working cookies expired and opened the breaker over one typo.
            # The cost is that a real account with no reels reads the same
            # way, which is why the state is advisory and overridable.
            raise NotFound(
                f'No reels found for "{handle}". The account may not exist, it may have '
                'no reels, or they may be restricted.')

        yield from reels
