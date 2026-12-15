"""Runtime configuration, all from the environment.

Every rate-limit knob is an env var so a platform can be tuned without
rebuilding the image -- the intervals below start conservative on purpose and
are expected to be raised once a deployment knows what it can get away with.
"""

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PLATFORMS = ('reddit', 'instagram', 'facebook', 'youtube')

# Video quality offered in Settings, as a height cap in pixels. The cap is a
# ceiling, not a demand: yt-dlp is asked for the best rendition at or below it,
# so a tier nobody published simply resolves to the next one down. Ordered
# because the UI renders them in this order.
QUALITY_TIERS = (
    ('lowest', 240),
    ('low', 360),
    ('medium', 480),
    ('high', 720),
    ('highest', 1080),
)
QUALITY_HEIGHTS = dict(QUALITY_TIERS)
DEFAULT_QUALITY = 'high'


def quality_height(name: str | None) -> int:
    """Height cap for a tier name, falling back to the default tier.

    Never raises: the name arrives from a database row that an older build may
    have written, and a stale value should degrade to the default rather than
    break every download.
    """
    return QUALITY_HEIGHTS.get(name or '', QUALITY_HEIGHTS[DEFAULT_QUALITY])


@dataclass(frozen=True)
class PlatformLimits:
    """Per-platform pacing. See POC2_BRIEF.md section 5."""

    interval_min: int
    items_per_run: int


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', extra='ignore')

    # Optional single-user bearer token. When set, every /api/* route needs it.
    auth_token: str = ''

    # Paths. The defaults match the container layout in docker-compose.yml.
    db_path: Path = Path('/data/sneaky-social-surfer.db')
    vault_dir: Path = Path('/data/vault')
    static_dir: Path = Path('/app/static')

    fetch_enabled: bool = True
    media_cap_gb: float = 10.0
    breaker_hours: int = 6

    # Consecutive failed runs before a platform's breaker opens.
    breaker_failures: int = 3

    # Fraction of the interval used as randomised jitter, so a restart does not
    # line every platform up on the same minute.
    jitter_frac: float = 0.2

    reddit_interval_min: int = 30
    reddit_items_per_run: int = 10
    instagram_interval_min: int = 60
    instagram_items_per_run: int = 5
    facebook_interval_min: int = 60
    # Facebook's hourly ceiling. A reel runs about 1.5 minutes and roughly 40
    # an hour is where this account starts drawing a 429, so the budget is set
    # below that and spent across every enabled Facebook source. Raising it is
    # the fastest way to get the breaker to open.
    facebook_items_per_run: int = 35
    youtube_interval_min: int = 60
    youtube_items_per_run: int = 10

    drop_sponsored: bool = True

    # Seconds allowed per external downloader invocation.
    download_timeout: int = 300

    # Hard caps on a single video. A subreddit like r/videos is full of posts
    # that link out to hour-long YouTube uploads; without these one item can
    # eat the entire vault cap and most of a fetch window.
    max_video_mb: int = 300
    max_video_seconds: int = 1200

    # Wall-clock budget for the download phase of one run, so a few slow
    # videos cannot stretch a run past its own interval.
    run_budget_sec: int = 900

    # On-demand downloads are different: somebody is waiting for this exact
    # video, so the duration cap does not apply and the size cap is generous.
    # The height cap that keeps a two-hour 4K upload from being a surprise is
    # the video_quality preference below, shared with prefetched downloads.
    ondemand_max_mb: int = 2000
    ondemand_timeout: int = 1800

    # Starting tier only. Settings writes the live value to the database,
    # because the worker is a different process and cannot see this object.
    video_quality: str = DEFAULT_QUALITY

    # Pause held between consecutive source checks on the same platform. A
    # check is a real page fetch, so a batch of them is a scrape unless paced.
    source_check_delay_sec: float = 1.5

    log_level: str = 'INFO'

    @property
    def media_dir(self) -> Path:
        return self.vault_dir / 'media'

    @property
    def cookie_dir(self) -> Path:
        return self.vault_dir / 'cookies'

    @property
    def media_cap_bytes(self) -> int:
        return int(self.media_cap_gb * 1024 ** 3)

    def limits(self, platform: str) -> PlatformLimits:
        return PlatformLimits(
            interval_min=int(getattr(self, f'{platform}_interval_min')),
            items_per_run=int(getattr(self, f'{platform}_items_per_run')),
        )

    def ensure_dirs(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.cookie_dir.mkdir(parents=True, exist_ok=True)
        # Cookie files are session credentials; keep the directory private even
        # if the volume was created with a permissive umask.
        os.chmod(self.cookie_dir, 0o700)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
