# ReelVault — Social Platform Discovery & Retrieval POC

A proof of concept that authenticates to **Facebook, Instagram, Reddit, X and
TikTok** with browser-exported `cookies.txt` files, **discovers content in your
personal feed**, and downloads the media it finds into a local directory.

| Platform | Commands | Cookie file |
| --- | --- | --- |
| Facebook | `check` `discover` `fetch` `creator` | `cookies.txt` |
| Instagram | `ig-check` `ig-discover` `ig-fetch` `ig-creator` | `cookies_instagram.txt` |
| Reddit | `reddit` | `cookies_reddit.txt` |
| X | `x` | `cookies_x.txt` |
| TikTok | `tiktok` | `cookies_tiktok.txt` |

All five write into the same vault; ids are namespaced (`ig_`, `rd_`, `x_`,
`tt_`) so they cannot collide.

Facebook and Instagram were built out in depth. **Reddit, X and TikTok are
download-feasibility spikes** — they prove the fetch path works and nothing
more.

This is deliberately scoped to discovery + retrieval only. It is not the
ReelVault application.

> **Investigation write-up:** see [`FINDINGS.md`](FINDINGS.md) for what we learned
> about each platform's internals, the tooling verdict, and the reliability
> assessment. Part I covers Facebook, Part II Instagram, Part III the pattern
> shared by both.

## Does feed discovery actually work? Yes.

This was the main open question, so it is worth stating the result up front.

Downloading a Facebook URL you already have is easy (`yt-dlp` does it). The hard
part — enumerating your *own feed* — turned out to be achievable:

1. The logged-in homepage embeds a Relay payload containing the first ~9 stories,
   the `news_feed` connection cursor, and the Relay provider variables.
2. The persisted-query id for `CometNewsFeedPaginationQuery` is scraped at
   runtime from Facebook's JS bundles (Facebook rotates these ids, so they are
   **never hardcoded**).
3. That query is replayed with the cursor to walk the feed page by page.

Verified on a live account: 60 unique feed items discovered across several
pagination pages, and 15 media files (49.7 MiB) downloaded and validated.

> **`mbasic.facebook.com` is dead.** The old plain-HTML scraping trick that most
> blog posts and older projects rely on now 302-redirects to `www`. Any guide
> telling you to use `mbasic` is out of date. The GraphQL route above is what
> works.

**Instagram works the same way, and is simpler.** The homepage embeds the first
timeline page, `PolarisFeedTimelineRootV2Query` is scraped from the JS bundles
at runtime, and the response is a single JSON document — no chunk stitching.
Creator content is easier still: `PolarisProfilePostsQuery` takes a plain
`username`, so no numeric-id lookup is needed.

Verified live: 5 feed items (2 photos, 2 albums, 1 reel) → 18 files, 14.9 MiB;
and 2 `@mercedesamg` reels at 1080x1920 VP9 + AAC.

> **Instagram's `/api/v1/` REST endpoints are closed to web sessions.** Most
> guides still recommend `POST /api/v1/feed/timeline/` with an `X-IG-App-ID`
> header. It returns **HTTP 200 with the SPA HTML shell**, and
> `/api/v1/users/web_profile_info/` returns **429**. The GraphQL route is what
> works — this is Instagram's version of the `mbasic` trap.

## What can be discovered vs. downloaded

### Facebook

| Content type | Discovered | Downloaded | How | Verified live |
|---|---|---|---|---|
| **Reels** | yes | **yes** | `yt-dlp` via reel permalink | yes — 7 reels, valid MP4 (1080x1920) |
| **Photos** | yes | **yes** | direct CDN URL from the feed payload | yes — valid JPEG/PNG |
| **Albums / multi-photo posts** | yes | **yes** | each photo direct, or `gallery-dl` for the full set | yes |
| **Videos** (non-reel) | yes | **expected yes** | same `yt-dlp` path as reels | **not seen in this feed** |
| **Link / article posts** | yes | metadata only | URL + title recorded; article not fetched | **not seen in this feed** |
| **Text-only posts** | yes | n/a | metadata only, nothing to download | yes |
| Sponsored / ads | yes | skipped by default | `--include-sponsored` to keep | yes |
| Stories (24h) | no | no | different surface, not implemented | — |
| **Reels by creator** | yes | **yes** | `/<handle>/reels/` tab + `yt-dlp` | yes — 2 KodeKloud reels, 1080x1920 |

### Instagram (`ig-*` commands)

| Content type | Discovered | Downloaded | How | Verified live |
|---|---|---|---|---|
| **Reels (feed)** | yes | **yes** | `yt-dlp` via `/reel/<code>/` | yes — 720x1280 VP9 + AAC |
| **Reels by creator** | yes | **yes** | `PolarisProfilePostsQuery` + `yt-dlp` | yes — 2 `@mercedesamg` reels, 1080x1920 |
| **Photos** | yes | **yes** | best `image_versions2` candidate, direct CDN | yes — up to 3072x4096 JPEG |
| **Carousels / albums** | yes | **yes** | photos direct; videos in one `yt-dlp` pass | yes — 15 files across 2 albums |
| **Videos** (standalone, non-reel) | yes | **expected yes** | same `yt-dlp` path as reels | **not seen in this feed** |
| Sponsored / ads | yes | skipped by default | `--include-sponsored` to keep | yes |
| Stories / highlights | no | no | different surface, not implemented | — |

**Honest caveats for Instagram:** standalone non-reel videos never appeared in
the sampled feed (same gap as Facebook, same shared `yt-dlp` path); carousel
*video children* did exercise video handling. `ig-fetch --gallery-dl` is wired
through but every live photo run used the direct-CDN path. Private accounts were
not tested.

Two Instagram specifics worth knowing:

- **Reels are identified by `product_type == 'clips'`**, not by `media_type`
  (ordinary videos are also `media_type: 2`).
- **Carousel videos are fetched via `yt-dlp`, not the embedded CDN URL.** The
  URL in the payload is the progressive rendition (observed 720x960) while
  `yt-dlp` sees the DASH renditions (observed **1080x1440**).

**Honest caveat on the two unverified rows:** during testing this account's feed
contained only reels, photos, albums and text posts — no plain videos and no
external-article shares appeared in ~60 sampled items. Those code paths are
implemented and covered by offline tests (`test_parsing.py`), but they have not
been exercised against live feed data. Plain videos use the identical `yt-dlp`
path that reels use successfully, so they are low-risk; link posts are
metadata-only by design.

### Photo resolution matters — on Facebook

Two photo paths, and on Facebook they are not equivalent:

- **default (direct CDN)** — fast, uses the URL already in the feed payload, but
  these are *feed preview* images (observed ~520x700).
- **`--gallery-dl`** — slower (one extra request per post), but returns
  **full resolution** (observed 1536x2048) and finds photos the feed preview
  omitted.

Use `--gallery-dl` if you care about image quality.

**This does not apply to Instagram.** There, `image_versions2` ships 13–14
candidates and the discoverer picks the largest, which was a genuine 3072x4096
original — so no `gallery-dl` round trip is needed for photo quality.

## Install

Python 3.9+ and two external tools:

```bash
pip install yt-dlp gallery-dl
# or: nix-shell -p yt-dlp gallery-dl ffmpeg
```

The package itself uses only the Python standard library.

**ffmpeg is optional but strongly recommended for video.** Both platforms serve
reels as a progressive stream (~720p, audio included) *plus* higher-resolution
DASH streams that are video-only. Merging DASH video with its audio track needs
ffmpeg:

| ffmpeg | Format used | Result |
|---|---|---|
| present | `bestvideo[ext=mp4]+bestaudio` | **1080x1920 VP9 + AAC** (verified) |
| absent | `best[ext=mp4]` | ~720p progressive, still has audio |

The downloader detects ffmpeg at import time and picks the selector
automatically — no flag needed. Verified with ffmpeg present: Facebook
KodeKloudHQ reels and Instagram `@mercedesamg` reels both at 1080x1920 VP9 +
AAC, and Instagram carousel videos at 1080x1440 VP9.

## Get your cookies

1. Log in to the platform in a normal browser.
2. Export cookies with a "Get cookies.txt LOCALLY" style extension
   (Netscape format).
3. Save next to this README:
   * **Facebook** → `cookies.txt`
   * **Instagram** → `cookies_instagram.txt`

| Platform | Required cookies | Default path | Override |
|---|---|---|---|
| Facebook | `c_user`, `xs` | `cookies.txt` | `--cookies PATH` |
| Instagram | `sessionid`, `ds_user_id` | `cookies_instagram.txt` | `--ig-cookies PATH` |

The tool refuses to start if the required cookies are absent, and tells you
which ones are missing.

## Usage

### Facebook

```bash
# 1. verify the cookies authenticate and the tools are present
python3 -m reelvault check

# 2. discover feed content, metadata only, nothing downloaded
python3 -m reelvault discover -n 40

# 3. discover AND download
python3 -m reelvault fetch -n 20

# only reels, full-resolution photos, skip what you already have
python3 -m reelvault fetch -n 50 --types reel
python3 -m reelvault fetch -n 50 --types photo,album --gallery-dl
python3 -m reelvault fetch -n 50 --skip-existing

# 4. reels from one specific creator (profile or Page)
python3 -m reelvault creator KodeKloudHQ -n 2
python3 -m reelvault creator https://www.facebook.com/KodeKloudHQ/reels/ -n 5
python3 -m reelvault creator KodeKloudHQ -n 10 --no-download   # metadata only

# 5. see what is in the vault
python3 -m reelvault list
```

### Instagram

```bash
# 1. verify the Instagram cookies authenticate
python3 -m reelvault ig-check

# 2. discover feed content, metadata only
python3 -m reelvault ig-discover -n 5

# 3. discover AND download
python3 -m reelvault ig-fetch -n 5

# only reels; skip what you already have
python3 -m reelvault ig-fetch -n 20 --types reel
python3 -m reelvault ig-fetch -n 20 --skip-existing

# 4. content from one specific creator
python3 -m reelvault ig-creator mercedesamg -n 2 --reels-only
python3 -m reelvault ig-creator https://www.instagram.com/mercedesamg/ -n 5
python3 -m reelvault ig-creator mercedesamg -n 10 --no-download  # metadata only

# 5. the vault is shared with Facebook
python3 -m reelvault list
```

`ig-creator` accepts a bare handle, `@handle`, a profile URL or a `/reels/` URL.
Without `--reels-only` it returns the creator's whole grid (reels, photos and
carousels); with it, only reels.

**Reels are filtered client-side.** Instagram exposes no reels-only connection a
web session can reach without the numeric user id, so `--reels-only` walks the
grid (up to `max_pages`) and keeps the `clips` posts. Asking for N reels from an
account that posts mostly photos costs several requests.

### Reddit, X, TikTok

```bash
# Reddit — home feed, a named custom feed, and feed self-discovery
python3 -m reelvault reddit -n 3
python3 -m reelvault reddit --feed testfeed -n 3
python3 -m reelvault reddit --list-feeds

# X — videos from the home timeline
python3 -m reelvault x -n 2

# TikTok — videos from the home page
python3 -m reelvault tiktok -n 2
```

Each accepts `-n/--limit`, `--no-download` and `--timeout`.

Three caveats worth knowing before you read the output:

- **Reddit:** if the account subscribes to nothing, `/best.json` is legitimately
  empty and the tool falls back to `r/popular` (what the site shows there). It
  logs when this happens.
- **X:** the timeline is non-deterministic — one page may hold zero videos and
  the next eight. An empty run is not necessarily a broken one.
- **TikTok:** this reads the home page's server-rendered items
  (`source: home_embedded`), **not** the For You feed. The real feed needs
  TikTok's signed request parameters, which this POC does not generate.

### Global options

These go **before** the subcommand:
`--cookies PATH` (Facebook), `--ig-cookies PATH` (Instagram),
`--reddit-cookies PATH`, `--x-cookies PATH`, `--tiktok-cookies PATH`,
`--out DIR` (default `vault`), `-v`.

> **Pace Instagram requests.** Rate limiting (HTTP 429) is the most likely way
> to lose access — considerably more likely than on Facebook, and we tripped one
> during investigation. Keep `-n` modest and avoid back-to-back runs. The tool
> reports a 429 and stops rather than retrying, because retrying is what turns a
> soft limit into a hard one.

### Storage layout

```
vault/
  metadata/
    index.json            aggregated index + per-type counts
    items/<post_id>.json  full metadata per item
  media/
    reels/   <post_id>_<video_id>.mp4
    videos/
    photos/  <post_id>_<n>_<photo_id>.jpg
    albums/  <post_id>_<n>_<photo_id>.jpg, <post_id>_c<index>.mp4
```

Both platforms share this layout. Instagram items carry
`post_id = ig_<shortcode>` and `platform: "instagram"`, so the two cannot
collide and either can be filtered out of the index.

Metadata captured per item: post id, type, permalink, creation time, author
name/id/url, post text, photo URLs with dimensions, video URLs with duration,
external links, attachment styles, sponsored flag, and per-file download
results. Instagram items additionally record `source`
(`following` / `recommended` / `ad` / `creator_grid`), `like_count` and
`comment_count`.

## Testing

```bash
python3 test_parsing.py     # 24 offline tests, no network or cookies needed
```

These cover classification, `l.php` link unwrapping, Facebook-internal URL
rejection, largest-image selection, streamed-chunk merging, and reels-tray
expansion — including the link/video paths the live feed did not exercise.

**The Instagram parsing helpers have no offline tests yet** (`classify`,
`best_image`, `permalink_for`, `extract_media`, `normalise_handle`). They were
verified against live data only; `normalise_handle` was additionally checked by
hand across handle, `@handle`, profile-URL and `/reels/`-URL inputs.

To verify end to end against a live account, run `check` / `ig-check`, then
`fetch -n 5` / `ig-fetch -n 5`, then confirm the files:

```bash
find vault/media -type f -exec file --brief {} \;   # expect valid MP4/JPEG
find vault -type f -size 0                          # expect no output
```

## Error handling

Cookie problems are reported clearly and exit with code `2`:

| Situation | Behaviour |
|---|---|
| File missing | `Cookie file not found: ...` |
| Not Netscape format | explains how to re-export |
| Required cookies absent | names them (`c_user`/`xs`, or `sessionid`/`ds_user_id`) |
| Expired / logged out | `cookies are expired or invalid; export a fresh cookies.txt` |
| Security checkpoint / challenge | tells you to resolve it in a real browser; **does not attempt to bypass it** |

All four cookie failure modes were tested on both platforms and exit with
code `2` and actionable text.

Instagram adds three named failures that are easy to misdiagnose otherwise:

| Situation | Behaviour |
|---|---|
| **HTTP 429** | `Instagram is rate-limiting this session` + wait advice; **no retry** |
| **HTML instead of JSON** | reports a logged-out session or retired query, rather than failing on `json.loads` |
| **Persisted query id not found** | names the query and says the tool needs updating |

A per-item download failure never aborts the run — the error is recorded in that
item's metadata and the run continues.

## Privacy

- Cookie **values are never logged or written to the vault.** Verified by
  scanning every vault file against every cookie value, on both platforms: no
  matches (Facebook 30 files / 7 values, Instagram 25 files / 8 values).
- Subprocess command logging replaces the cookie path with `<cookies.txt>`.
- The account's numeric id is masked in output (`1000...61`, `1228...93`). The
  Instagram username is shown, since it is already public.
- `cookies.txt` and `cookies_instagram.txt` grant **full access** to the
  respective account with no MFA prompt — treat them as passwords and keep them
  out of version control. Both are gitignored, as is `vault/`.
- No CAPTCHA, MFA or checkpoint handling on either platform, by design.

## Limitations and reliability

**This will break.** It depends on undocumented internals that Facebook and
Instagram change without notice. Realistically:

- **Persisted query ids rotate.** Mitigated by scraping them at runtime, but if
  `CometNewsFeedPaginationQuery` or `PolarisFeedTimelineRootV2Query` is renamed
  or restructured, pagination stops (you get a clear error, and the inline
  homepage stories still work).
- **Response shape changes.** Parsing walks the JSON tree looking for known
  `__typename` values rather than following fixed paths, which survives moderate
  nesting changes — but not field renames.
- **The feed is personalised and non-deterministic.** Two runs return different
  stories. There is no "fetch everything" — you page through what Facebook
  decides to serve.
- **Rate limiting.** The POC makes no attempt at aggressive pacing. Hammering
  pagination risks temporary blocks or a checkpoint on your account. Keep `-n`
  modest. **On Instagram this is the single biggest risk** — a 429 arrives much
  sooner than any Facebook checkpoint.
- **Media URLs are short-lived.** CDN URLs in metadata are signed and expire
  within hours; re-discover rather than reusing stored URLs.
- **Reels trays** bundle several reels in one feed unit; these are expanded into
  individual items and deduplicated by post id and permalink.
- **No Stories, no Marketplace, no Groups enumeration**, no comment threads.
- Not resilient to MFA challenges or checkpoints — by design, those are left to
  a real browser.

Instagram-specific:

- **A low-follow account exhausts its timeline almost immediately.** Instagram
  returns an `end_of_feed_demarcator` and stops paginating — on the test account
  after 4 items. The discoverer then re-queries without a cursor to pull fresh
  recommendations (bounded by `max_refreshes`, default 2), which is what the web
  app itself does. Expect `source: recommended` to dominate on such accounts.
- **The first Instagram command of a run is slow.** Resolving a persisted query
  id means fetching JS bundles; Instagram references ~567 of them. The scan
  stops as soon as the needed query is found (~303 bundles in practice), but
  budget a minute or two.
- **No Stories, highlights, saved, tagged or collection surfaces.**
- **Private accounts untested.** A creator the session cannot see is reported as
  an error, but that message does not reliably distinguish *private* from
  *renamed*.

## Scope notes

Per the brief, this does **not** attempt to bypass CAPTCHAs, MFA, or any access
control. It only reads content the logged-in account can already see, at a
human-ish pace, using the account's own session cookies. The same applies to
Instagram: a `/challenge/` redirect is reported and the run stops.
