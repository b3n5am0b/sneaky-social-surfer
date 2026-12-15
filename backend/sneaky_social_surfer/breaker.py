"""Backoff and circuit breaking.

Three separate mechanisms, because they answer three different questions:

* **jitter** -- when should the next scheduled run happen, so that a restart
  does not line every platform up on the same minute forever;
* **backoff** -- how long to wait after a 429 before touching this platform
  again, doubling per consecutive failure;
* **the breaker** -- when to stop entirely. After ``BREAKER_FAILURES``
  consecutive failed runs a platform is disabled for ``BREAKER_HOURS`` and that
  shows up in Settings. A challenge opens the breaker immediately: a checkpoint
  is never going to clear itself, and retrying it looks exactly like an attack.
"""

import logging
import random
import time

from .errors import ChallengeRequired, RateLimited

log = logging.getLogger(__name__)

# First backoff step after a rate limit, doubling per consecutive failure.
BACKOFF_BASE_SEC = 15 * 60
BACKOFF_MAX_SEC = 6 * 60 * 60


def backoff_seconds(failures):
    """Exponential backoff for the nth consecutive failure (1-based)."""
    step = BACKOFF_BASE_SEC * (2 ** max(0, failures - 1))
    return min(step, BACKOFF_MAX_SEC)


def with_jitter(interval_sec, frac):
    """Spread scheduled runs so platforms do not synchronise."""
    if frac <= 0:
        return interval_sec
    spread = interval_sec * frac
    return max(60, int(interval_sec + random.uniform(-spread, spread)))


class Breakers:
    """Per-platform breaker state, persisted so a restart cannot reset it."""

    def __init__(self, conn, settings):
        self.conn = conn
        self.settings = settings

    def _row(self, platform):
        row = self.conn.execute(
            'SELECT * FROM breakers WHERE platform = ?', (platform,)).fetchone()
        if row is None:
            self.conn.execute('INSERT OR IGNORE INTO breakers (platform) VALUES (?)',
                              (platform,))
            self.conn.commit()
            row = self.conn.execute(
                'SELECT * FROM breakers WHERE platform = ?', (platform,)).fetchone()
        return row

    def state(self, platform):
        row = self._row(platform)
        now = int(time.time())
        open_until = row['open_until'] or 0
        next_attempt = row['next_attempt_at'] or 0
        return {
            'platform': platform,
            'failures': row['failures'],
            'open': open_until > now,
            'open_until': row['open_until'],
            'next_attempt_at': row['next_attempt_at'],
            'blocked_for': max(0, max(open_until, next_attempt) - now) or None,
            'last_reason': row['last_reason'],
        }

    def allows(self, platform):
        """(allowed, reason). False while the breaker is open or backing off."""
        state = self.state(platform)
        if state['open']:
            return False, (f'circuit breaker open for another '
                           f"{state['blocked_for'] // 60} min: {state['last_reason']}")
        next_attempt = state['next_attempt_at'] or 0
        if next_attempt > int(time.time()):
            return False, (f'backing off for another '
                           f"{state['blocked_for'] // 60} min: {state['last_reason']}")
        return True, None

    def record_success(self, platform):
        self.conn.execute(
            'UPDATE breakers SET failures = 0, open_until = NULL, next_attempt_at = NULL, '
            'last_reason = NULL WHERE platform = ?', (platform,))
        self.conn.commit()

    def record_failure(self, platform, exc):
        """Count a failed run and decide whether to stop touching the platform.

        Returns the new breaker state.
        """
        now = int(time.time())
        row = self._row(platform)
        failures = (row['failures'] or 0) + 1
        reason = str(exc)[:300]
        open_until = None
        next_attempt = None

        if isinstance(exc, ChallengeRequired):
            open_until = now + self.settings.breaker_hours * 3600
            log.warning('%s: challenge detected, breaker open for %dh (no retries)',
                        platform, self.settings.breaker_hours)
        elif failures >= self.settings.breaker_failures:
            open_until = now + self.settings.breaker_hours * 3600
            log.warning('%s: %d consecutive failures, breaker open for %dh',
                        platform, failures, self.settings.breaker_hours)
        elif isinstance(exc, RateLimited):
            next_attempt = now + backoff_seconds(failures)
            log.warning('%s: rate limited, backing off %d min',
                        platform, (next_attempt - now) // 60)
        else:
            next_attempt = now + backoff_seconds(failures)

        self.conn.execute(
            'UPDATE breakers SET failures = ?, open_until = ?, next_attempt_at = ?, '
            'last_reason = ? WHERE platform = ?',
            (failures, open_until, next_attempt, reason, platform))
        self.conn.commit()
        return self.state(platform)

    def reset(self, platform):
        """Clear a breaker by hand, from Settings."""
        self.record_success(platform)
