"""Discovery of a specific Instagram creator's posts and reels.

``PolarisProfilePostsQuery`` takes a plain ``username`` variable, so a creator's
grid can be walked without first resolving their numeric user id. That matters
because the obvious id lookup -- ``/api/v1/users/web_profile_info/`` -- answers
HTTP 429 for ordinary web sessions.

Reels are simply the subset of grid posts whose ``product_type`` is ``clips``;
Instagram has no separate reels-only connection that a web session can reach
without the numeric id, so the reels filter is applied client-side and the
module keeps paging until it has collected enough.
"""

import logging
import re

from ..errors import AuthError, NotFound
from .instagram_feed import is_interesting, parse_media

log = logging.getLogger(__name__)

PROFILE_QUERY = 'PolarisProfilePostsQuery'
PROFILE_CONNECTION = 'xdt_api__v1__feed__user_timeline_graphql_connection'

# Relay provider flags declared by PolarisProfilePostsQuery.graphql.
PROFILE_PROVIDERS = (
    'PolarisProductTagIndicatorEnabled',
    'PolarisLinksInMediaEnabled',
    'PolarisMultiCaptionCarouselEnabled',
    'PolarisShortDramaEnabled',
    'PolarisSEOIsCrawler',
    'PolarisThreadsStyleCommentsEnabled',
    'PolarisReelsRecoDebugOverlayEnabled',
)

HANDLE_RE = re.compile(
    r'^(?:https?://)?(?:www\.)?instagram\.com/([^/?#]+)', re.I)

# Profile paths that are not usernames.
NOT_A_HANDLE = {'p', 'reel', 'reels', 'explore', 'stories', 'accounts', 'direct'}


def normalise_handle(target):
    """Accept a bare handle, a profile URL, or a /reels/ URL."""
    value = (target or '').strip()
    if not value:
        raise AuthError('No Instagram creator given')
    m = HANDLE_RE.match(value)
    if m:
        value = m.group(1)
    value = value.lstrip('@').strip('/')
    # Drop a trailing tab segment such as "mercedesamg/reels".
    value = value.split('/')[0].split('?')[0]
    if not value or value.lower() in NOT_A_HANDLE:
        raise AuthError(
            f'Could not read an Instagram username out of {target!r}. Pass a handle '
            'such as "mercedesamg" or a profile URL.')
    return value


def profile_url(handle):
    return f'https://www.instagram.com/{handle}/'


class CreatorDiscoverer:
    """Walks one creator's post grid, optionally keeping only reels."""

    def __init__(self, session):
        self.session = session
        self.doc_id = None

    def _variables(self, handle, per_page, cursor):
        variables = {
            'after': cursor,
            'before': None,
            'first': per_page,
            'last': None,
            'username': handle,
            'data': {'count': per_page},
        }
        variables.update(self.session.provider_vars(PROFILE_PROVIDERS))
        return variables

    def _page(self, handle, per_page, cursor):
        data = self.session.post_graphql(
            PROFILE_QUERY, self.doc_id, self._variables(handle, per_page, cursor),
            referer=profile_url(handle))
        conn = (data.get('data') or {}).get(PROFILE_CONNECTION)
        if not isinstance(conn, dict):
            # NotFound rather than SchemaError: the same code is working for
            # every other handle in the same run, so the overwhelmingly likely
            # cause is this one account. If the query shape really did change,
            # every creator source flags at once, which says so plainly.
            raise NotFound(
                f'Instagram returned no posts for @{handle}. The account may be '
                'private, suspended, renamed, or simply not exist.')
        page = conn.get('page_info') or {}
        return conn.get('edges') or [], page.get('end_cursor'), bool(page.get('has_next_page'))

    def discover(self, target, limit=5, reels_only=False, per_page=12, max_pages=5):
        """Yield normalised items for one creator, newest first."""
        handle = normalise_handle(target)
        if self.doc_id is None:
            self.doc_id = self.session.doc_id(PROFILE_QUERY)

        log.info('Walking @%s (reels_only=%s, limit=%d)', handle, reels_only, limit)
        seen, produced, pages, cursor, has_next = set(), 0, 0, None, True

        while produced < limit and has_next and pages < max_pages:
            pages += 1
            edges, cursor, has_next = self._page(handle, per_page, cursor)
            if not edges:
                log.info('@%s page %d returned no posts; stopping', handle, pages)
                break
            log.info('@%s page %d: %d posts', handle, pages, len(edges))

            for edge in edges:
                if produced >= limit:
                    return
                media = edge.get('node') or {}
                if not media.get('code'):
                    continue
                item = parse_media(media, 'creator_grid')
                if not is_interesting(item):
                    continue
                if reels_only and item['type'] != 'reel':
                    continue
                if item['post_id'] in seen:
                    continue
                seen.add(item['post_id'])
                item['creator'] = handle
                produced += 1
                yield item

        if produced < limit:
            log.info('@%s yielded %d item(s) after %d page(s)', handle, produced, pages)
