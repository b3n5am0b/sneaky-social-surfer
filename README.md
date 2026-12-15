# Sneaky Social Surfer — self-hosted social feed (POC2)


A background worker pulls content from **your own** Reddit, Instagram and Facebook
accounts into a local vault. A mobile-first PWA shows all of it as one
reverse-chronological feed.

No analytics. No ranking. No engagement signals beyond the two you ask for
yourself (seen, liked). Nothing leaves the box.

## **This is a 100% vibe-coded proof of concept.** trying to cover the basics properly and is not built
for scale, for multiple users, or for surviving a platform redesign unattended.

> The original CLI proof of concept — five platforms, the investigation that
> produced all of this — is still in `reelvault/`, documented by
> `README.CLI.md` and `FINDINGS.md`. **Read `FINDINGS.md` before changing any
> adapter.** It records the platform internals and several traps that cost real
> time.

---

## Quick start

```bash
cp .env.example .env        # optional; every value has a default
docker compose up --build
```

Then open <http://127.0.0.1:8000> — on a phone on the same network, point a
reverse proxy at it rather than changing the published port (see
[Exposing it](#exposing-it)).

First run does nothing visible: there are no cookies yet.

1. Open **Settings**.
2. Paste a `cookies.txt` export per platform, or drop several files into
   **Combined upload** and let them be split by domain. easiest way is to open
   a fresh web browser windows and log to you desired social accounts, then export
   the cookies using the extension **Cookies.txt". You can then import your cookies to the App
4. Each platform should show a green **OK** badge with the account name.
5. Add a few **Sources** — a subreddit, a creator — then press **Fetch now**.
6. Items appear in the feed as their media finishes downloading. The first few
   cycles are thin; that is the download lagging discovery, not a fault.

### Running it without Docker

```bash
nix-shell                                   # provides python, node, yt-dlp, ffmpeg, sqlite
(cd frontend && npm install && npm run build)
(cd backend && uvicorn sneaky_social_surfer.api:app --port 8000)
(cd backend && python -m sneaky_social_surfer.worker)   # in a second shell
```

`shell.nix` exports `DB_PATH`, `VAULT_DIR` and `STATIC_DIR` pointing into
`./data` and `./frontend/dist`, so both commands work with no further setup.
Run them from `backend/`. The repository root also contains the POC1 package
directory `reelvault/`; since the rename it no longer shadows anything, but the
settings still resolve relative to `backend/`.

---

## Exporting cookies

Use a "Get cookies.txt" style browser extension (the Netscape format, the same
one `yt-dlp` and `curl` accept), while logged in to the site in question.

| Platform | Needs | Export from |
| --- | --- | --- |
| Reddit | `reddit_session` **or** `token_v2` | reddit.com |
| Instagram | `sessionid` **and** `ds_user_id` | instagram.com |
| Facebook | `c_user` **and** `xs` | facebook.com |

Three things worth knowing:

- **`sessionid` is HttpOnly.** Many extensions prefix those lines with
  `#HttpOnly_`, and Python's cookie parser treats any `#` line as a comment —
  so an unmodified export silently loses the one cookie that matters, and the
  session just looks logged out. Sneaky Social Surfer strips that prefix on the way in.
- A combined export containing several sites is fine. Entries are split by
  domain and routed to the right platform; cookies for anything Sneaky Social Surfer does
  not have an adapter for are discarded, not stored.
- **These cookies are the account.** An Instagram `sessionid` grants full
  access to the account with no MFA prompt. Treat the vault like a password
  store.

### What the cookies can and cannot do here

Sneaky Social Surfer reads your feeds. It does not post, comment, message, like upstream,
follow, or change any account setting — there is no code to do any of those.

It will not attempt to get past a CAPTCHA, an MFA prompt or a security
checkpoint. If a platform shows one, the health badge says **Checkpoint**, the
circuit breaker opens, and nothing is retried. Resolve it in a real browser and
export fresh cookies.

---

## Configuration

Everything is an environment variable, so rate limits can be tuned without a
rebuild. See `.env.example`.

| Variable | Default | Notes |
| --- | --- | --- |
| `AUTH_TOKEN` | *(empty)* | When set, every `/api/*` route requires it. |
| `FETCH_ENABLED` | `true` | `false` stops scheduled runs; **Fetch now** still works. |
| `MEDIA_CAP_GB` | `5` | Media is evicted LRU above this. Liked items are never evicted. |
| `BREAKER_HOURS` | `6` | How long a tripped breaker keeps a platform disabled. |
| `BREAKER_FAILURES` | `3` | Consecutive failed runs before the breaker opens. |
| `DROP_SPONSORED` | `true` | Items the platform itself flags as sponsored are never stored. |
| `REDDIT_INTERVAL_MIN` | `30` | Reddit is tolerant; this can be raised. |
| `REDDIT_ITEMS_PER_RUN` | `10` | |
| `INSTAGRAM_INTERVAL_MIN` | `60` | Instagram answers **429 easily**. Raise cautiously. |
| `INSTAGRAM_ITEMS_PER_RUN` | `5` | |
| `FACEBOOK_INTERVAL_MIN` | `60` | Checkpoint risk. |
| `FACEBOOK_ITEMS_PER_RUN` | `5` | |
| `MAX_VIDEO_MB` | `300` | Per-file cap. See [the linked-video trap](#the-linked-video-trap). |
| `MAX_VIDEO_SECONDS` | `1200` | Per-video duration cap. |
| `RUN_BUDGET_SEC` | `900` | Wall-clock budget for one run's download phase. |
| `JITTER_FRAC` | `0.2` | Randomised jitter on each interval. |
| `LOG_LEVEL` | `INFO` | |

Paths (`DB_PATH`, `VAULT_DIR`, `STATIC_DIR`) default to the container layout
and rarely need changing.

### Exposing it

The compose file publishes the API on `127.0.0.1:8000` **deliberately**.

Putting this on a public interface publishes your session cookies' effects to
whoever finds it: the feed, the vault and the Settings screen are all behind
one optional token. If you want it on your phone, set `AUTH_TOKEN`, terminate
TLS in front of it, and keep the port private. The cookie *values* are never
served by any endpoint — but every endpoint acts with their authority.

---

## How it works

Two services, one image — both need Python, yt-dlp and ffmpeg.

| Service | Role |
| --- | --- |
| `api` | FastAPI. Serves the REST API and the built PWA. |
| `worker` | The fetch loop. Discovers, downloads, writes the vault and the DB. |

```
/data/vault/media/<platform>/<type>/<item>/   downloaded media
/data/vault/cookies/<platform>.txt            cookie files, mode 0600
/data/sneaky-social-surfer.db                 SQLite
```

The worker is separate because a run takes minutes and must never sit in front
of a request. "Fetch now" crosses the process boundary as a queued row in
`fetch_runs`, which the worker claims within 15 seconds.

### The pipeline

```
discover -> upsert items (media_state='pending'), dedupe on id AND permalink
download -> media_state='downloading' -> fetch all media for the item
            all files ok   -> 'complete'
            any file fails -> 'failed' + media_error, partial files removed
            nothing to fetch (link/text) -> 'skipped'
```

**An item reaches the feed only at `complete`.** The frontend never shows a
placeholder for media and never requests a file that is not already on disk.
Each item owns a directory, so cleaning up a partial download is one `rmtree`
and a carousel is never half-present.

### Adapters

`backend/sneaky_social_surfer/adapters/` is the only platform-aware code. Everything above
it deals in `DiscoveredItem`, `AccountStatus` and `DownloadedFile`
(`backend/sneaky_social_surfer/types.py`) and cannot tell which platform it is looking at.

Five rules the adapters follow, each of which cost time to learn:

1. **Never hardcode a persisted query id.** Facebook, Instagram and X all
   rotate them; they are resolved at runtime from the JS bundles and cached for
   the process lifetime (a cold Instagram resolve scans hundreds of bundles).
2. **Hand yt-dlp the post permalink, never a CDN URL from the payload.** Those
   URLs are the lower-quality progressive rendition, or video-only, or empty.
   Instagram carousels: 720×960 from the payload against 1080×1440 via yt-dlp.
3. **Verify downloaded bytes, not exit codes.** Every file is identified by its
   magic bytes and deleted if it is not the kind that was asked for. Facebook
   serves JPEG from `.png` URLs; TikTok once wrote an `.mp3` after a
   "successful" yt-dlp run because the post had no video stream.
4. **Never log or return cookie values.** Cookie paths in subprocess logs
   become `<cookies.txt>`; account ids are masked.
5. **Never attempt to bypass a CAPTCHA, MFA or a checkpoint.** Report
   `challenge` and stop.

`X` and `TikTok` are not in this version. Both have working discovery in the
CLI POC and neither needs a new concept to fit the interface — but X's timeline
schema churns, and TikTok cannot reach the real For You feed without signed
request parameters it does not generate. Do not promise TikTok.

### Rate limiting

Randomised jitter on every interval, exponential backoff after a 429 (15
minutes, doubling, capped at 6 hours), and a circuit breaker that disables a
platform for `BREAKER_HOURS` after `BREAKER_FAILURES` consecutive failures. A
challenge opens the breaker immediately — a checkpoint will not clear itself,
and retrying it looks exactly like an attack. Breaker state is in Settings,
with a manual **clear**.

### Likes and seen

- **Video → seen when played to the end** (at `ended`, or 95% of duration, so
  an imprecise ending still counts).
- **Photo, album, text → seen** when the card has been at least half visible
  for at least a second and is then scrolled past. A still image has no
  equivalent of "played to the end"; this is the closest honest substitute.
- **Liked → an explicit tap, only.**

No dwell time, no scroll depth, no engagement metrics. Likes are **local
only**: they are shown in the feed and the Liked view, and they protect an
item's media from eviction. Nothing is ever sent back to a platform.

---

## API

```
GET    /api/feed?cursor=&platform=&unseen_only=&limit=
GET    /api/items/{id}
POST   /api/items/{id}/seen
POST   /api/items/{id}/like
DELETE /api/items/{id}/like
POST   /api/items/{id}/hide
GET    /api/media/{media_id}                    # Range requests, streamed from the vault
GET    /api/liked

GET    /api/settings/platforms                  # status badges; never returns cookie values
PUT    /api/settings/platforms/{p}/cookies      # write-only
POST   /api/settings/cookies/upload             # combined multi-file upload
POST   /api/settings/platforms/{p}/check
PATCH  /api/settings/platforms/{p}              # enable / disable
POST   /api/settings/platforms/{p}/breaker/reset
GET    /api/settings/sources
POST   /api/settings/sources
PATCH  /api/settings/sources/{id}               # enable / disable
DELETE /api/settings/sources/{id}

POST   /api/fetch/run                           # queue a run; returns run ids
GET    /api/fetch/runs
GET    /api/stats
GET    /api/health                              # the only unauthenticated route
```

Interactive docs at `/api/docs`.

`GET /api/media/{id}` honours `Range`, which is what makes video seeking work.
It is also the one route that accepts the token as a `?token=` query parameter,
because a `<video src>` cannot send an `Authorization` header.

---

## Honest limitations

### This will break, and it will be the platform that broke it

Reddit is stable: appending `.json` to a listing URL is effectively an API.

Instagram and Facebook are not. They are Relay applications whose persisted
query ids rotate, whose payload shapes change without notice, and whose
responses are reverse-engineered rather than documented. The failure mode is
usually *quiet*: a changed variable name produces an empty result, not an
error. When Instagram or Facebook discovery silently returns nothing, assume
the query shape moved and read `FINDINGS.md` before assuming a bug here.

### Cookie expiry is the thing that will actually bother you

It is the single most likely daily-use failure, which is why the health badge
and `last_checked_at` are on the Settings screen rather than in a worker log.
Sessions last weeks, not months. A re-export is the fix; there is no way to
refresh them from here.

### What "ad-free" does and does not mean

**Does:** no advertising is served *by this application*; there is no
telemetry, no third-party script, no CDN call, and no network request to
anything except the platforms themselves. Media is served from your disk by
your own API. Items the platform itself flags as sponsored are dropped before
they are ever stored (`DROP_SPONSORED=true`).

**Does not:** there is no content-level ad detection, and there will not be. A
sponsored post that is not flagged as sponsored — an influencer's undisclosed
plug, a brand account you follow, a product placement inside a video — arrives
like any other post. Nothing here inspects content to judge whether it is an
advertisement. Removing the *ranking* and the *tracking* is the claim; removing
*marketing* is not.

### Feeds can be very thin

The accounts this was built against followed almost nothing: Instagram hit
`end_of_feed_demarcator` after four items, Reddit's home returned `dist: 0`,
Facebook's feed contained no plain videos across sixty items.

Mitigations, in the order they actually help:

1. **Add sources.** Creator grids, subreddits and custom feeds paginate
   reliably and predictably where a personal home feed does not. A few are
   seeded by default.
2. The empty-home case is handled honestly, and logged when it triggers: Reddit
   falls back to `r/popular` (what the site itself shows there) and Instagram
   re-queries without a cursor for fresh recommendations.
3. Expect `complete` to lag discovery for the first few cycles. The feed says
   so rather than looking broken.

### The linked-video trap

A post that merely *links* to a video elsewhere — most of `r/videos` — makes
yt-dlp follow the link and download the target. One such item pulled **1.6 GB**
during testing: an hour-long YouTube upload, from a single Reddit post, against
a 5 GB vault cap. `MAX_VIDEO_MB` and `MAX_VIDEO_SECONDS` exist because of that
run. Items that exceed them are marked `failed` with a message saying so.

### yt-dlp and Reddit from inside Docker

On the test machine, `yt-dlp` resolved Reddit video fine on the host but got
`Your IP address is unable to access the Reddit API` from inside the container —
with the same egress IP, the same cookies and the same yt-dlp version.
Reddit's own JSON API (which Sneaky Social Surfer's *discovery* uses) worked from the
container throughout; only yt-dlp's extractor was refused.

It was not reproducible away from that one environment and the cause was not
identified. Reddit **photos** and **albums** download correctly in the container;
Reddit **video** may not. The pipeline treats it as what it is — the items are
marked `failed` with Reddit's own message, nothing is retried in a tight loop,
and nothing crashes. If you hit it, `docker compose exec` and run yt-dlp by hand
to confirm before looking for a bug here.

### Smaller things

- **The database is SQLite with one writer.** Two workers would corrupt the
  cursor bookkeeping. Do not scale the `worker` service past one replica.
- **Downloads are serial.** A run with several large videos can approach its
  own interval; `RUN_BUDGET_SEC` stops it overrunning, and the rest stay
  pending for the next run.
- **Evicted media is not re-downloaded.** The item keeps its row, becomes
  `skipped`, and drops out of the feed. Re-fetching something already scrolled
  past would defeat the cap.
- **No tests.** Deliberate, per the scope of this POC. `test_parsing.py` in the
  repository root belongs to the CLI POC and still passes against it.
- **`backend/sneaky_social_surfer/platforms/` is a copy** of the CLI POC's platform
  modules with the error plumbing replaced. The duplication is deliberate: POC1
  is a finished, documented artefact and breaking it to build POC2 would have
  been worse. If both survive, merge them.

---

## Layout

```
backend/sneaky_social_surfer/
  adapters/        the platform adapter interface and the three implementations
  platforms/       low-level platform clients, ported from the CLI POC
  api.py           FastAPI app, also serves the PWA
  worker.py        APScheduler fetch loop
  pipeline.py      discover -> upsert -> download
  breaker.py       jitter, backoff, circuit breaker
  retention.py     LRU media eviction
  repo.py          every SQL statement
  db.py            schema and migrations
  cookies.py       cookie storage, domain routing, redaction
  media.py         yt-dlp / direct fetch, magic-byte verification
  sniff.py         file-type detection from magic bytes
  types.py         the generic item shapes -- the contract
  config.py        environment configuration
  errors.py        the error taxonomy the breaker keys on

frontend/src/
  screens/         Feed, Liked, Settings
  components/      FeedCard, Carousel, VideoPlayer, PlatformBadge
  hooks/useSeen.ts the scroll-past "seen" rule
  api.ts           the typed client
```
