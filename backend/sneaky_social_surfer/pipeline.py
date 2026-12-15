"""The fetch pipeline.

    discover -> upsert items (media_state='pending'), dedupe on id AND permalink
    download -> media_state='downloading' -> fetch all media for the item
                all files ok   -> 'complete'
                any file fails -> 'failed' + media_error, partial files removed
                nothing to fetch (link/text) -> 'skipped'

An item becomes visible in the feed only at 'complete'. Downloads are
all-or-nothing per item, so a carousel is never half on disk.
"""

import logging
import time

from . import repo, retention
from .breaker import Breakers
from .config import quality_height
from .errors import NotFound, PlatformError, error_for_state
from .media import DownloadError
from .types import Actor, DiscoveredItem, MediaRef, Source

log = logging.getLogger(__name__)

# How many pending items one run is willing to download, relative to the
# platform's items-per-run budget. Discovery usually outruns downloading, so a
# run also works through the backlog it left behind last time. An adapter whose
# budget is an outright rate-limit ceiling sets its own ``download_factor``.
DOWNLOAD_BUDGET_FACTOR = 2


def source_from_row(row):
    return Source(id=row['id'], platform=row['platform'], kind=row['kind'],
                  target=row['target'], enabled=bool(row['enabled']),
                  cursor=row['cursor'])


class Pipeline:
    def __init__(self, conn, settings, registry):
        self.conn = conn
        self.settings = settings
        self.registry = registry
        self.breakers = Breakers(conn, settings)

    # -- account health ---------------------------------------------------

    def check_account(self, platform):
        """Run an adapter's own health check and record it."""
        adapter = self.registry.get(platform)
        status = adapter.check()
        repo.set_account_status(self.conn, platform, status)
        log.info('%s account check: %s', platform, status.state)
        return status

    # -- discovery ---------------------------------------------------------

    def _discover_source(self, adapter, source, limit):
        """Discover one source and store whatever is new."""
        items, next_cursor = adapter.discover(source, limit, source.cursor)

        if self.settings.drop_sponsored:
            kept = [item for item in items if not item.sponsored]
            if len(kept) != len(items):
                log.info('%s: dropped %d sponsored item(s)',
                         source.label, len(items) - len(kept))
            items = kept

        stored = 0
        for item in items:
            if not item.permalink:
                continue
            if repo.upsert_item(self.conn, item, source.id):
                stored += 1
        self.conn.commit()

        # Walk deeper next run when the platform gave us a cursor worth keeping.
        # If a cursored run found nothing new we have reached the bottom of what
        # this source will give us, so start again from the top -- unless the
        # source is a finite backlog being drained, where a page of duplicates
        # is just a page to walk past.
        draining = source.kind in getattr(adapter, 'exhaustive_kinds', ())
        if next_cursor and (stored or draining or not source.cursor):
            repo.set_source_cursor(self.conn, source.id, next_cursor)
        elif source.cursor and not stored:
            log.info('%s: cursored page had nothing new; restarting from the top',
                     source.label)
            repo.set_source_cursor(self.conn, source.id, None)

        log.info('%s: %d discovered, %d new', source.label, len(items), stored)
        return len(items), stored

    # -- download -----------------------------------------------------------

    def download_requested(self, limit=2):
        """Fulfil items a user pressed play on.

        Deliberately outside the per-platform run budget and the breaker: this
        is one person waiting on one video they asked for by name, not a crawl.
        """
        done = []
        for row in repo.requested_items(self.conn, limit):
            adapter = self.registry.get(row['platform'])
            log.info('%s: on-demand download requested', row['id'])
            done.append((row['id'], self._download_item(adapter, row, on_demand=True)))
        return done

    def video_quality_height(self):
        """Height cap for the next download, read fresh from the database.

        Read per item rather than once per run: changing quality in Settings
        should affect the next video, not the run after next. It is one
        primary-key lookup against a table with a handful of rows.
        """
        return quality_height(
            repo.get_setting(self.conn, 'video_quality', self.settings.video_quality))

    def _download_item(self, adapter, row, on_demand=False):
        """Fetch one item's media. Returns the resulting media_state."""
        item_id = row['id']
        repo.set_media_state(self.conn, item_id, 'downloading')
        self.conn.commit()

        item = self._rebuild_item(row)
        try:
            files = adapter.download(item, on_demand=on_demand,
                                     max_height=self.video_quality_height())
        except DownloadError as exc:
            retention.delete_item_media(self.conn, self.settings, item_id)
            repo.set_media_state(self.conn, item_id, 'failed', str(exc))
            self.conn.commit()
            log.warning('%s: download failed: %s', item_id, exc)
            return 'failed'
        except PlatformError:
            # Session-level problems are the platform's, not this item's: leave
            # it pending so the next run retries it.
            repo.set_media_state(self.conn, item_id, 'pending')
            self.conn.commit()
            raise
        except Exception as exc:  # noqa: BLE001 -- one bad item must not kill a run
            retention.delete_item_media(self.conn, self.settings, item_id)
            repo.set_media_state(self.conn, item_id, 'failed',
                                 f'{type(exc).__name__}: {exc}')
            self.conn.commit()
            log.exception('%s: unexpected download error', item_id)
            return 'failed'

        if not files:
            # A link or text post has nothing to download; it is not a failure.
            repo.set_media_state(self.conn, item_id, 'skipped',
                                 'no media on this post')
            self.conn.commit()
            return 'skipped'

        repo.replace_media_files(self.conn, item_id, files)
        repo.set_media_state(self.conn, item_id, 'complete')
        self.conn.commit()
        log.info('%s: %d file(s), %.1f MB', item_id, len(files),
                 sum(f.bytes for f in files) / 1024 ** 2)
        return 'complete'

    @staticmethod
    def _rebuild_item(row):
        """Rebuild the DiscoveredItem an adapter needs in order to download.

        Discovery and download are separate steps, so the media references have
        to survive in the database between them -- otherwise a restart mid-run
        would strand every pending item. Only the fields ``download`` reads are
        reconstructed.
        """
        return DiscoveredItem(
            id=row['id'], platform=row['platform'], type=row['type'],
            permalink=row['permalink'],
            actor=Actor(name=row['author_name'] or 'unknown'),
            media=[MediaRef(**ref) for ref in repo.stored_media_refs(row)],
        )

    # -- runs ---------------------------------------------------------------

    def run_platform(self, platform, run_id=None):
        """One fetch run for one platform: check, discover, download."""
        summary = {'platform': platform, 'found': 0, 'stored': 0,
                   'downloaded': 0, 'failed': 0, 'not_found': 0,
                   'status': 'ok', 'error': None}
        account = repo.account(self.conn, platform)
        if account is not None and not account['enabled']:
            summary.update(status='skipped', error='platform disabled in Settings')
            return summary

        allowed, reason = self.breakers.allows(platform)
        if not allowed:
            log.info('%s: skipping run, %s', platform, reason)
            summary.update(status='rate_limited', error=reason)
            if run_id:
                repo.finish_run(self.conn, run_id, 'rate_limited', error=reason)
            return summary

        run_id = run_id or repo.start_run(self.conn, platform)
        adapter = self.registry.get(platform)
        limits = self.settings.limits(platform)

        try:
            status = self.check_account(platform)
            if not status.ok:
                raise error_for_state(status.state, status.detail)

            rows = repo.sources(self.conn, platform=platform, enabled_only=True)
            if not rows:
                log.info('%s: no enabled sources', platform)
            for row in rows:
                source = source_from_row(row)
                try:
                    found, stored = self._discover_source(
                        adapter, source,
                        adapter.budget_for(source, limits.items_per_run))
                except NotFound as exc:
                    # One target that does not exist is not a platform failure.
                    # Flagging the row and carrying on is the whole point: the
                    # alternative aborts the run and opens the breaker over a
                    # typo in one handle, taking every other source with it.
                    repo.set_source_check(self.conn, source.id, 'not_found', str(exc))
                    log.warning('%s: %s', source.label, exc)
                    summary['not_found'] += 1
                    continue
                # Any successful read clears a stale flag -- a page that was
                # briefly gone, or a handle the user has since corrected.
                repo.set_source_check(self.conn, source.id, 'ok', None)
                summary['found'] += found
                summary['stored'] += stored

            factor = getattr(adapter, 'download_factor', DOWNLOAD_BUDGET_FACTOR)
            budget = max(1, limits.items_per_run * factor)
            deadline = time.monotonic() + self.settings.run_budget_sec
            for row in repo.pending_items(self.conn, platform, budget):
                if time.monotonic() > deadline:
                    # The rest stay pending and are picked up next run, rather
                    # than a run overrunning its own interval.
                    log.info('%s: run budget spent; %s and later stay pending',
                             platform, row['id'])
                    summary['status'] = 'partial'
                    break
                state = self._download_item(adapter, row)
                if state == 'complete':
                    summary['downloaded'] += 1
                elif state == 'failed':
                    summary['failed'] += 1

            repo.mark_fetched(self.conn, platform)
            self.breakers.record_success(platform)
            if summary['failed'] or summary['not_found']:
                summary['status'] = 'partial'
        except PlatformError as exc:
            self.breakers.record_failure(platform, exc)
            summary['status'] = (
                'rate_limited' if exc.state == 'rate_limited' else 'failed')
            summary['error'] = str(exc)
            adapter.invalidate()
            log.warning('%s run failed (%s): %s', platform, exc.state, exc)
        except Exception as exc:  # noqa: BLE001 -- a run must never kill the worker
            self.breakers.record_failure(platform, exc)
            summary.update(status='failed', error=f'{type(exc).__name__}: {exc}')
            adapter.invalidate()
            log.exception('%s run failed unexpectedly', platform)

        repo.finish_run(self.conn, run_id, summary['status'], summary['found'],
                        summary['stored'], summary['error'])
        return summary

    def run_all(self, platforms=None):
        results = [self.run_platform(p) for p in (platforms or self.registry.names)]
        retention.evict(self.conn, self.settings)
        return results
