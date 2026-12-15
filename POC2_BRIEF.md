# Sneaky Social Surfer — Self-Hosted Social Feed POC (implementation brief)

## Goal

Build a **self-hosted, ad-free, tracking-free way to browse social media content**.
A background worker fetches content from the user's own social accounts into a
local vault; a mobile-focused PWA shows it as a single unified feed.

The user supplies their own session cookies. Nothing leaves the box. No
analytics, no ranking algorithm, no engagement signals beyond what the user
explicitly asks for (seen / liked).

**This is a POC.** Cover the basics well; do not build for scale.

## Starting point

There is a working CLI POC in `reelvault/` that already authenticates to five
platforms and downloads media. **Reuse it** — the per-platform discovery and the
normalisation of five different schemas into one item shape is the expensive
part and it already works.

Refactor it behind a clean adapter interface (below) rather than lifting it
wholesale: today every module imports `AuthError` from `reelvault/session.py`
(the Facebook module) and the entry points are CLI-shaped. Keep the discovery
and download logic; replace the plumbing.

Read `FINDINGS.md` before starting. It documents the platform internals,
the failure modes, and several traps that cost real time.

---

## 1. Scope

**Platforms in v1: Reddit, Instagram, Facebook.**

X and TikTok are **not** in v1, but the adapter interface must accommodate them
without changes — their adapters already exist in the CLI POC and should be
portable later by implementing the same interface. Specifically:

- **X** works but its timeline schema churns; it needs no new concepts.
- **TikTok** currently reads the home page's server-rendered items, **not** the
  For You feed. The real feed needs TikTok's signed request parameters
  (`X-Bogus` / `_signature`), which is unsolved. Do not promise TikTok.

### Explicitly out of scope

Comments, posting, DMs, search, notifications, multi-user accounts, native app
packaging, pushing likes back to platforms, and any content-level ad detection.
We drop items the platform itself flags as sponsored; we do not inspect content.

---

## 2. Architecture

Two services, one image, `docker compose`:

| Service | Role |
| --- | --- |
| `api` | FastAPI. Serves the REST API **and** the built PWA static files. |
| `worker` | Fetch loop. Discovers, downloads, writes to the vault + DB. |

One image because both need Python, **yt-dlp and ffmpeg**. A separate worker
because a fetch run takes minutes and must never block a request.

Shared Docker volumes:

```
/data/vault/media/<platform>/<type>/...   downloaded media
/data/vault/cookies/<platform>.txt        cookie files, mode 0600
/data/sneaky-social-surfer.db            SQLite
```

**ffmpeg is required, not optional.** Without it, video tops out at the
progressive rendition — verified across platforms. Install it in the image.

### Frontend

React + Vite + TypeScript + Tailwind, built to static files served by `api`.
Mobile-first; assume a phone viewport is the primary target. Keep the component
tree shallow and framework-agnostic enough to wrap in Capacitor later.

### Frontend auth

Single user. Optional bearer token via `AUTH_TOKEN` env; when set, all `/api/*`
routes require it. Bind to `127.0.0.1` by default in the compose file and
document that exposing it publicly means exposing the cookies.

---

## 3. The platform adapter interface

**This is the central abstraction.** Everything platform-specific lives behind
it; nothing above it may know which platform it is dealing with.

```python
@dataclass
class Actor:
    name: str                      # display name
    username: str | None
    url: str | None

@dataclass
class MediaRef:
    kind: Literal['video', 'photo']
    # For video: the page URL to hand to yt-dlp (NOT a CDN URL -- see below).
    # For photo: the direct CDN URL.
    url: str
    position: int = 0              # order within an album/carousel
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    remote_id: str | None = None

@dataclass
class DiscoveredItem:
    """The generic shape every platform normalises into."""
    id: str                        # namespaced, globally unique: "rd_abc", "ig_XYZ"
    platform: str
    type: Literal['reel', 'video', 'photo', 'album', 'link', 'text']
    permalink: str
    actor: Actor
    created_at: int | None         # unix seconds
    title: str | None
    text: str | None
    media: list[MediaRef]
    links: list[str]
    sponsored: bool
    source_label: str              # e.g. 'home', 'recommended', 'creator_grid'
    like_count: int | None
    comment_count: int | None
    raw: dict                      # original payload, for debugging

@dataclass
class AccountStatus:
    ok: bool
    state: Literal['ok', 'expired', 'rate_limited', 'challenge', 'error']
    detail: str                    # human-readable, MUST NOT contain cookie values
    username: str | None

class PlatformAdapter(Protocol):
    name: str
    supported_source_kinds: tuple[str, ...]   # e.g. ('home', 'subreddit', 'custom_feed')

    def check(self) -> AccountStatus: ...

    def discover(self, source: Source, limit: int,
                 cursor: str | None) -> tuple[list[DiscoveredItem], str | None]:
        """Return (items, next_cursor)."""

    def download(self, item: DiscoveredItem, dest_dir: Path) -> list[DownloadedFile]:
        """Fetch every media file for one item. Must be all-or-nothing per item."""
```

### Non-negotiable rules for adapters

1. **Never hardcode a persisted query id.** Facebook, Instagram and X all rotate
   them; resolve at runtime from JS bundles. See `FINDINGS.md` §2, §9, §16.
2. **Hand yt-dlp the post permalink, never a CDN URL from the payload.** Verified
   on every platform: payload URLs are the lower-quality progressive rendition,
   or video-only, or empty. (Instagram carousels: 720x960 from payload vs
   1080x1440 via yt-dlp.)
3. **Verify downloaded bytes, not exit codes.** Sniff file type from magic bytes.
   Three separate near-misses in the CLI POC: Facebook served JPEG from `.png`
   URLs, and TikTok wrote an `.mp3` after a "successful" yt-dlp run because the
   post had no video stream. A zero exit code proves nothing.
4. **Never log or return cookie values.** Replace cookie paths in subprocess logs
   with `<cookies.txt>`. Mask account ids.
5. **Never attempt to bypass CAPTCHA, MFA or a checkpoint.** Report
   `state='challenge'` and stop.

---

## 4. Data model (SQLite)

```sql
platform_accounts (
  platform        TEXT PRIMARY KEY,
  enabled         INTEGER NOT NULL DEFAULT 1,
  status          TEXT NOT NULL DEFAULT 'unknown',  -- ok|expired|rate_limited|challenge|error|unknown
  status_detail   TEXT,
  username        TEXT,
  last_checked_at INTEGER,
  last_fetch_at   INTEGER
);

sources (                              -- what to ingest from
  id         INTEGER PRIMARY KEY,
  platform   TEXT NOT NULL,
  kind       TEXT NOT NULL,            -- home|creator|subreddit|custom_feed
  target     TEXT,                     -- handle / feed name; NULL for 'home'
  enabled    INTEGER NOT NULL DEFAULT 1,
  cursor     TEXT,                     -- resume point, nullable
  created_at INTEGER NOT NULL,
  UNIQUE(platform, kind, target)
);

items (
  id            TEXT PRIMARY KEY,      -- namespaced: rd_/ig_/fb_/x_/tt_
  platform      TEXT NOT NULL,
  source_id     INTEGER REFERENCES sources(id),
  type          TEXT NOT NULL,
  permalink     TEXT NOT NULL UNIQUE,
  author_name   TEXT,
  author_handle TEXT,
  author_url    TEXT,
  title         TEXT,
  text          TEXT,
  created_at    INTEGER,
  discovered_at INTEGER NOT NULL,
  sponsored     INTEGER NOT NULL DEFAULT 0,
  source_label  TEXT,
  like_count    INTEGER,
  comment_count INTEGER,
  media_state   TEXT NOT NULL DEFAULT 'pending',  -- pending|downloading|complete|failed|skipped
  media_error   TEXT,
  raw_json      TEXT
);
CREATE INDEX idx_items_feed ON items(media_state, created_at DESC);

media_files (
  id         INTEGER PRIMARY KEY,
  item_id    TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  kind       TEXT NOT NULL,            -- video|photo
  path       TEXT NOT NULL,            -- relative to /data/vault
  bytes      INTEGER NOT NULL,
  mime       TEXT NOT NULL,            -- from magic bytes, not the URL
  width      INTEGER, height INTEGER, duration REAL,
  position   INTEGER NOT NULL DEFAULT 0
);

interactions (
  item_id   TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
  seen_at   INTEGER,
  liked_at  INTEGER,
  hidden_at INTEGER
);

fetch_runs (
  id           INTEGER PRIMARY KEY,
  platform     TEXT NOT NULL,
  source_id    INTEGER,
  started_at   INTEGER NOT NULL,
  finished_at  INTEGER,
  status       TEXT NOT NULL,          -- running|ok|partial|failed|rate_limited
  items_found  INTEGER DEFAULT 0,
  items_stored INTEGER DEFAULT 0,
  error        TEXT
);
```

**Likes are local only.** They are logged, shown in the frontend, and used to
protect items from media eviction. Nothing is ever pushed back to a platform.
A future "find similar" feature may read them; build no such feature now.

---

## 5. Fetch pipeline

Per enabled source, on an interval:

```
discover  -> upsert items (media_state='pending'), dedupe on id AND permalink
download  -> media_state='downloading' -> fetch all media for the item
             all files ok  -> 'complete'
             any file fails -> 'failed' + media_error, remove partial files
             nothing to download (link/text) -> 'skipped'
```

**An item becomes visible in the feed only when `media_state='complete'`.** The
frontend never shows a loading placeholder for media and never requests media
that is not already on disk.

### Rate limiting

Per-platform config, **start conservative and tune upward**:

| Platform | Interval | Items/run | Notes |
| --- | --- | --- | --- |
| Reddit | 30 min | 10 | Tolerant. Can be raised. |
| Instagram | 60 min | 5 | **429s easily.** Raise cautiously. |
| Facebook | 60 min | 5 | Checkpoint risk. |

All values come from env vars so they can be tuned without a rebuild. Required
behaviour: randomised jitter on the interval, exponential backoff on 429, and a
**circuit breaker** that disables a platform for `BREAKER_HOURS` after repeated
failures and surfaces that in Settings.

Also cache resolved persisted-query ids for the process lifetime. Instagram
references ~567 JS bundles and a cold resolve costs minutes.

### Retention

Keep metadata forever. Evict media **LRU above `MEDIA_CAP_GB` (default 5)**.
**Never evict liked items.** Evicting sets `media_state='skipped'` and deletes
the files; the item stays in the DB and drops out of the feed.

---

## 6. API

```
GET    /api/feed?cursor=&platform=&unseen_only=     # media_state='complete', hidden_at IS NULL,
                                                    # ORDER BY created_at DESC
GET    /api/items/{id}
POST   /api/items/{id}/seen
POST   /api/items/{id}/like
DELETE /api/items/{id}/like
POST   /api/items/{id}/hide
GET    /api/media/{media_id}                        # HTTP range requests, streamed from vault
GET    /api/liked

GET    /api/settings/platforms                      # status badges; NEVER returns cookie values
PUT    /api/settings/platforms/{p}/cookies          # write-only
POST   /api/settings/platforms/{p}/check
GET    /api/settings/sources
POST   /api/settings/sources
DELETE /api/settings/sources/{id}

POST   /api/fetch/run                               # manual refresh; returns run id
GET    /api/fetch/runs                              # recent history
GET    /api/stats                                   # counts, vault size, per-platform health
```

`GET /api/media/{id}` **must** support `Range` so video seeking works.

---

## 7. Frontend

### Feed

- **Unified, reverse-chronological. No ranking algorithm** — that is the point
  of the product.
- Every card carries a **platform badge** (name/label) identifying its source.
- Card shows: author, platform badge, timestamp, title/text, media, like button,
  link out to the original permalink.
- Infinite scroll via cursor pagination.
- Filter chips per platform; an "unseen only" toggle.
- Albums/carousels: horizontal swipe within the card.

### Video

`<video>` with `preload="metadata"`, served via range requests, **no autoplay**.
Put autoplay behind a settings flag defaulted off so it can be switched on later
without a redesign.

### Seen / liked rules

- **Video → seen when played to the end** (fire at `ended`, or >=95% of duration
  to tolerate imprecise endings).
- **Photo / album / text → seen when the card has been >=50% visible for >=1s**
  and then scrolled past. ("Entirely seen" has no meaning for a still image;
  this is the closest honest equivalent.)
- **Liked** → explicit tap only. Shown in the feed and in a Liked view.

No dwell-time, no scroll-depth, no engagement metrics. Those are the tracking
this product exists to avoid.

### Settings

- Per-platform cookie input: a textarea accepting a raw Netscape `cookies.txt`
  paste, **plus** a combined multi-file upload that splits entries by domain and
  routes them to the right platform.
- Per-platform **health badge**: OK / expired / rate-limited / challenge, with
  `last_checked_at`. **Cookie expiry is the single thing most likely to break
  this in daily use** — it must be visible here, not buried in worker logs.
- Source management: add/remove creators, subreddits, custom feeds; toggle home
  feeds.
- Vault stats and a manual "Fetch now" button.

---

## 8. Configuration (env)

```
AUTH_TOKEN=                      # optional; when set, required on all /api/*
FETCH_ENABLED=true
MEDIA_CAP_GB=5
BREAKER_HOURS=6
REDDIT_INTERVAL_MIN=30     REDDIT_ITEMS_PER_RUN=10
INSTAGRAM_INTERVAL_MIN=60  INSTAGRAM_ITEMS_PER_RUN=5
FACEBOOK_INTERVAL_MIN=60   FACEBOOK_ITEMS_PER_RUN=5
DROP_SPONSORED=true
```

---

## 9. A real risk to design around

**Feed volume.** The test accounts follow almost nothing: Instagram hit
`end_of_feed_demarcator` after 4 items, Reddit's home returned `dist: 0`
(no subscriptions), Facebook's feed contained no plain videos across 60 items.
A feed UI needs tens of items to feel like a feed.

Mitigations, in order of effectiveness:

1. **Make `sources` first-class from day one** (already in the schema).
   Creator grids, subreddits and custom feeds paginate reliably and predictably
   where personal home feeds do not. Seed a few by default.
2. Handle the empty-home case honestly: Reddit falls back to `r/popular` (what
   the site itself shows), Instagram re-queries without a cursor for fresh
   recommendations. Both are implemented in the CLI POC — keep that behaviour
   and keep logging when it triggers.
3. Expect `media_state='complete'` to lag discovery. The feed will be thin for
   the first few fetch cycles; make that legible in the UI rather than looking
   broken.

---

## 10. Acceptance criteria

1. `docker compose up` starts both services; the PWA loads on a phone viewport.
2. Pasting valid cookies for all three platforms yields three `ok` health badges.
3. Pasting an expired/garbage cookie file yields `expired` with actionable text
   and **no stack trace and no cookie value** anywhere in logs or responses.
4. The worker completes a run per platform and writes items + media to the vault.
5. The feed shows a unified reverse-chronological list, each card platform-
   badged, with **only** `media_state='complete'` items.
6. Video plays, seeks (range requests work), and marks seen at completion.
7. Liking persists, survives restart, appears in the Liked view, and protects the
   item from media eviction.
8. Sponsored items are absent by default.
9. Forcing a 429 (lower the interval) trips the circuit breaker, surfaces
   `rate_limited` in Settings, and does not retry in a tight loop.
10. Grepping the DB, logs and all API responses for every cookie value returns
    **zero matches**.

---

## 11. Deliverables

- `docker-compose.yml` + `Dockerfile` (Python + yt-dlp + ffmpeg + built PWA)
- `backend/` — FastAPI app, worker, adapters, migrations
- `frontend/` — React PWA with manifest + service worker
- `README.md` — setup, cookie export, configuration, and an honest statement of
  limitations (platform fragility, cookie expiry, what "ad-free" does and does
  not mean here)
