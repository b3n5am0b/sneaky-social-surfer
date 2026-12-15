"""Facebook adapter.

The most fragile of the three, and the brief is honest about why: persisted
query ids rotate, the Comet response is a stream of JSON chunks rather than one
document, getting the GraphQL variables wrong fails *quietly*, and Facebook
serves JPEG from URLs ending ``.png``. All four are handled in the ported
platform modules; this adapter only normalises the result.

Item ids arrive un-namespaced from the CLI POC's parser, so they are prefixed
``fb_`` here -- ids are globally unique across platforms by contract.
"""

import logging
import re
import time

from ..errors import AuthError, PlatformError
from ..platforms.facebook_feed import FeedDiscoverer
from ..platforms.facebook_following import list_following, self_handle
from ..platforms.facebook_reels import (
    CreatorReelsDiscoverer,
    fetch_reels,
    normalise_handle,
)
from ..platforms.facebook_saved import SavedReelsDiscoverer
from ..platforms.facebook_session import FacebookSession
from ..types import AccountStatus, Actor, DiscoveredItem, MediaRef
from .base import BaseAdapter

log = logging.getLogger(__name__)

_DOC_IDS: dict[str, str] = {}

# The saved collection's fixed slice of the hourly budget. It is small and
# finite -- a backlog of tens of reels, not a firehose -- so it gets enough to
# drain over a day or so and leaves the rest to the sources that keep
# producing. Everything not spent here goes to the home source.
SAVED_PER_RUN = 5

# How the home source then splits what is left. The news feed is re-ranked per
# request and hands back no cursor worth keeping, so leaning on it means
# re-reading the same few stories forever; the followed-accounts list is stable
# and is where the content the user actually asked for lives.
HOME_SHARE = 0.2

# Ceiling on reels taken from one creator in a run, so a single prolific
# account cannot eat the whole walk. The actual per-creator share is derived
# from the budget and how many accounts there are to spread it over; this is
# also roughly how many reels a reels tab inlines, so asking for more would
# just come back empty.
PER_CREATOR_CAP = 10

# The following list changes rarely and the tab is a multi-megabyte page.
FOLLOWING_TTL_SEC = 6 * 3600
_FOLLOWING: dict[str, object] = {'at': 0.0, 'entries': []}

NAME_RE = re.compile(r'"CurrentUserInitialData",\[\],\{.{0,2000}?"NAME":"([^"]{1,80})"', re.S)


def _media_of(post):
    refs, position = [], 0
    for video in post.get('videos') or []:
        duration_ms = video.get('duration_ms')
        refs.append(MediaRef(
            kind='video',
            # The permalink, never ``direct_url``: the payload URL is the
            # progressive rendition and is sometimes video-only.
            url=video.get('url') or post.get('permalink'),
            position=position,
            width=video.get('width'),
            height=video.get('height'),
            duration=round(duration_ms / 1000, 3) if duration_ms else None,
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
        id=f"fb_{post['post_id']}",
        platform='facebook',
        type=post['type'],
        permalink=post['permalink'],
        actor=Actor(name=actor.get('name') or 'unknown', username=None,
                    url=actor.get('url')),
        created_at=post.get('created_at'),
        title=(post.get('links') or [{}])[0].get('title') if post.get('links') else None,
        text=post.get('text'),
        media=_media_of(post),
        links=[link['url'] for link in (post.get('links') or []) if link.get('url')],
        sponsored=bool(post.get('sponsored')),
        source_label=source_label,
        like_count=None,
        comment_count=None,
        raw={'story_id': post.get('story_id'),
             'attachment_styles': post.get('attachment_styles')},
    )


class FacebookAdapter(BaseAdapter):
    name = 'facebook'
    supported_source_kinds = ('home', 'creator', 'saved')
    # The saved collection is a finite backlog being drained, so its cursor
    # must keep advancing even through a page where everything is already in
    # the vault. Restarting at the top would pin it to the first page.
    exhaustive_kinds = ('saved',)
    referer = 'https://www.facebook.com/'

    def _build_session(self):
        self._saved = None
        session = FacebookSession(self.cookie_path)
        session.prime_doc_ids(_DOC_IDS)
        session.authenticate()
        return session

    @staticmethod
    def _remember_doc_ids(session):
        _DOC_IDS.update(session.known_doc_ids())

    def check(self):
        try:
            session = self.session()
            match = NAME_RE.search(session.home_html)
            name = match.group(1) if match else None
            return AccountStatus(
                ok=True, state='ok',
                detail=f'Signed in as {name}.' if name else 'Signed in.',
                username=name)
        except Exception as exc:  # noqa: BLE001 -- mapped to a status, never raised
            self.invalidate()
            return self.status_from_exception(exc)

    # -- discovery -------------------------------------------------------

    # The hourly budget is a rate-limit ceiling, not a backlog allowance: a run
    # downloads what it discovered and no more.
    download_factor = 1

    def budget_for(self, source, limit):
        """Split the hourly budget across the Facebook sources.

        The saved collection takes a small fixed slice; the home source -- which
        is really the followed-accounts walk with a dash of news feed -- takes
        the rest. A creator source named explicitly is its own request and gets
        the full budget.
        """
        if source.kind == 'saved':
            return min(SAVED_PER_RUN, limit)
        if source.kind == 'home':
            return max(1, limit - SAVED_PER_RUN)
        return limit

    def saved(self, session):
        """The saved-reels walker, kept so its tokens survive between runs."""
        if getattr(self, '_saved', None) is None:
            self._saved = SavedReelsDiscoverer(session)
        return self._saved

    def following(self, session, force=False):
        """The accounts this session follows, cached for the process."""
        fresh = time.time() - float(_FOLLOWING['at']) < FOLLOWING_TTL_SEC
        if _FOLLOWING['entries'] and fresh and not force:
            return list(_FOLLOWING['entries'])
        entries = list_following(session)
        if entries:
            _FOLLOWING['entries'] = entries
            _FOLLOWING['at'] = time.time()
        return entries

    def _walk_creators(self, session, budget, offset):
        """Pull reels from the followed accounts, starting at `offset`.

        Returns (posts, next_offset). The offset rides in the source cursor so
        consecutive runs land on different creators instead of re-reading the
        same first few every time.
        """
        entries = self.following(session)
        if not entries or budget <= 0:
            return [], offset

        # Spread the budget over the accounts there are rather than draining
        # the first few: 24 reels across 8 accounts is 3 each, across 2 is the
        # cap each.
        per_creator = max(1, min(PER_CREATOR_CAP,
                                 -(-budget // len(entries))))

        posts, visited = [], 0
        while visited < len(entries) and len(posts) < budget:
            entry = entries[(offset + visited) % len(entries)]
            visited += 1
            try:
                reels = fetch_reels(session, entry['url'], limit=per_creator,
                                    owner_hint=entry['name'])
            except PlatformError as exc:
                # One unreachable profile must not end the walk; a broken
                # session will fail the next one too and surface then.
                log.info('facebook following: skipping %s (%s)', entry['name'], exc)
                continue
            for reel in reels:
                reel['source'] = 'following'
                reel.setdefault('actor', {})
                if not (reel['actor'] or {}).get('name'):
                    reel['actor'] = dict(reel.get('actor') or {}, name=entry['name'])
            posts.extend(reels)

        return posts[:budget], (offset + visited) % len(entries)

    @staticmethod
    def _offset_of(cursor):
        try:
            return max(0, int(cursor))
        except (TypeError, ValueError):
            return 0

    def discover(self, source, limit, cursor=None):
        session = self.session()
        include_sponsored = not self.settings.drop_sponsored
        next_cursor = None

        if source.kind == 'home':
            # Most of the budget goes to the followed accounts; the news feed
            # keeps a small share so anything they share still shows up.
            home_budget = max(1, round(limit * HOME_SHARE))
            creator_budget = max(0, limit - home_budget)

            offset = self._offset_of(cursor)
            raw_items, next_offset = self._walk_creators(session, creator_budget, offset)
            log.info('facebook following: %d reel(s) from creators %d..%d of %d',
                     len(raw_items), offset, next_offset,
                     len(_FOLLOWING['entries'] or []))
            next_cursor = str(next_offset)

            raw_items = list(raw_items) + list(FeedDiscoverer(session).discover(
                limit=home_budget, per_page=min(5, max(home_budget, 2)),
                include_sponsored=include_sponsored))
            label = 'home'
        elif source.kind == 'saved':
            # One bite per run: the collection can be hundreds of reels and
            # Facebook answers a burst with 429.
            raw_items, next_cursor = self.saved(session).discover(
                source.target or self_handle(session), limit=limit, cursor=cursor)
            label = 'saved'
        elif source.kind == 'creator':
            handle = normalise_handle(source.target)
            raw_items = CreatorReelsDiscoverer(session).discover(handle, limit=limit)
            label = f'creator:{handle}'
        else:
            raise AuthError(f'Facebook cannot ingest a "{source.kind}" source.')

        items, skipped = [], 0
        try:
            for post in raw_items:
                if not post.get('post_id') or not post.get('permalink'):
                    # Without a permalink there is nothing to hand yt-dlp and
                    # no stable key for the item.
                    skipped += 1
                    continue
                items.append(to_item(post, post.get('source') or label))
        finally:
            self._remember_doc_ids(session)

        log.info('facebook %s: %d item(s)%s', label, len(items),
                 f', {skipped} without a permalink' if skipped else '')
        # The news feed cursor is bound to the session that issued it and is
        # never persisted; the cursor returned here is the creator-rotation
        # offset, which is session-independent.
        return items, next_cursor
