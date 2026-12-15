"""Shared adapter machinery.

Subclasses supply the platform-specific parts -- building a session, checking
it, and walking a source -- and inherit the parts that are identical
everywhere: where files land, the all-or-nothing download, session reuse across
fetch runs, and turning an exception into an ``AccountStatus``.
"""

import logging
import shutil
from pathlib import Path

from ..errors import AuthError, NotFound, PlatformError, state_for
from ..media import DownloadError, MediaFetcher, safe_name
from ..types import AccountStatus, MediaRef, Source

log = logging.getLogger(__name__)

# Which subdirectory each item type's media goes in, under
# <vault>/media/<platform>/.
MEDIA_DIRS = {
    'reel': 'reels',
    'video': 'videos',
    'photo': 'photos',
    'album': 'albums',
    'link': 'links',
    'text': 'posts',
}

# Item types that are expected to produce no files at all.
MEDIALESS = ('link', 'text')


class BaseAdapter:
    name = ''
    supported_source_kinds: tuple[str, ...] = ()

    # Referer the platform's CDN will accept for a direct photo fetch.
    referer = ''

    def __init__(self, settings, cookie_store):
        self.settings = settings
        self.cookies = cookie_store
        self._session = None
        self._session_mtime = None

    # -- session reuse ---------------------------------------------------

    @property
    def cookie_path(self):
        return self.cookies.path(self.name)

    def _build_session(self):
        raise NotImplementedError

    def session(self):
        """Return a live session, rebuilding it when the cookie file changes.

        Reuse matters: Instagram's homepage references several hundred JS
        bundles and resolving a persisted-query id from cold costs minutes, so
        a session is kept for the life of the process.
        """
        path = self.cookie_path
        if not path.exists():
            raise AuthError(
                f'No {self.name} cookies have been saved yet. Paste a cookies.txt export '
                'in Settings.')
        mtime = path.stat().st_mtime
        if self._session is None or mtime != self._session_mtime:
            if self._session is not None:
                log.info('%s cookies changed; rebuilding the session', self.name)
            self._session = self._build_session()
            self._session_mtime = mtime
        return self._session

    def invalidate(self):
        self._session = None
        self._session_mtime = None

    # -- status ----------------------------------------------------------

    def status_from_exception(self, exc):
        """An AccountStatus for a failure. Never includes a cookie value."""
        detail = str(exc) if isinstance(exc, PlatformError) else (
            f'Unexpected {type(exc).__name__} while talking to {self.name}.')
        return AccountStatus(ok=False, state=state_for(exc), detail=detail[:500],
                             username=None)

    def check(self) -> AccountStatus:
        raise NotImplementedError

    # -- discovery ---------------------------------------------------------

    def discover(self, source, limit, cursor):
        raise NotImplementedError

    # -- download ----------------------------------------------------------

    def budget_for(self, source, limit):
        """How much of the platform's run budget one source may spend.

        The default gives every source the whole budget, which is right while a
        platform's sources are independent listings. An adapter whose sources
        compete for one rate limit overrides this to carve the budget up.
        """
        return limit

    def item_dir(self, item):
        sub = MEDIA_DIRS.get(item.type, 'other')
        return (self.settings.media_dir / self.name / sub / safe_name(item.id, 'item'))

    def validate_source(self, kind, target):
        """Probe a target and report whether it resolves. Never raises.

        Returns ``(state, detail)`` where state is one of:

        * ``'ok'`` -- the target answered with at least one item;
        * ``'not_found'`` -- the platform says there is nothing there;
        * ``'unknown'`` -- the probe could not get an answer.

        The third case is the important one. Expired cookies, a 429 and a
        checkpoint all prevent a lookup without saying anything about the
        handle, and reporting those as "not found" gets a *correct* creator
        deleted, because that is what a user does when told a name is wrong.

        The default implementation runs a one-item discovery, which is the only
        thing guaranteed to exist for every platform. It costs one page fetch.
        """
        if not target:
            # 'home' and 'saved' have no target to be wrong about.
            return 'ok', None
        probe = Source(id=None, platform=self.name, kind=kind, target=target)
        try:
            items, _ = self.discover(probe, 1, None)
        except NotFound as exc:
            return 'not_found', str(exc)
        except PlatformError as exc:
            return 'unknown', f'Could not check: {exc}'
        except Exception as exc:  # noqa: BLE001 -- a probe must not 500 the add
            log.warning('%s: probing %r failed: %s', self.name, kind, exc)
            return 'unknown', f'Could not check: {exc}'
        if not items:
            return 'not_found', (
                f'{self.name} returned nothing for "{target}". The handle may be '
                'wrong, or the account may have no videos to read.')
        return 'ok', f'Found {len(items)} item(s).'

    def fetcher(self, on_demand=False, max_height=None):
        """The downloader for one item.

        ``on_demand`` is a user pressing play on a deferred item: the duration
        cap comes off, because its length is the thing they asked for, and the
        size cap is raised, because they are waiting for this exact video.

        ``max_height`` is the quality preference and applies either way. The
        caller resolves it, because it lives in the database and an adapter has
        no connection; None means no cap, which is what the tests and the CLI
        get.
        """
        if on_demand:
            return MediaFetcher(
                self.settings.vault_dir, self.cookie_path, self.referer,
                timeout=self.settings.ondemand_timeout,
                max_video_mb=self.settings.ondemand_max_mb,
                max_video_seconds=None,
                max_height=max_height)
        return MediaFetcher(self.settings.vault_dir, self.cookie_path, self.referer,
                            timeout=self.settings.download_timeout,
                            max_video_mb=self.settings.max_video_mb,
                            max_video_seconds=self.settings.max_video_seconds,
                            max_height=max_height)

    def download(self, item, dest_dir=None, on_demand=False, max_height=None):
        """Fetch every media file for one item, all-or-nothing.

        Each item owns a directory, so cleaning up a partial download is a
        single rmtree -- no half-complete carousels left behind.
        """
        dest = Path(dest_dir) if dest_dir else self.item_dir(item)
        fetcher = self.fetcher(on_demand, max_height)
        videos = [m for m in item.media if m.kind == 'video']
        photos = [m for m in item.media if m.kind == 'photo']
        if on_demand and not videos and item.type in ('video', 'reel'):
            # A deferred item stored only its poster. The video is the thing
            # being asked for now, and the permalink is where it lives.
            videos = [MediaRef(kind='video', url=item.permalink, position=0)]
        stem = safe_name(item.id, 'item')

        try:
            files = []
            if videos and item.type == 'album':
                # One yt-dlp pass covers every video child at its best
                # rendition; per-child passes would re-resolve the carousel.
                files += fetcher.fetch_album_videos(item.permalink, dest, stem)
            else:
                for index, ref in enumerate(videos):
                    files.append(fetcher.fetch_video(
                        ref.url or item.permalink, dest, f'{stem}_v{index}', ref))
            for index, ref in enumerate(photos):
                files.append(fetcher.fetch_photo(ref.url, dest, f'{stem}_p{index}', ref))

            if not files and item.type not in MEDIALESS:
                raise DownloadError('no media file could be retrieved for this item')
        except BaseException:
            shutil.rmtree(dest, ignore_errors=True)
            raise
        return files
