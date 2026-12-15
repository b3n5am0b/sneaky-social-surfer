"""Instagram adapter.

Two things to keep in mind, both from FINDINGS.md:

* Persisted-query ids rotate and are resolved at runtime from the JS bundles.
  Instagram's homepage references several hundred bundles, so a cold resolve
  costs minutes -- resolved ids are cached for the life of the process and
  replayed into any session rebuilt after a cookie change.
* Carousel CDN URLs are quality-capped (720x960 where yt-dlp gets 1080x1440),
  so video always goes through the post permalink.
"""

import logging

from ..errors import AuthError
from ..platforms.instagram_feed import FeedDiscoverer
from ..platforms.instagram_profile import CreatorDiscoverer, normalise_handle
from ..platforms.instagram_session import InstagramSession
from ..types import AccountStatus, Actor, DiscoveredItem, MediaRef
from .base import BaseAdapter

log = logging.getLogger(__name__)

# Persisted-query ids, cached for the process lifetime. Survives a cookie
# rotation, which is the whole point: re-scanning ~567 bundles per rebuild
# would make a cookie paste feel broken.
_DOC_IDS: dict[str, str] = {}

# How far past the run's item budget to walk the home timeline, and the hard
# ceiling on that. Each extra step is one more GraphQL page, so this is the
# knob that trades fetch time against ever seeing anything but the top posts.
OVERFETCH = 4
OVERFETCH_CAP = 40


def _media_of(post):
    refs, position = [], 0
    for video in post.get('videos') or []:
        refs.append(MediaRef(
            kind='video',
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


def to_item(post, source_label):
    actor = post.get('actor') or {}
    return DiscoveredItem(
        id=post['post_id'],
        platform='instagram',
        type=post['type'],
        permalink=post['permalink'],
        actor=Actor(name=actor.get('name') or actor.get('username') or 'unknown',
                    username=actor.get('username'), url=actor.get('url')),
        created_at=post.get('created_at'),
        title=None,
        text=post.get('text'),
        media=_media_of(post),
        links=[],
        sponsored=bool(post.get('sponsored')),
        source_label=source_label or post.get('source') or 'home',
        like_count=post.get('like_count'),
        comment_count=post.get('comment_count'),
        raw={'story_id': post.get('story_id'),
             'attachment_styles': post.get('attachment_styles'),
             'source': post.get('source')},
    )


class InstagramAdapter(BaseAdapter):
    name = 'instagram'
    supported_source_kinds = ('home', 'creator')
    referer = 'https://www.instagram.com/'

    def _build_session(self):
        session = InstagramSession(self.cookie_path)
        # Seed the cache before authenticating so the first discover() of a
        # rebuilt session does not re-scan the bundles.
        session.prime_doc_ids(_DOC_IDS)
        session.authenticate()
        return session

    @staticmethod
    def _remember_doc_ids(session):
        _DOC_IDS.update(session.known_doc_ids())

    def check(self):
        try:
            session = self.session()
            name = session.username
            return AccountStatus(
                ok=True, state='ok',
                detail=f'Signed in as @{name}.' if name else 'Signed in.',
                username=name)
        except Exception as exc:  # noqa: BLE001 -- mapped to a status, never raised
            self.invalidate()
            return self.status_from_exception(exc)

    # -- discovery -------------------------------------------------------

    def discover(self, source, limit, cursor=None):
        session = self.session()
        include_sponsored = not self.settings.drop_sponsored

        if source.kind == 'home':
            discoverer = FeedDiscoverer(session)
            # Ask for more than the run wants. The timeline is short, stable
            # and returns no usable cursor, so stopping at `limit` means every
            # run re-reads the same first few posts and the reels further down
            # are never reached. The pipeline dedupes what comes back.
            # per_page stays small regardless: Instagram answers 429 to large
            # pages on a fresh session far more readily than to a slow walk
            # (FINDINGS.md section 12).
            raw_items = discoverer.discover(
                limit=min(limit * OVERFETCH, OVERFETCH_CAP),
                per_page=min(8, max(limit, 3)),
                include_sponsored=include_sponsored)
            label = 'home'
        elif source.kind == 'creator':
            handle = normalise_handle(source.target)
            raw_items = CreatorDiscoverer(session).discover(handle, limit=limit)
            label = f'creator:{handle}'
        else:
            raise AuthError(f'Instagram cannot ingest a "{source.kind}" source.')

        items = []
        try:
            for post in raw_items:
                items.append(to_item(post, post.get('source') or label))
        finally:
            self._remember_doc_ids(session)

        log.info('instagram %s: %d item(s)', label, len(items))
        # Instagram's feed cursor is only meaningful inside one walk: the
        # timeline is re-ranked between sessions, so a stored cursor points at
        # nothing useful next run. Dedupe on item id does the work instead.
        return items, None
