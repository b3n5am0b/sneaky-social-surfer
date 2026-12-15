"""YouTube adapter.

Two kinds of item come out of the same feed and they are treated differently:

* **Shorts** behave like every other platform here -- prefetched during the
  run, visible once the file is on disk.
* **Long-form video** is deferred. A twenty-minute upload costs more vault
  than a day of reels and most of the feed never gets watched, so discovery
  stores the metadata and a thumbnail, and the file is fetched only when
  someone presses play.

Nothing above this adapter knows the difference: it sets ``deferred`` on the
item and the pipeline and the API take it from there.
"""

import logging

from ..errors import AuthError
from ..platforms.youtube_api import (
    FEEDS,
    account_name,
    best_thumbnail,
    flat_playlist,
    is_short,
    watch_url,
)
from ..types import AccountStatus, Actor, DiscoveredItem, MediaRef
from .base import BaseAdapter

log = logging.getLogger(__name__)

# Over-fetch the listing: the home feed repeats heavily between runs, so asking
# for exactly the run budget means re-reading the same rows and storing nothing.
OVERFETCH = 2
# Shorts are a thin slice of the home page -- roughly one row in twenty-odd --
# so that source has to read much further to fill the same budget.
SHORTS_OVERFETCH = 12
OVERFETCH_CAP = 120


def to_item(entry, source_label, channel_hint=None):
    permalink = watch_url(entry)
    if not permalink:
        return None

    short = is_short(entry)
    thumbnail = best_thumbnail(entry)
    media = []
    if short:
        # yt-dlp resolves the best rendition from the watch page itself; never
        # hand it a stream URL.
        media.append(MediaRef(kind='video', url=permalink, position=0,
                              duration=entry.get('duration'),
                              remote_id=str(entry.get('id') or '')))
    elif thumbnail:
        # A deferred item still needs something to show: the poster is the
        # only thing fetched up front.
        # The duration belongs to the video, not to this JPEG, but the poster
        # is the only row a deferred item has -- and knowing a video is 40
        # minutes long is most of why you would decline to download it.
        media.append(MediaRef(kind='photo', url=thumbnail, position=0,
                              duration=entry.get('duration'),
                              remote_id=str(entry.get('id') or '')))

    name = entry.get('channel') or entry.get('uploader') or channel_hint or 'unknown'
    return DiscoveredItem(
        id=f"yt_{entry.get('id')}",
        platform='youtube',
        type='reel' if short else 'video',
        permalink=permalink,
        actor=Actor(name=name, username=entry.get('uploader_id'),
                    url=entry.get('channel_url') or entry.get('uploader_url')),
        created_at=entry.get('timestamp') or entry.get('release_timestamp'),
        title=entry.get('title'),
        text=entry.get('description'),
        media=media,
        sponsored=False,
        source_label=source_label,
        like_count=None,
        comment_count=entry.get('view_count'),
        raw={'duration': entry.get('duration'), 'thumbnail': thumbnail,
             'short': short},
        deferred=not short,
    )


class YouTubeAdapter(BaseAdapter):
    name = 'youtube'
    supported_source_kinds = ('home', 'shorts', 'subscriptions', 'creator')
    referer = 'https://www.youtube.com/'

    def _build_session(self):
        # yt-dlp is handed the cookie file per call; there is no session object
        # to keep warm. The base class still wants something non-None.
        return self.cookie_path

    def check(self):
        try:
            name = account_name(self.cookie_path)
            return AccountStatus(
                ok=True, state='ok',
                detail=f'Signed in as {name}.' if name else 'Signed in.',
                username=name)
        except Exception as exc:  # noqa: BLE001 -- mapped to a status, never raised
            self.invalidate()
            return self.status_from_exception(exc)

    def _url_for(self, source):
        if source.kind == 'shorts':
            # The Shorts shelf is not a separate listing: yt-dlp flattens the
            # home page's rows into one entry list, and the shelf's items are
            # the ones whose watch URL is /shorts/. Filtering is done after.
            return FEEDS['home'], 'shorts'
        if source.kind in FEEDS:
            return FEEDS[source.kind], source.kind
        if source.kind == 'creator':
            handle = (source.target or '').strip().strip('/')
            if not handle:
                raise AuthError('A YouTube creator source needs a channel handle.')
            if not handle.startswith('http'):
                at = handle if handle.startswith('@') else f'@{handle}'
                handle = f'https://www.youtube.com/{at}'
            return f'{handle}/videos', f'creator:{source.target}'
        raise AuthError(f'YouTube cannot ingest a "{source.kind}" source.')

    def discover(self, source, limit, cursor=None):
        url, label = self._url_for(source)
        only_shorts = source.kind == 'shorts'
        # The shorts shelf is a small slice of the home page, so that source
        # has to read further down to find its budget. Every other source
        # takes a modest over-fetch and stops.
        reach = limit * (SHORTS_OVERFETCH if only_shorts else OVERFETCH)
        data = flat_playlist(self.cookie_path, url, min(reach, OVERFETCH_CAP))
        channel_hint = data.get('channel') or data.get('uploader')

        items, shorts, skipped = [], 0, 0
        for entry in data.get('entries') or []:
            if not entry or not entry.get('id'):
                continue
            item = to_item(entry, label, channel_hint)
            if item is None:
                continue
            if only_shorts and item.deferred:
                # Long-form from the same page belongs to the home source.
                skipped += 1
                continue
            if len(items) >= limit:
                break
            shorts += int(not item.deferred)
            items.append(item)

        log.info('youtube %s: %d item(s), %d short(s) to prefetch, %d deferred%s',
                 label, len(items), shorts, len(items) - shorts,
                 f', {skipped} long-form skipped' if skipped else '')
        # The flat listing has no cursor worth keeping: YouTube re-ranks the
        # home feed per request, and dedupe on video id does the work.
        return items, None
