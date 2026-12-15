"""The reels this account has saved on Facebook.

``/<handle>/saved_reels_on_profile`` lazy-loads: the page inlines the first
batch and everything after it arrives through one Relay persisted query over
the ``aggregated_fb_shorts`` connection. Walking the whole collection in one
go would be a long burst of requests against a platform that answers bursts
with 429, so a run takes one bite and stores the cursor; the backlog drains
over however many runs it takes.

Two things make this query work and both were learned the hard way:

* its variables are the *page's own* root-query variable block (collection and
  section tokens, the user id, and twenty-odd ``__relay_internal__pv__``
  provider flags) plus ``count``, ``cursor`` and ``id``. Omit any of them and
  Facebook answers ``missing_required_variable_value``.
* the story hangs off ``edge.profile_reel_node.node``, not ``edge.node`` --
  ``edge.node`` is only a collection-item stub.

Cookie values are never logged.
"""

import json
import logging
import re

from ..errors import SchemaError
from .facebook_feed import iter_dicts, parse_chunks, parse_story

log = logging.getLogger(__name__)

SAVED_QUERY = 'ProfileCometAppCollectionReelsRendererPaginationQuery'
CONNECTION = 'aggregated_fb_shorts'

JSON_BLOCK_RE = re.compile(r'<script type="application/json"[^>]*>(.*?)</script>', re.S)
REEL_URL_RE = re.compile(r'/reel/(\d+)')


def saved_url(handle):
    if handle.startswith('profile.php?id='):
        return f'https://www.facebook.com/{handle}&sk=saved_reels_on_profile'
    return f'https://www.facebook.com/{handle}/saved_reels_on_profile'


def _json_blocks(html):
    for blob in JSON_BLOCK_RE.findall(html):
        try:
            yield json.loads(blob)
        except (json.JSONDecodeError, ValueError):
            continue


def root_variables(html):
    """The variable block the page used for its own collection query."""
    pos = 0
    while True:
        at = html.find('"variables":', pos)
        if at == -1:
            return {}
        start = html.index('{', at)
        depth = 0
        for i in range(start, min(len(html), start + 60000)):
            if html[i] == '{':
                depth += 1
            elif html[i] == '}':
                depth -= 1
                if depth == 0:
                    try:
                        data = json.loads(html[start:i + 1])
                    except json.JSONDecodeError:
                        break
                    if 'collectionToken' in data:
                        return data
                    break
        pos = at + 1


def find_connection(docs):
    """Return (collection_id, edges, end_cursor, has_next) from any payload."""
    for doc in docs:
        for node in iter_dicts(doc):
            conn = node.get(CONNECTION)
            if not isinstance(conn, dict) or 'edges' not in conn:
                continue
            info = conn.get('page_info') or {}
            return (node.get('id'), conn['edges'] or [],
                    info.get('end_cursor'), bool(info.get('has_next_page')))
    return None, [], None, False


def _reel_of(edge):
    """Parse one collection edge into an item, or None."""
    story = ((edge.get('profile_reel_node') or {}).get('node')
             or edge.get('node') or {})
    if story.get('__typename') != 'Story':
        return None

    item = parse_story({'node': story})
    if not item.get('post_id'):
        return None

    # The story's own permalink is often the owner's /videos/ URL. The reel URL
    # is what the saved collection is actually about, and it is what yt-dlp
    # resolves best, so prefer it when the payload offers one.
    share = (story.get('video') or {}).get('shareable_url') or ''
    if REEL_URL_RE.search(share):
        permalink = share if share.endswith('/') else share + '/'
        item['permalink'] = permalink
        item['type'] = 'reel'
        for video in item.get('videos') or []:
            video['url'] = permalink

    item['source'] = 'saved'
    return item


class SavedReelsDiscoverer:
    """Walks the saved-reels collection one page per call."""

    def __init__(self, session):
        self.session = session
        self._vars = None
        self._doc_id = None

    def _bootstrap(self, handle):
        """Load the collection page: inline items, tokens and the first cursor."""
        url = saved_url(handle)
        code, final_url, body = self.session.get(url)
        if code != 200:
            raise SchemaError(f'Saved reels tab returned HTTP {code}')

        docs = list(_json_blocks(body))
        collection_id, edges, cursor, has_next = find_connection(docs)
        if collection_id is None:
            raise SchemaError(
                'No saved-reels collection in the page payload. Facebook changed the '
                'saved tab, or this account has no saved reels.')

        self._vars = root_variables(body)
        if not self._vars:
            raise SchemaError(
                'Could not recover the saved-reels query variables from the page. '
                'Pagination past the first batch is unavailable.')

        ops = self.session.doc_ids_from(body, want=(SAVED_QUERY,))
        self._doc_id = ops.get(SAVED_QUERY)
        log.info('Saved reels: %d inline, more=%s, pagination=%s',
                 len(edges), has_next, 'yes' if self._doc_id else 'no')
        return collection_id, edges, cursor, has_next

    def _page(self, collection_id, cursor, count):
        """One GraphQL page of the collection."""
        variables = dict(self._vars)
        variables.update({'count': count, 'cursor': cursor, 'id': collection_id})
        body = self.session.post_graphql(SAVED_QUERY, self._doc_id, variables)
        _, edges, next_cursor, has_next = find_connection(parse_chunks(body))
        return edges, next_cursor, has_next

    def discover(self, handle, limit=10, cursor=None):
        """One bite of the collection.

        ``cursor`` is ``"<collection id>|<end cursor>"`` from the previous run,
        or None to start at the top. Returns (items, next_cursor); a None
        cursor back means the collection has been walked to the end.
        """
        stored_id, _, stored_cursor = (cursor or '').partition('|')

        if stored_cursor and stored_id and self._vars and self._doc_id:
            # Resuming inside the same process: the tokens are already known,
            # so skip the multi-megabyte collection page entirely.
            collection_id = stored_id
            edges, next_cursor, has_next = self._page(
                collection_id, stored_cursor, max(limit, 8))
        else:
            collection_id, edges, next_cursor, has_next = self._bootstrap(handle)
            if stored_cursor and stored_id == collection_id:
                # The inline batch is already in the vault; jump to where the
                # last run stopped.
                edges, next_cursor, has_next = self._page(
                    collection_id, stored_cursor, max(limit, 8))

        items = []
        for edge in edges:
            reel = _reel_of(edge)
            if reel:
                items.append(reel)

        while has_next and next_cursor and len(items) < limit and self._doc_id:
            more, next_cursor, has_next = self._page(
                collection_id, next_cursor, max(limit, 8))
            if not more:
                break
            for edge in more:
                reel = _reel_of(edge)
                if reel:
                    items.append(reel)

        if not self._doc_id and has_next:
            log.warning('Saved reels: no %s id resolved; only the inline batch is '
                        'reachable this run.', SAVED_QUERY)

        onward = f'{collection_id}|{next_cursor}' if (has_next and next_cursor) else None
        log.info('Saved reels: %d item(s) this run, more=%s', len(items), has_next)
        return items, onward
