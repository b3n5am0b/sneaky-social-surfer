"""The fetch loop.

A separate process from the API on purpose: a run takes minutes -- yt-dlp,
ffmpeg merges, several HTTP round trips per item -- and must never sit in front
of a request.

Scheduling rules, all from POC2_BRIEF.md section 5:

* one interval job per platform, with randomised jitter so a restart does not
  line every platform up on the same minute;
* a short poll for runs the API queued, which is how "Fetch now" crosses the
  process boundary;
* a periodic eviction pass so the vault cap holds even if no fetch is running.
"""

import logging
import signal
import sys
from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.blocking import BlockingScheduler

from . import db, repo, retention
from .adapters import Registry
from .config import PLATFORMS, get_settings
from .cookies import CookieStore
from .pipeline import Pipeline

log = logging.getLogger(__name__)

QUEUE_POLL_SEC = 15
EVICT_INTERVAL_MIN = 30

# Stagger the first run of each platform so a cold start does not hit three
# platforms at once.
FIRST_RUN_STAGGER_SEC = 60


def configure_logging(level):
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format='%(asctime)s %(levelname)-7s %(name)s: %(message)s',
        stream=sys.stdout)
    # yt-dlp is noisy and its output can echo URLs we would rather not log.
    logging.getLogger('apscheduler').setLevel(logging.WARNING)


class Worker:
    def __init__(self, settings):
        self.settings = settings
        settings.ensure_dirs()
        self.conn = db.init(settings.db_path, PLATFORMS)
        self.registry = Registry(settings, CookieStore(settings.cookie_dir))
        self.pipeline = Pipeline(self.conn, settings, self.registry)
        self.scheduler = BlockingScheduler(timezone='UTC')

    def fetch(self, platform):
        log.info('--- scheduled run: %s ---', platform)
        summary = self.pipeline.run_platform(platform)
        log.info('--- %s: %s (%d new, %d downloaded, %d failed) ---', platform,
                 summary['status'], summary['stored'], summary['downloaded'],
                 summary['failed'])
        retention.evict(self.conn, self.settings)

    def drain_queue(self):
        """Run anything the API queued, and fulfil any play-now request.

        On-demand downloads are checked first and on every poll: someone is
        watching a spinner, and a fetch run can take minutes.
        """
        self.pipeline.download_requested()

        rows = repo.claim_queued_runs(self.conn)
        for row in rows:
            log.info('--- manual run %d: %s ---', row['id'], row['platform'])
            self.pipeline.run_platform(row['platform'], run_id=row['id'])
        if rows:
            retention.evict(self.conn, self.settings)

    def schedule(self):
        if not self.settings.fetch_enabled:
            log.warning('FETCH_ENABLED is false: no automatic runs will be scheduled. '
                        '"Fetch now" in Settings still works.')
        else:
            for index, platform in enumerate(self.registry.names):
                limits = self.settings.limits(platform)
                interval = limits.interval_min * 60
                # A cold start should produce something well before the first
                # full interval elapses, but not three platforms at once.
                first_run = datetime.now(UTC) + timedelta(
                    seconds=(index + 1) * FIRST_RUN_STAGGER_SEC)
                self.scheduler.add_job(
                    self.fetch, 'interval', args=[platform], id=f'fetch:{platform}',
                    seconds=interval, start_date=first_run,
                    jitter=max(1, int(interval * self.settings.jitter_frac)),
                    max_instances=1, coalesce=True, misfire_grace_time=interval)
                log.info('%s: every %d min (+/- %d%%), %d items per run, first run %s',
                         platform, limits.interval_min,
                         int(self.settings.jitter_frac * 100), limits.items_per_run,
                         first_run.strftime('%H:%M:%SZ'))

        self.scheduler.add_job(self.drain_queue, 'interval', seconds=QUEUE_POLL_SEC,
                               id='queue', max_instances=1, coalesce=True)
        self.scheduler.add_job(retention.evict, 'interval',
                               args=[self.conn, self.settings],
                               minutes=EVICT_INTERVAL_MIN, id='evict',
                               max_instances=1, coalesce=True)

    def run(self):
        self.schedule()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: self.scheduler.shutdown(wait=False))
        log.info('Worker started. Vault %s, DB %s',
                 self.settings.vault_dir, self.settings.db_path)
        self.scheduler.start()


def main():
    settings = get_settings()
    configure_logging(settings.log_level)
    Worker(settings).run()


if __name__ == '__main__':
    main()
