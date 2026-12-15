"""Reddit adapter.

The easiest platform by a wide margin: appending ``.json`` to any listing URL
returns that listing, with no persisted queries, no tokens and no HTML
scraping. Cookies are only needed for the personalised listings (``/best`` and
custom feeds).

Reddit is also the only platform here with a cursor worth persisting -- listings
take ``after=t3_<id>``, which is stable -- so a subreddit source deepens its
backlog run by run instead of re-reading the same first page.
"""

import logging

from ..errors import AuthError
from ..platforms.reddit_api import MULTI_RE, RedditSession, parse_post
from ..types import AccountStatus, Actor, DiscoveredItem, MediaRef
from .base import BaseAdapter

log = logging.getLogger(__name__)


def _media_of(post):
    """Turn the ported parser's photo/video lists into MediaRefs."""
    refs, position = [], 0
    for video in post.get('videos') or []:
        refs.append(MediaRef(
            kind='video',
            # Always the post page: Reddit serves video and audio as separate
            # DASH streams that need merging, which only yt-dlp will do.
            url=video.get('url') or post.get('permalink'),
            position=position,
            width=video.get('width'),
            height=video.get('height'),
            duration=video.get('duration'),
            remote_id=str(video.get('id') or ''),
        ))
        position += 1
    for photo in post.get('photos') or []:
        refs.append(MediaRef(
            kind='photo', url=photo.get('image_url'), position=position,
            width=photo.get('width'), height=photo.get('height'),
            remote_id=str(photo.get('id') or ''),
        ))
        position += 1
    return refs


def to_item(post, source_label, raw):
    actor = post.get('actor') or {}
    return DiscoveredItem(
        id=post['post_id'],
        platform='reddit',
        type=post['type'],
        permalink=post['permalink'],
        actor=Actor(name=actor.get('name') or 'unknown',
                    username=actor.get('username'), url=actor.get('url')),
        created_at=post.get('created_at'),
        title=post.get('title'),
        text=post.get('text'),
        media=_media_of(post),
        links=[link['url'] for link in (post.get('links') or []) if link.get('url')],
        sponsored=bool(post.get('sponsored')),
        source_label=source_label,
        like_count=post.get('like_count'),
        comment_count=post.get('comment_count'),
        raw=raw,
    )


class RedditAdapter(BaseAdapter):
    name = 'reddit'
    supported_source_kinds = ('home', 'subreddit', 'custom_feed')
    referer = 'https://www.reddit.com/'

    def _build_session(self):
        session = RedditSession(self.cookie_path)
        session.authenticate()
        return session

    def check(self):
        try:
            session = self.session()
            return AccountStatus(ok=True, state='ok',
                                 detail=f'Signed in as u/{session.username}.',
                                 username=session.username)
        except Exception as exc:  # noqa: BLE001 -- mapped to a status, never raised
            self.invalidate()
            return self.status_from_exception(exc)

    # -- discovery -------------------------------------------------------

    def _listing_path(self, source):
        kind, target = source.kind, (source.target or '').strip()
        if kind == 'home':
            return '/best.json'
        if kind == 'subreddit':
            if not target:
                raise AuthError('A subreddit source needs a subreddit name.')
            return f"/r/{target.strip('/').removeprefix('r/')}.json"
        if kind == 'custom_feed':
            match = MULTI_RE.search(target)
            if match:
                return f'/user/{match.group(1)}/m/{match.group(2)}/.json'
            user = self.session().username
            return f"/user/{user}/m/{target.strip('/')}/.json"
        raise AuthError(f'Reddit cannot ingest a "{kind}" source.')

    def _page(self, path, limit, cursor, source_label):
        params = {'limit': max(limit, 10), 'raw_json': 1}
        if cursor:
            params['after'] = cursor
        payload = self.session().get_json(path, **params)
        data = payload.get('data') or {}
        items = []
        for child in data.get('children') or []:
            post = child.get('data') or {}
            if not post.get('id'):
                continue
            items.append(to_item(parse_post(post, source_label), source_label, post))
            if len(items) >= limit:
                break
        return items, data.get('after')

    def discover(self, source, limit, cursor=None):
        path = self._listing_path(source)
        label = source.kind if source.kind == 'home' else f'{source.kind}:{source.target}'
        items, next_cursor = self._page(path, limit, cursor, label)

        if not items and source.kind == 'home' and not cursor:
            # An account with no subscriptions gets an empty /best listing --
            # exactly what the website shows there -- so fall back to
            # r/popular, which is what Reddit itself puts on an empty home page.
            log.info('Personalised home feed is empty (no subscriptions); '
                     'falling back to r/popular, which is what the site shows there')
            items, next_cursor = self._page(
                '/r/popular.json', limit, None, 'home:popular')

        log.info('reddit %s: %d item(s)%s', label, len(items),
                 ' (more available)' if next_cursor else '')
        return items, next_cursor
