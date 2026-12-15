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

from .discover import iter_dicts, parse_chunks
from .session import AuthError

log = logging.getLogger(__name__)

REEL_ID_RE = re.compile(r'/reel/(\d+)')
HANDLE_RE = re.compile(r'^https?://(?:[\w-]+\.)?facebook\.com/([^/?#]+)', re.I)


def normalise_handle(target):
    """Accept a bare handle, a profile URL, or a /reels/ URL."""
    target = (target or '').strip()
    if not target:
        raise ValueError('empty creator handle')
    m = HANDLE_RE.match(target)
    handle = m.group(1) if m else target.strip('/')
    # Strip tab suffixes a user may have pasted.
    handle = handle.split('?')[0].split('#')[0]
    if handle.lower() in ('profile.php', 'people'):
        raise ValueError(f'numeric profile URLs are not supported yet: {target}')
    return handle


def reels_url(handle):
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


class CreatorReelsDiscoverer:
    def __init__(self, session):
        self.session = session

    def discover(self, target, limit=10):
        """Yield reels published by one creator, newest-first as Facebook orders them."""
        handle = normalise_handle(target)
        url = reels_url(handle)
        log.info('Fetching reels tab for %s', handle)

        code, final_url, body = self.session.get(url)
        if code != 200:
            raise AuthError(f'Reels tab for "{handle}" returned HTTP {code}')
        if '/login' in final_url or 'login' in final_url.lower().split('/')[-1]:
            raise AuthError('Facebook redirected to login; cookies are likely expired.')

        title = re.search(r'<title[^>]*>(.*?)</title>', body, re.S)
        page_name = (title.group(1).replace(' | Facebook', '').strip()
                     if title else handle)
        if page_name.endswith(' Reels'):
            page_name = page_name[:-len(' Reels')]
        log.info('Reels tab resolved to "%s" (%s)', page_name, final_url)

        reels = extract_reels(body, owner_hint=page_name)
        log.info('Found %d reel(s) embedded in the reels tab', len(reels))

        if not reels:
            raise AuthError(
                f'No reels found for "{handle}". The account may have no reels, they may be '
                'restricted, or Facebook changed the reels-tab payload.')

        for reel in reels[:limit]:
            yield reel
