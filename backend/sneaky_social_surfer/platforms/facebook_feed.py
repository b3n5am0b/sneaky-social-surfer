"""Discovery of content in the authenticated user's Facebook news feed.

Strategy
--------
1. Load the logged-in homepage. It contains a Relay payload with the first few
   feed stories plus the ``news_feed`` connection cursor and the Relay provider
   variables the feed query needs.
2. Resolve the ``CometNewsFeedPaginationQuery`` persisted-query id from the
   page's JS bundles (Facebook rotates these, so never hardcode them).
3. Replay that query with the cursor to walk the feed page by page.

Facebook streams the response with @defer/@stream, so a single HTTP response is
several newline-separated JSON chunks that have to be stitched together.
"""

import json
import logging
import re
import urllib.parse

from ..errors import SchemaError

log = logging.getLogger(__name__)

FEED_QUERY = 'CometNewsFeedPaginationQuery'

REEL_URL_RE = re.compile(r'/reel/(\d+)')
VIDEO_URL_RE = re.compile(r'/(?:videos|watch)/')


def iter_dicts(obj):
    """Yield every dict nested anywhere inside obj."""
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from iter_dicts(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from iter_dicts(value)


def parse_chunks(body):
    """Split a Comet GraphQL response into its JSON chunks."""
    chunks = []
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            chunks.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return chunks


def collect_edges(chunks):
    """Pull feed edges and the next cursor out of streamed GraphQL chunks."""
    edges, next_cursor, has_next = [], None, False
    for chunk in chunks:
        for err in chunk.get('errors') or []:
            log.debug('GraphQL error: %s', str(err.get('message'))[:200])

        data = chunk.get('data')
        if not isinstance(data, dict):
            continue

        # Chunk 0: the full connection.
        feed = (((data.get('viewer') or {}).get('news_feed')) or {})
        for edge in feed.get('edges') or []:
            if isinstance(edge, dict) and edge.get('node'):
                edges.append(edge)
        page_info = feed.get('page_info') or data.get('page_info') or {}
        if page_info.get('end_cursor'):
            next_cursor = page_info['end_cursor']
            has_next = bool(page_info.get('has_next_page'))

        # Streamed chunks: data *is* one edge, addressed by `path`.
        path = chunk.get('path') or []
        if 'edges' in path and data.get('node'):
            edges.append(data)
        if path and path[-1] == 'news_feed' and isinstance(data.get('page_info'), dict):
            pi = data['page_info']
            if pi.get('end_cursor'):
                next_cursor = pi['end_cursor']
                has_next = bool(pi.get('has_next_page'))
    return edges, next_cursor, has_next


def _text_of(node):
    """Best-effort post text."""
    for d in iter_dicts(node):
        msg = d.get('message')
        if isinstance(msg, dict) and isinstance(msg.get('text'), str) and msg['text'].strip():
            return msg['text']
    return None


def _actor_of(node):
    def shape(a):
        return {'name': a.get('name'), 'id': a.get('id'), 'url': a.get('url')}

    for d in iter_dicts(node):
        for actor in d.get('actors') or []:
            if isinstance(actor, dict) and actor.get('name'):
                return shape(actor)
    # Reels carry the creator under short_form_video_context.video_owner.
    for d in iter_dicts(node):
        for key in ('video_owner', 'owner', 'page', 'profile'):
            val = d.get(key)
            if isinstance(val, dict) and val.get('name'):
                return shape(val)
    for d in iter_dicts(node):
        if d.get('__typename') in ('User', 'Page') and d.get('name'):
            return shape(d)
    return {}


def _permalink_of(node):
    for d in iter_dicts(node):
        url = d.get('permalink_url')
        if isinstance(url, str) and url.startswith('http'):
            return url
    for d in iter_dicts(node):
        url = d.get('url')
        if isinstance(url, str) and 'facebook.com' in url and '/posts/' in url:
            return url
    return None


def _image_uri(media):
    """Largest available still image for a media node."""
    best = None
    for key in ('photo_image', 'viewer_image', 'image', 'preferred_thumbnail',
                'thumbnailImage', 'previewImage'):
        val = media.get(key)
        if isinstance(val, dict):
            uri = val.get('uri') or ((val.get('image') or {}).get('uri'))
            if uri:
                area = (val.get('width') or 0) * (val.get('height') or 0)
                if best is None or area > best[0]:
                    best = (area, uri)
    return best[1] if best else None


def extract_media(node):
    """Collect photo/video media descriptors from a story subtree."""
    photos, videos = {}, {}
    for d in iter_dicts(node):
        tname = d.get('__typename')
        mid = d.get('id') or d.get('videoId')
        if tname == 'Photo' and mid:
            uri = _image_uri(d)
            if uri:
                photos[mid] = {
                    'kind': 'photo',
                    'id': mid,
                    'image_url': uri,
                    'width': (d.get('photo_image') or {}).get('width'),
                    'height': (d.get('photo_image') or {}).get('height'),
                    'accessibility_caption': d.get('accessibility_caption'),
                    'url': d.get('url') or d.get('permalink_url'),
                }
        elif tname == 'Video' and mid:
            direct = None
            for key in ('playable_url_quality_hd', 'browser_native_hd_url',
                        'playable_url', 'browser_native_sd_url', 'hd_src', 'sd_src'):
                if isinstance(d.get(key), str) and d[key].startswith('http'):
                    direct = d[key]
                    break
            videos[mid] = {
                'kind': 'video',
                'id': mid,
                'url': d.get('permalink_url') or d.get('url'),
                'direct_url': direct,
                'thumbnail_url': _image_uri(d),
                'duration_ms': d.get('playable_duration_in_ms'),
                'width': d.get('width'),
                'height': d.get('height'),
                'is_live': d.get('is_live_streaming'),
            }
    return list(photos.values()), list(videos.values())


FB_INTERNAL_RE = re.compile(
    r'^https?://(?:[\w.-]+\.)?(?:facebook\.com|fb\.com|fb\.watch|fbcdn\.net|messenger\.com)/')


def normalise_link(url):
    """Unwrap Facebook's l.php redirector and reject internal Facebook URLs."""
    if not isinstance(url, str) or not url.startswith('http'):
        return None
    if '/l.php?' in url or url.startswith('https://l.facebook.com/'):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        target = (qs.get('u') or [None])[0]
        if target:
            url = urllib.parse.unquote(target)
    if FB_INTERNAL_RE.match(url):
        return None
    return url


def extract_links(node):
    """External articles/links shared in a post (Facebook-internal URLs excluded)."""
    links = {}
    for d in iter_dicts(node):
        candidates = []
        if d.get('__typename') in ('ExternalWebLink', 'ExternalUrl'):
            candidates.append((d.get('url'), d.get('title'),
                               d.get('display_url') or d.get('domain')))
        if d.get('__typename') == 'StoryAttachment':
            tgt = d.get('target') or {}
            if tgt.get('__typename') in ('ExternalWebLink', 'ExternalUrl'):
                src = d.get('source')
                candidates.append((d.get('url') or tgt.get('url'), d.get('title'),
                                   src.get('text') if isinstance(src, dict) else None))
        for raw, title, domain in candidates:
            url = normalise_link(raw)
            if url and url not in links:
                links[url] = {'url': url, 'title': title, 'domain': domain}
    return list(links.values())


def attachment_styles(node):
    styles = set()
    for d in iter_dicts(node):
        for s in d.get('style_list') or []:
            if isinstance(s, str):
                styles.add(s)
        tname = d.get('__typename') or ''
        if 'Shorts' in tname or 'Reels' in tname or 'Reel' in tname:
            styles.add('reel_hint')
        if d.get('short_form_video_context'):
            styles.add('reel_hint')
    return styles


def classify(permalink, styles, photos, videos, links):
    """Map a story onto one of Sneaky Social Surfer's content types."""
    if permalink and REEL_URL_RE.search(permalink):
        return 'reel'
    if 'reel_hint' in styles and videos:
        return 'reel'
    if videos:
        if any(v.get('url') and REEL_URL_RE.search(v['url']) for v in videos):
            return 'reel'
        return 'video'
    if len(photos) > 1 or {'album', 'photo_set'} & styles:
        return 'album'
    # A shared article renders as a link card whose preview is a Photo node.
    if links and ({'share', 'link', 'share_default'} & styles or not photos):
        return 'link'
    if photos:
        return 'photo'
    if links:
        return 'link'
    return 'text'


def expand_units(node):
    """Reels trays bundle several reels into one feed unit; yield each separately."""
    items = (node.get('showcase_item') or []) if isinstance(node, dict) else []
    stories = []
    for item in items:
        story = ((item or {}).get('attachment') or {}).get('story')
        if isinstance(story, dict) and (story.get('post_id') or story.get('id')):
            stories.append(story)
    return stories


def parse_story(edge):
    """Turn a feed edge into a flat, JSON-serialisable item."""
    node = edge.get('node') or {}
    post_id = node.get('post_id') or node.get('id')
    permalink = _permalink_of(node)
    photos, videos = extract_media(node)
    links = extract_links(node)
    styles = attachment_styles(node)
    sponsored = bool(edge.get('is_ad_eligible_for_ad_pod')) or 'sponsored' in styles

    creation_time = None
    for d in iter_dicts(node):
        if isinstance(d.get('creation_time'), int):
            creation_time = d['creation_time']
            break

    return {
        'post_id': post_id,
        'story_id': node.get('id'),
        'type': classify(permalink, styles, photos, videos, links),
        'permalink': permalink,
        'created_at': creation_time,
        'actor': _actor_of(node),
        'text': _text_of(node),
        'photos': photos,
        'videos': videos,
        'links': links,
        'attachment_styles': sorted(styles),
        'sponsored': sponsored,
    }


def stories_from_edge(edge):
    """Parse one feed edge into one or more content items."""
    node = edge.get('node') or edge if isinstance(edge, dict) else {}
    sub = expand_units(node)
    if sub:
        return [parse_story({'node': st}) for st in sub]
    return [parse_story({'node': node, **{k: v for k, v in edge.items() if k != 'node'}})]


def is_interesting(item):
    """Drop structural/placeholder units that carry no retrievable content."""
    if not item.get('post_id'):
        return False
    if item['type'] == 'text':
        has_context = item.get('text') or (item.get('actor') or {}).get('name')
        return bool(item.get('permalink') and has_context)
    return True


class FeedDiscoverer:
    def __init__(self, session):
        self.session = session
        self.doc_id = None
        self.provider_vars = {}

    # -- bootstrap -------------------------------------------------------

    def bootstrap(self):
        """Resolve the feed query id, provider variables and the starting cursor."""
        html = self.session.home_html

        ops = self.session.discover_doc_ids()
        self.doc_id = ops.get(FEED_QUERY)
        if not self.doc_id:
            raise SchemaError(
                f'Could not resolve the {FEED_QUERY} persisted-query id from Facebook\'s '
                'JS bundles. Facebook changed its bundles; feed pagination is unavailable.')
        log.info('%s doc_id=%s', FEED_QUERY, self.doc_id)

        self.provider_vars = self._provider_vars(html)
        log.info('Recovered %d Relay provider variables', len(self.provider_vars))

        cursor = self._initial_cursor(html)
        if not cursor:
            log.warning('No news_feed cursor in the homepage payload; '
                        'only the inline stories will be available.')
        return cursor

    @staticmethod
    def _provider_vars(html):
        """Recover the __relay_internal__pv__* variable block from the page payload."""
        anchor = html.find('"__relay_internal__pv__')
        while anchor != -1:
            vpos = html.rfind('"variables":', max(0, anchor - 40000), anchor)
            if vpos != -1:
                start = html.index('{', vpos)
                depth = 0
                for i in range(start, min(len(html), start + 80000)):
                    if html[i] == '{':
                        depth += 1
                    elif html[i] == '}':
                        depth -= 1
                        if depth == 0:
                            try:
                                data = json.loads(html[start:i + 1])
                            except json.JSONDecodeError:
                                break
                            pvs = {k: v for k, v in data.items()
                                   if k.startswith('__relay_internal__pv__')}
                            if pvs:
                                return pvs
                            break
            anchor = html.find('"__relay_internal__pv__', anchor + 1)
        return {}

    @staticmethod
    def _initial_cursor(html):
        m = re.search(r'"news_feed".{0,4000}?"end_cursor":"([^"]+)"', html, re.S)
        if m:
            return m.group(1)
        m = re.search(r'"end_cursor":"(FQ[^"]{40,})"', html)
        return m.group(1) if m else None

    def inline_stories(self):
        """Stories embedded directly in the homepage HTML (works even if pagination breaks)."""
        html = self.session.home_html
        items, seen = [], set()
        for blob in re.findall(
                r'<script type="application/json"[^>]*>(.*?)</script>', html, re.S):
            try:
                data = json.loads(blob)
            except json.JSONDecodeError:
                continue
            for d in iter_dicts(data):
                if not (d.get('__isFeedUnit') or (d.get('post_id') and 'attachments' in d)):
                    continue
                for item in stories_from_edge({'node': d}):
                    key = item['post_id'] or item['permalink']
                    if key and key not in seen:
                        seen.add(key)
                        items.append(item)
        return items

    # -- pagination ------------------------------------------------------

    def _variables(self, cursor, count):
        v = {
            'count': count,
            'cursor': cursor,
            'feedLocation': 'NEWSFEED',
            'feedbackSource': 1,
            'focusCommentID': None,
            'memorializedUserID': None,
            'omitPinnedStory': False,
            'privacySelectorRenderLocation': 'COMET_STREAM',
            'renderLocation': 'homepage_stream',
            'scale': 1,
            'stream_initial_count': 1,
            'useDefaultActor': False,
            'feedStyle': 'DEFAULT',
            'orderby': ['TOP_STORIES'],
            'recentVPVs': [],
            'shouldObfuscateCategoryField': True,
            'shouldChangeBRSLabelFieldName': False,
            'shouldUseBRSLabelFieldNameV1': False,
            'shouldUseBRSLabelFieldNameV2': False,
        }
        v.update(self.provider_vars)
        return v

    def discover(self, limit=25, per_page=5, include_sponsored=False):
        """Yield feed items, paginating until `limit` is reached."""
        cursor = self.bootstrap()

        seen, produced = set(), 0

        def accept(item):
            """Dedupe on both post id and permalink, and skip noise/ads."""
            keys = {k for k in (item.get('post_id'), item.get('permalink')) if k}
            if not keys or keys & seen:
                return False
            if item['sponsored'] and not include_sponsored:
                return False
            if not is_interesting(item):
                return False
            seen.update(keys)
            return True

        for item in self.inline_stories():
            if produced >= limit:
                return
            if accept(item):
                produced += 1
                yield item

        page = 0
        while cursor and produced < limit:
            page += 1
            log.info('Fetching feed page %d (have %d/%d items)', page, produced, limit)
            body = self.session.post_graphql(
                FEED_QUERY, self.doc_id, self._variables(cursor, per_page))
            chunks = parse_chunks(body)
            edges, next_cursor, has_next = collect_edges(chunks)

            if not edges:
                log.warning('Feed page %d returned no stories; stopping.', page)
                break

            for edge in edges:
                if produced >= limit:
                    break
                for item in stories_from_edge(edge):
                    if produced >= limit:
                        break
                    if accept(item):
                        produced += 1
                        yield item

            if not next_cursor or next_cursor == cursor or not has_next:
                log.info('Feed reported no further pages.')
                break
            cursor = next_cursor
