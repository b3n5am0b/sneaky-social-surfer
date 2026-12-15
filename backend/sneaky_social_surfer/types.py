"""The generic shapes every platform normalises into.

Nothing above the adapter layer may branch on the platform name. These
dataclasses are that contract: an adapter turns one platform's payload into
``DiscoveredItem``s and reports its own health as an ``AccountStatus``, and the
pipeline, database and API deal only with those.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

ItemType = Literal['reel', 'video', 'photo', 'album', 'link', 'text']
MediaKind = Literal['video', 'photo']
AccountState = Literal['ok', 'expired', 'rate_limited', 'challenge', 'error']


@dataclass
class Actor:
    name: str
    username: str | None = None
    url: str | None = None


@dataclass
class MediaRef:
    kind: MediaKind
    # For video: the page URL to hand to yt-dlp (NOT a CDN URL). Payload CDN
    # URLs are the lower-quality progressive rendition on every platform tested.
    # For photo: the direct CDN URL.
    url: str
    position: int = 0
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    remote_id: str | None = None


@dataclass
class DiscoveredItem:
    """The generic shape every platform normalises into."""

    id: str                        # namespaced, globally unique: 'rd_abc', 'ig_XYZ'
    platform: str
    type: ItemType
    permalink: str
    actor: Actor
    created_at: int | None = None  # unix seconds
    title: str | None = None
    text: str | None = None
    media: list[MediaRef] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    sponsored: bool = False
    source_label: str = ''         # e.g. 'home', 'recommended', 'creator_grid'
    like_count: int | None = None
    comment_count: int | None = None
    raw: dict = field(default_factory=dict)
    # Media that is only fetched when someone asks for it. A deferred item is
    # visible in the feed with whatever it already has -- a thumbnail -- and
    # downloads on demand. Used for long-form video, where prefetching the
    # whole feed would fill the vault with hours nobody watches.
    deferred: bool = False


@dataclass
class DownloadedFile:
    """One file that actually landed on disk and was verified by its bytes."""

    kind: MediaKind
    path: str                      # relative to the vault root
    bytes: int
    mime: str                      # sniffed from magic bytes, never from the URL
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    position: int = 0


@dataclass
class AccountStatus:
    ok: bool
    state: AccountState
    detail: str                    # human-readable; MUST NOT contain cookie values
    username: str | None = None


@dataclass
class Source:
    """A thing to ingest from: a home feed, a creator, a subreddit, a feed."""

    id: int | None
    platform: str
    kind: str                      # home|creator|subreddit|custom_feed
    target: str | None = None      # handle / feed name; None for 'home'
    enabled: bool = True
    cursor: str | None = None

    @property
    def label(self):
        return f'{self.platform}:{self.kind}' + (f':{self.target}' if self.target else '')


class PlatformAdapter(Protocol):
    """What every platform must implement. The only platform-aware surface."""

    name: str
    supported_source_kinds: tuple[str, ...]

    def check(self) -> AccountStatus:
        """Verify the stored cookies without fetching any content."""

    def discover(self, source: Source, limit: int,
                 cursor: str | None) -> tuple[list[DiscoveredItem], str | None]:
        """Return (items, next_cursor)."""

    def download(self, item: DiscoveredItem, dest_dir: Path) -> list[DownloadedFile]:
        """Fetch every media file for one item. Must be all-or-nothing per item."""
