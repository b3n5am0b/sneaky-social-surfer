"""Discovery of content in the authenticated user's Instagram feed.

Strategy
--------
1. Load the logged-in homepage. It carries a Relay payload with the first page
   of the timeline connection plus every Relay provider flag the feed query
   needs.
2. Resolve the ``PolarisFeedTimelineRootV2Query`` persisted-query id from the
   page's JS bundles (Instagram rotates these, so never hardcode them).
3. Replay that query with the connection cursor to walk the feed page by page.

Instagram's timeline is a mix of ``media`` (posts by accounts you follow),
``explore_story`` (recommendations -- the ``feed_recs`` pagination source) and
``ad`` nodes. Only the first two carry retrievable media.
"""

import json
import logging
import re

from .ig_session import InstagramSession  # noqa: F401  (re-exported for callers)
from .session import AuthError

log = logging.getLogger(__name__)

FEED_QUERY = 'PolarisFeedTimelineRootV2Query'
FEED_CONNECTION = 'xdt_api__v1__feed__timeline__connection'

# Relay provider flags declared by PolarisFeedTimelineRootV2Query.graphql.
FEED_PROVIDERS = (
    'PolarisShortDramaEnabled',
    'PolarisProductTagIndicatorEnabled',
    'PolarisLinksInMediaEnabled',
    'PolarisMultiCaptionCarouselEnabled',
    'PolarisThreadsStyleCommentsEnabled',
    'PolarisReelsRecoDebugOverlayEnabled',
    'PolarisLegalReportEnabled',
    'PolarisAdDebugToolEnabled',
    'PolarisSuggestedUserFeedUnitCardsEnabled',
)

# media_type values used by Instagram's media objects.
MEDIA_PHOTO = 1
MEDIA_VIDEO = 2
MEDIA_CAROUSEL = 8

SJS_BLOCK_RE = re.compile(
    r'<script type="application/json"[^>]*data-sjs>(.*?)</script>', re.S)


def iter_dicts(obj):
    """Yield every dict nested anywhere inside obj."""
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from iter_dicts(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from iter_dicts(value)


def best_image(media):
    """Pick the highest-resolution candidate from image_versions2."""
    candidates = ((media or {}).get('image_versions2') or {}).get('candidates') or []
    usable = [c for c in candidates if c.get('url')]
    if not usable:
        return None
    return max(usable, key=lambda c: (c.get('width') or 0) * (c.get('height') or 0))


def best_video(media):
    """Pick the highest-resolution candidate from video_versions."""
    versions = (media or {}).get('video_versions') or []
    usable = [v for v in versions if v.get('url')]
    if not usable:
        return None
    return max(usable, key=lambda v: (v.get('width') or 0) * (v.get('height') or 0))


def permalink_for(media):
    """Build the canonical web URL for a media object."""
    code = (media or {}).get('code')
    if not code:
        return None
    kind = 'reel' if (media.get('product_type') == 'clips') else 'p'
    return f'https://www.instagram.com/{kind}/{code}/'


def classify(media):
    """Map Instagram's media_type/product_type pair onto our content types."""
    if not media:
        return 'text'
    if media.get('product_type') == 'clips':
        return 'reel'
    mtype = media.get('media_type')
    if mtype == MEDIA_CAROUSEL:
        return 'album'
    if mtype == MEDIA_VIDEO:
        return 'video'
    if mtype == MEDIA_PHOTO:
        return 'photo'
    return 'text'


def _actor_of(media):
    user = (media or {}).get('user') or {}
    username = user.get('username')
    if not username and media:
        # Carousel children and some recommendation nodes drop the user object;
        # fall back to any nested object that still carries a username.
        for d in iter_dicts(media):
            if d.get('username'):
                user = d
                username = d['username']
                break
    if not username:
        return None
    return {
        'id': user.get('pk') or user.get('id'),
        'name': user.get('full_name') or username,
        'username': username,
        'url': f'https://www.instagram.com/{username}/',
        'is_verified': bool(user.get('is_verified')),
    }


def _text_of(media):
    caption = (media or {}).get('caption')
    if isinstance(caption, dict) and isinstance(caption.get('text'), str):
        return caption['text']
    return (media or {}).get('accessibility_caption') or None


def extract_media(media):
    """Collect photo and video entries, descending into carousels."""
    photos, videos = [], []
    if not media:
        return photos, videos

    children = media.get('carousel_media') or [media]
    page_url = permalink_for(media)

    for child in children:
        if not isinstance(child, dict):
            continue
        mtype = child.get('media_type')
        vid = best_video(child)
        if mtype == MEDIA_VIDEO or vid:
            videos.append({
                'id': child.get('pk') or child.get('id'),
                # yt-dlp is pointed at the post page, not the signed CDN URL:
                # it resolves the best DASH rendition itself.
                'url': page_url,
                'cdn_url': (vid or {}).get('url'),
                'width': (vid or {}).get('width') or child.get('original_width'),
                'height': (vid or {}).get('height') or child.get('original_height'),
                'duration': child.get('video_duration'),
            })
            continue
        img = best_image(child)
        if img:
            photos.append({
                'id': child.get('pk') or child.get('id'),
                'image_url': img.get('url'),
                'width': img.get('width'),
                'height': img.get('height'),
                'accessibility_caption': child.get('accessibility_caption'),
            })
    return photos, videos


def media_of_node(node):
    """Return (media, source) for a timeline edge node."""
    if not isinstance(node, dict):
        return None, None
    if node.get('media'):
        return node['media'], 'following'
    explore = node.get('explore_story') or {}
    if explore.get('media'):
        return explore['media'], 'recommended'
    ad = node.get('ad') or {}
    for d in iter_dicts(ad):
        if d.get('code') and d.get('media_type'):
            return d, 'ad'
    return None, None


def parse_media(media, source=None):
    """Turn an Instagram media object into a flat, JSON-serialisable item."""
    photos, videos = extract_media(media)
    code = media.get('code')
    return {
        # Namespaced so Instagram and Facebook items can share one vault.
        'post_id': f'ig_{code}' if code else f"ig_{media.get('pk')}",
        'platform': 'instagram',
        'story_id': media.get('id'),
        'type': classify(media),
        'permalink': permalink_for(media),
        'created_at': media.get('taken_at'),
        'actor': _actor_of(media),
        'text': _text_of(media),
        'photos': photos,
        'videos': videos,
        'links': [],
        'attachment_styles': [media.get('product_type') or 'feed'],
        'sponsored': source == 'ad' or bool(media.get('is_paid_partnership')),
        'source': source,
        'like_count': media.get('like_count'),
        'comment_count': media.get('comment_count'),
    }


def is_interesting(item):
    """Keep only items that actually carry retrievable media."""
    if not item.get('post_id') or not item.get('permalink'):
        return False
    return bool(item.get('photos') or item.get('videos'))


def embedded_connection(html):
    """Pull the first timeline page out of the homepage's Relay payload."""
    for block in SJS_BLOCK_RE.findall(html):
        try:
            data = json.loads(block)
        except (json.JSONDecodeError, ValueError):
            continue
        for d in iter_dicts(data):
            conn = d.get(FEED_CONNECTION)
            if isinstance(conn, dict) and 'edges' in conn:
                return conn
    return None


class FeedDiscoverer:
    """Walks the authenticated user's Instagram timeline."""

    def __init__(self, session):
        self.session = session
        self.doc_id = None
        self.cursor = None
        self.has_next = True
        self._embedded = None

    def bootstrap(self):
        """Resolve the persisted query id and the first page from the homepage."""
        html = self.session.home_html
        self.doc_id = self.session.doc_id(FEED_QUERY)
        conn = embedded_connection(html)
        if conn:
            self._embedded = conn.get('edges') or []
            page = conn.get('page_info') or {}
            self.cursor = page.get('end_cursor')
            self.has_next = bool(page.get('has_next_page'))
            log.info('Homepage payload carried %d inline feed edges (more: %s)',
                     len(self._embedded), self.has_next)
        else:
            self._embedded = []
            log.info('Homepage carried no inline feed payload; starting from the query')

    def _variables(self, per_page, cursor):
        variables = {
            'after': cursor,
            'before': None,
            'first': per_page,
            'last': None,
            'variant': 'home',
            'data': {
                'device_id': self.session.device_id,
                'is_async_ads_double_request': '0',
                'is_async_ads_in_headload_enabled': '0',
                'is_async_ads_rti': '0',
                'rti_delivery_backend': '0',
            },
        }
        variables.update(self.session.provider_vars(FEED_PROVIDERS))
        return variables

    def _page(self, per_page, cursor):
        data = self.session.post_graphql(
            FEED_QUERY, self.doc_id, self._variables(per_page, cursor))
        conn = (data.get('data') or {}).get(FEED_CONNECTION)
        if not isinstance(conn, dict):
            raise AuthError(
                'Instagram returned no timeline connection. The feed query shape has '
                'probably changed.')
        page = conn.get('page_info') or {}
        return conn.get('edges') or [], page.get('end_cursor'), bool(page.get('has_next_page'))

    def discover(self, limit=20, per_page=8, include_sponsored=False, max_pages=12,
                 max_refreshes=2):
        """Yield normalised feed items, newest first.

        An account that follows few people exhausts its timeline quickly --
        Instagram then returns an ``end_of_feed_demarcator`` node and stops
        paginating. The web app reacts by re-querying without a cursor, which
        yields a fresh batch of recommendations; ``max_refreshes`` bounds how
        many times we are willing to do the same before giving up.
        """
        if self.doc_id is None:
            self.bootstrap()

        seen, pages, refreshes = set(), 0, 0
        produced, before = 0, 0
        end_of_feed = False

        def accept(edge):
            nonlocal produced, end_of_feed
            node = edge.get('node') or {}
            if node.get('end_of_feed_demarcator'):
                end_of_feed = True
                log.info('Reached the end of the followed timeline')
                return None
            media, source = media_of_node(node)
            if not media:
                return None
            item = parse_media(media, source)
            if not is_interesting(item):
                return None
            if item['sponsored'] and not include_sponsored:
                log.debug('Dropping sponsored item %s', item['post_id'])
                return None
            key = item['post_id']
            if key in seen:
                return None
            seen.add(key)
            produced += 1
            return item

        for edge in self._embedded or []:
            if produced >= limit:
                return
            item = accept(edge)
            if item:
                yield item

        while produced < limit and pages < max_pages:
            if not self.has_next:
                if refreshes >= max_refreshes:
                    break
                refreshes += 1
                before = produced
                log.info('Timeline exhausted; refreshing for more recommendations '
                         '(%d/%d)', refreshes, max_refreshes)
                self.cursor, self.has_next, end_of_feed = None, True, False

            pages += 1
            log.info('Requesting feed page %d (cursor %s)', pages,
                     'present' if self.cursor else 'none')
            edges, cursor, has_next = self._page(per_page, self.cursor)
            self.cursor = cursor
            # Instagram omits has_next_page once it has served the demarcator.
            self.has_next = has_next and not end_of_feed
            if not edges:
                log.info('Feed page %d returned no edges; stopping', pages)
                break
            for edge in edges:
                if produced >= limit:
                    return
                item = accept(edge)
                if item:
                    yield item
            if refreshes and produced == before:
                log.info('Refresh produced no new items; stopping')
                break
