# Sneaky Social Surfer — Social Platform Investigation Findings

Results of the feasibility investigation that preceded the proof of concept.
Operating instructions for the CLI POC live in `README.CLI.md`; this document
records **what we learned about the platforms themselves** and how much of it to
trust.

**Five platforms tested, all five can be fetched from.** Facebook and Instagram
were investigated in depth; Reddit, X and TikTok were scoped to the narrower
question of *can content actually be discovered and downloaded* — no unit tests,
no hardening.

Investigated: Facebook 14 December 2026, Instagram / Reddit / X / TikTok
15 December 2026. Verified against live logged-in accounts using yt-dlp
2026.08.19 and gallery-dl 1.32.10.

* **Part I — Facebook** — sections 1–7
* **Part II — Instagram** — sections 8–13
* **Part III — Meta: what the two have in common** — section 14
* **Part IV — Reddit, X, TikTok** — sections 15–17
* **Part V — All five platforms compared** — section 18

---

# Part I — Facebook

---

## 1. The headline result

**Feed discovery is possible.** This was the open question — downloading a known
URL is trivial, enumerating your *own* feed is the hard part — and the answer is
yes, via Facebook's own Relay/GraphQL machinery:

1. The logged-in homepage embeds a Relay payload with the first ~9 feed stories,
   the `news_feed` connection cursor, and 33 `__relay_internal__pv__*` provider
   variables.
2. The persisted-query id for `CometNewsFeedPaginationQuery` is recovered at
   runtime by scraping Facebook's own JS bundles (146 query ids extracted from
   ~20 bundles).
3. Replaying that query with the cursor pages through the feed indefinitely.

Verified: **60 unique items across multiple pagination pages**, then 15 media
files (49.7 MiB) downloaded and validated as real MP4/JPEG.

**Creator-specific reels are easier than the feed.** A creator's
`/<handle>/reels/` tab embeds its first batch of reels directly in the page
payload — 10 reels found for KodeKloudHQ with permalink, owner, duration and
dimensions, requiring no pagination, no cursor and no persisted-query id.

---

## 2. Things that cost us time — worth knowing before you extend this

### `mbasic.facebook.com` is dead
The plain-HTML endpoint that most tutorials and older scraping projects depend
on now **302-redirects to `www`** (`?__mmr=1&_rdr`). Any guide recommending
`mbasic` or `m.facebook.com` HTML parsing is obsolete. This removes the easy
path and is why the GraphQL route was necessary.

### Persisted query ids are not stable
`doc_id` values appear nowhere in the page HTML — they live inside JS bundles as
`__d("<QueryName>_facebookRelayOperation",[],(function(...){a.exports="<id>"}))`.
They rotate frequently. **Hardcoding them guarantees breakage**, so they are
scraped per-run. (`CometNewsFeedPaginationQuery` was `29170555089302760` during
this investigation — recorded as a data point, not relied upon.)

### Responses are streamed, not a single JSON document
Facebook uses `@defer`/`@stream`, so one HTTP response is several
newline-separated JSON chunks: chunk 0 carries `edges[0]`, later chunks each
carry one edge addressed by `path: ["viewer","news_feed","edges",N]`, and a
final chunk delivers `page_info` with the next cursor. Naive `json.loads()` on
the body fails.

### Getting the GraphQL variables wrong fails *quietly*
An incorrect cursor returned HTTP 200 with `{"data":{"viewer":{"news_feed":
{"edges":[]}}}}` and a generic `field_exception` — no useful error. The fix was
using the cursor belonging to the `news_feed` connection specifically (several
unrelated `end_cursor` values appear in the page) and the real `jazoest`.

### Facebook's vanity URLs fuzzy-match to the wrong entity
`facebook.com/KodeKloud/` silently redirects to `/kode.kloud/` — a **personal
profile** named "Kode Kloud" (UI offers "Add friend"/"Report profile"), not the
company. The company is `KodeKloudHQ`. Anything pointed at creators in bulk must
verify the resolved entity rather than trusting the handle.

### Facebook lies about file types
Image URLs containing `.png` frequently serve JPEG bytes. Deriving the extension
from the URL produces files whose extension contradicts their content; the
extension is now sniffed from magic bytes.

---

## 3. What can be discovered vs. downloaded

| Content type | Discovered | Downloaded | Mechanism | Verified live |
|---|---|---|---|---|
| **Reels (feed)** | yes | **yes** | yt-dlp via reel permalink | yes — 7 reels, valid MP4 |
| **Reels (by creator)** | yes | **yes** | `/<handle>/reels/` tab + yt-dlp | yes — 2 KodeKloud reels, 1080x1920 + AAC |
| **Photos** | yes | **yes** | direct CDN URL from feed payload | yes — valid JPEG/PNG |
| **Albums / multi-photo** | yes | **yes** | per-photo direct, or gallery-dl for full set | yes |
| **Videos (non-reel)** | yes | expected | identical yt-dlp path to reels | **not present in sampled feed** |
| **Link / article posts** | yes | metadata only | URL + title recorded; article not fetched | **not present in sampled feed** |
| **Text-only posts** | yes | n/a | metadata only | yes |
| Sponsored / ads | yes | skipped by default | `--include-sponsored` to keep | yes |
| Stories (24h) | no | no | separate surface, not implemented | — |
| Groups / Marketplace enumeration | no | no | out of scope | — |

### Honest gaps
Across ~60 sampled feed items this account's feed contained **only** reels,
photos, albums and text posts. No plain videos and no external-article shares
appeared, so those two paths are implemented and covered by offline tests but
**never exercised against live data**. Plain videos use the same yt-dlp path
reels succeed on (low risk); link posts are metadata-only by design.

---

## 4. Tooling verdict

Existing tools were investigated before writing extraction code, as instructed.

| Tool | Role | Verdict |
|---|---|---|
| **yt-dlp** | reels + videos | **Essential.** Handles DASH manifests and signed CDN URLs, actively maintained against Facebook changes. Does *not* enumerate feeds or creator reels. |
| **gallery-dl** | photos, sets, albums | **Useful, partial.** Resolves photo posts and parent albums. **Has no reels extractor** (photo/set/video/albums/photos/avatar/user only). |
| **ffmpeg** | DASH merging | **Recommended.** Without it, reels cap at the ~720p progressive stream. With it: 1080x1920 VP9 + AAC. |
| custom code | **discovery** | Unavoidable. No existing tool enumerates a personal Facebook feed. |

**The division of labour that works:** custom code for discovery, established
tools for retrieval. Writing our own media downloader would have been the wrong
call — yt-dlp absorbs Facebook's player changes for free.

### Photo resolution is not a detail
- **Direct CDN (default)** — fast, URL already in the payload, but these are
  *feed preview* images: observed ~520x700.
- **`--gallery-dl`** — one extra request per post, returns **full resolution**
  (observed 1536x2048) and finds photos the preview omitted.

---

## 5. Reliability — expect this to break

It depends entirely on undocumented internals that Facebook changes without
notice or versioning.

| Risk | Likelihood | Mitigation in place | Residual |
|---|---|---|---|
| Persisted query ids rotate | **high** | scraped per-run | breaks if the query is renamed |
| Response shape changes | medium | tree-walks on `__typename` rather than fixed paths | breaks on field renames |
| JS bundle format changes | medium | single regex, fails loudly | pagination stops; inline stories still work |
| Rate limiting / checkpoint | medium | none — keep `-n` modest | account challenge |
| CDN URL expiry | certain | re-discover rather than reuse | stored URLs dead within hours |

Graceful degradation: if pagination breaks, the ~9 inline homepage stories still
work. A per-item download failure records the error and continues.

Other constraints:
- **The feed is personalised and non-deterministic** — two runs return different
  stories. There is no "fetch everything"; you page through what Facebook serves.
- **Reels trays** bundle several reels into one feed unit; these are expanded and
  deduplicated by post id *and* permalink.
- No MFA/CAPTCHA/checkpoint handling **by design** — those are left to a real
  browser, per the brief.

---

## 6. Security posture

- Cookie **values never logged or written to the vault** — verified by scanning
  every vault file against all 7 cookie values: zero matches.
- Subprocess logs replace the cookie path with `<cookies.txt>`.
- The account's numeric id is masked (`1000...61`) in all output.
- All four cookie failure modes (missing file, malformed format, absent
  `c_user`/`xs`, expired session) exit cleanly with code 2 and actionable text.
- `cookies.txt` and `vault/` are gitignored. **That file is a password
  equivalent** — full account access, no MFA prompt.

---

## 7. Recommendation for Sneaky Social Surfer proper

The approach is viable, with eyes open:

1. **Keep discovery and retrieval separate.** Discovery is the fragile,
   Facebook-specific part; retrieval is a solved problem owned by yt-dlp.
2. **Treat breakage as routine, not exceptional.** Fail loudly per-item, keep
   partial results, make the scraping layer swappable.
3. **Store metadata aggressively, media lazily.** Metadata is cheap and
   permanent; CDN URLs expire within hours, so re-discover rather than cache URLs.
4. **Prefer creator-pinned ingestion over feed scraping** where the use case
   allows — the reels-tab path has far fewer moving parts than feed pagination.
5. **Pace requests conservatively.** The quickest way to lose this capability is
   a checkpoint on the account.

### Not yet addressed
Stories, Groups/Marketplace enumeration, comment threads, numeric
`profile.php?id=` creator URLs, creator reels **beyond** the first embedded
batch (needs the same pagination treatment as the feed), and incremental
"what's new since last run" sync.

---

# Part II — Instagram

---

## 8. The headline result

**Instagram was the easier of the two platforms**, which was not the expected
outcome. Both the personal feed and a named creator's grid are reachable, and
the response format is simpler than Facebook's.

Two surfaces, both verified live:

| Surface | Persisted query | Takes |
| --- | --- | --- |
| Personal timeline | `PolarisFeedTimelineRootV2Query` | cursor + `variant: "home"` |
| Creator grid | `PolarisProfilePostsQuery` | **plain `username`** |

The creator query accepting a bare `username` is the single most useful finding
in this part. The obvious way to resolve a handle to the numeric id Instagram
normally wants — `/api/v1/users/web_profile_info/?username=…` — answers **HTTP
429** for ordinary web sessions. Because `PolarisProfilePostsQuery` takes the
handle directly, that lookup is never needed, which removes both a request and
a rate-limit exposure.

**Verified live:**

* **Feed:** 5 items (2 photos, 2 albums, 1 reel) → 18 files, 14.9 MiB
* **Creator:** 2 `@mercedesamg` reels → 1080x1920 VP9 + AAC, 10.3 MiB
* 88 persisted query ids resolved from Instagram's JS bundles per run
* 9 Relay provider flags scraped from the homepage

---

## 9. Things that cost us time — worth knowing before you extend this

### The `/api/v1/` REST API is closed to web sessions
This is Instagram's equivalent of `mbasic.facebook.com` being dead, and it is
the thing most online guidance still gets wrong. Every tutorial recommends
`/api/v1/feed/timeline/` with an `X-IG-App-ID` header. What actually happens:

| Endpoint | Result |
| --- | --- |
| `POST /api/v1/feed/timeline/` | **HTTP 200 with the SPA HTML shell** |
| `POST /api/v1/clips/user/` | **HTTP 200 with the SPA HTML shell** |
| `GET /api/v1/users/web_profile_info/` | **HTTP 429** |

The HTML-with-200 behaviour is the nasty one: naive code sees a success status
and then fails on `json.loads`. The session is fine — the route simply is not
available to it. `post_graphql()` therefore treats a response body starting with
`<` as an explicit, named error rather than letting it fall through.

### Instagram's persisted queries use a different suffix
Facebook registers them as `<Name>_facebookRelayOperation`; Instagram uses
`<Name>_instagramRelayOperation`. Reusing the Facebook regex found 166
operations and **not one** of the Polaris queries we needed — a silent
near-miss, since 166 looks like success.

### The bundle URLs are JSON-escaped
Bundle URLs appear inside embedded JSON as `https:\/\/static.cdninstagram.com\/…`.
A regex whose character class excluded backslashes matched **9 bundles instead
of 567**, and the doc_id scan came up empty for the right reason but looked like
the wrong one. Unescape before scanning.

### There are ~567 bundles, and scanning all of them is slow
Facebook referenced a few dozen; Instagram references hundreds, and a full scan
costs minutes of wall clock. `discover_doc_ids(want=…)` stops as soon as the
requested queries have been found — in practice ~303 of 567 bundles for the feed
query. Without that short-circuit every command pays a multi-minute startup.

### A low-follow account exhausts its timeline almost immediately
Instagram returns a node typed `end_of_feed_demarcator` and then **stops
paginating** — `has_next_page` goes false and the cursor dries up. On the test
account that happened after 4 items, so a request for 5 could not be satisfied
by pagination alone.

The web app's own reaction to hitting the end is to re-query **without a
cursor**, which Instagram answers with a fresh batch of recommendations. The
discoverer does the same, bounded by `max_refreshes` (default 2) and guarded
against looping when a refresh yields nothing new. This is why the feed run
reports `by source: {'recommended': 4, 'following': 1}` — on an account that
follows few people, most of the "feed" is legitimately recommendations.

### Carousel CDN URLs are quality-capped
The `video_versions` URLs embedded in the payload are the **progressive**
rendition. For one Mercedes carousel:

* embedded CDN URL → **720x960**
* what yt-dlp sees → **1080x1440 VP9** (plus two lower DASH rungs)

So album videos are routed through one `yt-dlp` pass over the post permalink
rather than fetched from the embedded URL. This is the same lesson as the
Facebook ffmpeg finding: *the URL in the payload is not the best version of the
media.*

Incidentally, those carousel clips have **no audio track at all** — every format
yt-dlp lists is `video only`. That is faithful to the source, not a merge
failure; worth knowing before someone "fixes" it.

### `media_type` alone cannot identify a reel
Reels are `media_type: 2` — but so are ordinary videos. The discriminator is
`product_type == 'clips'`. Classification therefore checks `product_type`
first and only then falls back to `media_type` (1 = photo, 2 = video,
8 = carousel).

### The timeline is four different node shapes
Each edge carries exactly one of: `media` (an account you follow),
`explore_story` (a recommendation), `ad`, or `end_of_feed_demarcator`. Code that
assumes `node.media` exists will silently skip most of a recommendation-heavy
feed.

---

## 10. What can be discovered vs. downloaded (Instagram)

| Content type | Discovered | Downloaded | Mechanism | Verified live |
| --- | --- | --- | --- | --- |
| **Reels (feed)** | yes | **yes** | yt-dlp via `/reel/<code>/` | yes — 720x1280 VP9 + AAC |
| **Reels (by creator)** | yes | **yes** | `PolarisProfilePostsQuery` + yt-dlp | yes — 2 reels, 1080x1920 + AAC |
| **Photos** | yes | **yes** | best `image_versions2` candidate, direct CDN | yes — up to 3072x4096 JPEG |
| **Carousels / albums** | yes | **yes** | photos direct; videos via one yt-dlp pass | yes — 15 files across 2 albums |
| **Carousel videos** | yes | **yes** | yt-dlp over the post permalink | yes — 1080x1440 VP9 |
| **Videos (non-reel, standalone)** | yes | expected | identical yt-dlp path to reels | **not present in sampled feed** |
| Sponsored / ads | yes | skipped by default | `--include-sponsored` to keep | yes — ad nodes seen and dropped |
| Stories / highlights | no | no | separate surface, not implemented | — |
| Saved / tagged / collections | no | no | out of scope | — |

### Honest gaps
* **Standalone non-reel videos never appeared** in the sampled feed — the same
  gap as Facebook. The path is implemented and shares the yt-dlp route that
  reels succeed on, and carousel video children did exercise video handling, but
  a `product_type: 'feed'` + `media_type: 2` post was never seen live.
* **`ig-fetch --gallery-dl` is unverified.** The flag is wired through, but
  every live photo run used the direct-CDN path.
* **Private accounts were not tested.** `PolarisProfilePostsQuery` returns no
  connection for an account the session cannot see; that is reported as a named
  error, but the message distinguishing *private* from *renamed* from *query
  changed* is a guess, not something observed.
* **Images are not resolution-capped the way Facebook's feed previews are** —
  `image_versions2` carried 13–14 candidates and the largest was a genuine
  3072x4096 original. No gallery-dl round trip is needed for photo quality here,
  unlike on Facebook.

---

## 11. Tooling verdict (Instagram)

| Tool | Role | Verdict |
| --- | --- | --- |
| **yt-dlp** | reels, videos, carousel videos | **Essential**, and the only route to the best renditions. But note: its `instagram:user` extractor is **flagged `CURRENTLY BROKEN`** in 2026.08.19. |
| **gallery-dl** | photos, sets | **Not needed for quality here.** Has many Instagram extractors (avatar, collection, followers, following, guide, highlights, info, photos, saved, tagged…) but **none for the personal timeline**. |
| **ffmpeg** | DASH merging | **Recommended**, same as Facebook — reels arrive as separate VP9 + AAC streams. |
| custom code | **discovery** | Unavoidable, for the second time. |

**The key tooling fact:** yt-dlp ships `instagram:user` and it is *marked broken
in the shipped version*, while neither tool offers any personal-timeline
extractor at all. Both of the things actually asked for — enumerate my feed,
enumerate a creator — fall outside what either tool does. That is the clearest
confirmation of the division of labour from Part I: **discovery is ours,
retrieval is theirs.**

---

## 12. Reliability (Instagram)

| Risk | Likelihood | Mitigation in place | Residual |
| --- | --- | --- | --- |
| **Rate limiting (429)** | **high** | named error, no auto-retry; early-exit bundle scan | **we tripped it during probing** |
| Persisted query ids rotate | **high** | scraped per-run, never hardcoded | breaks if a query is renamed |
| `/api/v1/` stays closed | certain | not relied on at all | — |
| Response shape changes | medium | fixed connection keys | breaks on connection rename |
| Bundle URL format changes | medium | single regex, fails loudly | doc_id lookup fails with a named error |
| CDN URL expiry | certain | re-discover rather than reuse | stored URLs dead within hours |
| Feed exhaustion | **certain on low-follow accounts** | cursor-less refresh, bounded | fewer items than requested |

**Rate limiting is the top risk, well ahead of anything else.** Facebook's main
hazard was a checkpoint; Instagram's is a 429, and it arrives much sooner. We
hit one during probing, from a handful of requests. Both the 429 path in
`post_graphql()` and the one in `authenticate()` raise an explicit "wait several
minutes" error instead of retrying — retrying is what turns a soft limit into a
hard one.

Graceful degradation: the homepage payload carries the first page inline, so
even if pagination fails entirely, 4–9 items are still discoverable with zero
extra GraphQL requests.

---

## 13. Security posture (Instagram)

Identical guarantees to Part I, re-verified against the Instagram session:

* Cookie **values never logged or written to the vault** — scanned all 25
  metadata files against all 8 cookie values: **zero matches**.
* Subprocess logs replace the cookie path with `<cookies.txt>`.
* The account id is masked (`1228...93`) in all output; the username is shown
  because it is already public.
* All four cookie failure modes — missing file, malformed format, absent
  `sessionid`/`ds_user_id`, expired session — exit cleanly with **code 2** and
  actionable text.
* `cookies_instagram.txt` is gitignored. **It is a password equivalent**:
  `sessionid` alone grants full account access with no MFA prompt.
* No CAPTCHA, MFA or checkpoint handling, by design. A `/challenge/` redirect is
  reported and the run stops.

---

# Part III — Meta: what the two have in common

---

## 14. The pattern across both Meta platforms

Meta runs the same architecture twice, which is good news for a third surface:

| | Facebook (Comet) | Instagram (Polaris) |
| --- | --- | --- |
| Transport | Relay persisted queries | Relay persisted queries |
| doc_id suffix | `_facebookRelayOperation` | `_instagramRelayOperation` |
| Endpoint | `/api/graphql/` | `/graphql/query` + `X-IG-App-ID` |
| First page | embedded in homepage HTML | embedded in homepage HTML |
| Provider flags | scraped from HTML | scraped from HTML |
| Response | **`@defer`/`@stream` chunks** | **single JSON document** |
| Legacy easy path | `mbasic` — dead | `/api/v1/` — closed |
| Top failure risk | account checkpoint | **HTTP 429** |
| Creator lookup | vanity URL (fuzzy-matches wrongly) | **plain `username` variable** |

**What transfers to a new Meta surface:** load the logged-in page, read the
embedded Relay payload for a free first page plus the cursor and provider flags,
scrape the doc_id from the JS bundles at runtime, then replay the query. That
recipe worked twice with no structural changes — only the suffix, the endpoint
and the response framing differ.

**What does not transfer:** every field name. The two platforms describe the
same concepts completely differently — `post_id` vs `code`, `attachments` vs
`carousel_media`, attachment styles vs `product_type`. Normalising both into one
item shape at the edge of each discoverer is what let `Vault` and `Downloader`
stay platform-agnostic, and it is the structural decision worth keeping.

### Instagram-specific additions to "not yet addressed"
Stories and highlights, saved/tagged/collection surfaces, private-account
behaviour, standalone non-reel videos (never sampled), the `--gallery-dl` photo
path, and incremental "what's new since last run" sync. Creator-grid pagination
**is** implemented here (bounded by `max_pages`), which is the one thing the
Facebook side still lacks.

---

# Part IV — Reddit, X, TikTok

Scoped to download feasibility only. Each section records what works, what it
cost, and what was deliberately left alone.

---

## 15. Reddit — the easiest platform by a wide margin

**Append `.json` to any listing URL.** No persisted queries, no tokens, no HTML
scraping, no JS bundle archaeology. Session cookies are needed only for
*personalised* listings (your own home feed and your custom feeds).

| Surface | Endpoint |
| --- | --- |
| Home feed | `/best.json` |
| Custom feed | `/user/<user>/m/<name>/.json` |
| **Feed discovery** | `/api/multi/mine.json` |
| Identity check | `/api/me.json` |

**Feed self-discovery took one request.** `/api/multi/mine.json` returned
`testfeed` with its four subreddits directly — no guessing, no scraping. This
was budgeted at two minutes and cost seconds.

**Verified live:**

* **Home:** 3 items (1 video, 1 link, 1 album) → 7 files, 16.1 MiB
* **testfeed:** 3 items (3 galleries) → 14 files, 2.8 MiB
* Video came down h264 + **merged AAC audio**

### Things worth knowing

**An empty home feed is not a bug.** This account subscribes to nothing, so
`/best.json` returns `dist: 0` — exactly what the website shows. The discoverer
falls back to `r/popular`, which is what Reddit itself puts on an empty home
page, and logs that it did so. Anyone reading a `dist: 0` as breakage will waste
time; check `/subreddits/mine/subscriber.json` first.

**`/hot.json` returns 403** while `/best.json` and `/r/popular.json` are fine.
No obvious reason; just do not rely on `hot`.

**Reddit serves galleries as WebP.** All 20 gallery images arrived as
`RIFF/WebP`, not JPEG. Gallery children live in `media_metadata` keyed by id,
with the display order in `gallery_data.items` — the two must be joined, and the
URLs are HTML-escaped (`&amp;`) and need unescaping.

**Videos need yt-dlp, not the `fallback_url`.** Reddit splits video and audio
into separate DASH streams; `fallback_url` is video-only. Pointing yt-dlp at the
post permalink gets both merged.

### Discovered vs. downloaded

| Content type | Discovered | Downloaded | Verified live |
| --- | --- | --- | --- |
| **Galleries** | yes | **yes** | yes — 20 WebP files |
| **Videos (v.redd.it)** | yes | **yes** | yes — h264 + AAC |
| **Single images** | yes | expected | path implemented, not sampled |
| **Link posts** | yes | metadata only | yes — recorded, article not fetched |
| **Text posts** | yes | n/a | yes |

---

## 16. X (Twitter) — hardest of the three, and the schema has moved

X's current web client is a Relay app served from `abs.twimg.com/x-web/`. Two
things cost real time:

**Query ids use backtick template literals.** They appear as
``params:{id:`...`,name:`...`}`` — not quoted strings. Every regex written for
Meta's `queryId:"..."` form finds exactly zero. This is the single thing most
likely to waste an afternoon.

**Media moved off `legacy.extended_entities`.** The old field that every
tutorial and older library parses is gone. Media now hangs off `media_entities2`
as `__typename: ApiMediaEntity`, with `type: photo|video|animated_gif`.

Auth needs the **public web bearer token plus the `ct0` cookie echoed back as the
`x-csrf-token` header** — cookies alone are not enough.

Resolved from 118 JS chunks:

| Query | id |
| --- | --- |
| `HomeTimeline` (For You) | `tj7MjXSJlkhQxs0kVJHQWw` |
| `HomeLatestTimelineQuery` (Following) | `v-bJr1fjwzF5WwK85Z-Tqg` |

**Verified live:** 2 videos, 34.6 MiB, both h264 + AAC — one at **2194x1840**.

### Things worth knowing

**The timeline is non-deterministic, and that reads as a bug.** The first sample
returned 24 photos and **zero** videos; the next returned 8 videos. A run that
finds nothing is not necessarily broken — it needs another page.

**`ext_playlists` is empty in the timeline payload**, so there are no playable
variant URLs to extract. `expanded_url` gives the status URL, and yt-dlp takes
it from there. Discovery and retrieval are cleanly separated here whether you
want them to be or not.

**The v1.1 API is retired.** `/1.1/account/settings.json` answers HTTP 404 with
`code: 34`. Useful signal, though: a *structured API error* rather than HTML
proves the request reached the API and the session is live.

---

## 17. TikTok — works, with one real caveat

Tested twice: first with a guest cookie file, then with a logged-in one.

**Verified live (logged in):** 2 videos, 18.7 MiB, both **HEVC 1080x1920 + AAC**
(55.5K and 1.3M likes).

For comparison, the same code on the guest session produced 1080p + a 20K 720p
clip. Logging in measurably improved what the home page carries.

### The caveat, stated plainly

**This reads the home page's server-rendered item set, not the For You feed.**
Items come from `__UNIVERSAL_DATA_FOR_REHYDRATION__` →
`webapp.updated-items`, and the `source` field records `home_embedded` so no
stored item misrepresents itself. Logging in changed *what that payload
contains*, not *which payload is read*.

The real personalised feed lives behind `/api/recommend/item_list/`, which
requires TikTok's signed request parameters (`X-Bogus` / `_signature`).
Generating those was **not attempted** — it is the one genuinely unfinished
thread across all five platforms.

### A bug worth recording

The first guest run wrote a **`.mp3`** into the videos directory. That post's
embedded `playAddr` was empty, so yt-dlp found only the backing music track and
happily downloaded it. Items with an empty `playAddr` are now skipped rather
than silently producing audio files with video names. **Lesson: "yt-dlp
succeeded" is not the same as "you got a video."**

---

# Part V — All five platforms compared

---

## 18. The shape of the problem across five platforms

| | Facebook | Instagram | Reddit | X | TikTok |
| --- | --- | --- | --- | --- | --- |
| **Feed discovery** | GraphQL | GraphQL | **`.json` suffix** | GraphQL | embedded JSON |
| **Rotating query ids** | yes | yes | **none** | yes | none |
| **Bundle scraping needed** | yes (~dozens) | yes (567) | **no** | yes (118) | no |
| **Extra auth header** | — | `X-IG-App-ID` | — | **bearer + `ct0`** | — |
| **Response framing** | `@defer` chunks | single JSON | single JSON | single JSON | HTML-embedded |
| **Retrieval** | yt-dlp | yt-dlp | yt-dlp | yt-dlp | yt-dlp |
| **Named-source support** | creator reels | creator grid | **custom feeds** | not built | not built |
| **Top risk** | checkpoint | **429** | 403 on some listings | schema churn | **signed params** |
| **Effort to reach** | high | medium | **trivial** | high | low |

### What held across all five

**Discovery is ours, retrieval is theirs.** Every single platform needed custom
code to enumerate a feed, and every single platform's media came down through
yt-dlp. Not one existing tool enumerates a personal feed anywhere — and where
one claims to, it is broken (`instagram:user` ships flagged `CURRENTLY BROKEN`).
Writing a downloader would have been the wrong call five times over.

**One item shape was worth the discipline.** Five platforms describe the same
concepts incompatibly — `post_id`/`code`/`id`/`rest_id`, `attachments`/
`carousel_media`/`gallery_data`/`media_entities2`/`webapp.updated-items`.
Normalising at the edge of each discoverer meant `Vault` and `Downloader` were
written once and never touched again as platforms were added. Namespaced ids
(`ig_`, `rd_`, `x_`, `tt_`) let all five share one vault without collision.

**The legacy easy path is dead everywhere.** `mbasic` (Facebook), `/api/v1/`
(Instagram), `/1.1/` (X) are all gone or closed. Reddit's `.json` is the sole
survivor, and it is the only platform that needed no reverse engineering at all.
Any guide recommending the old routes is out of date.

**Payload URLs are not the best version of the media.** Facebook capped at
~720p without ffmpeg, Instagram's carousel URLs at 720x960 vs 1080x1440 via
DASH, Reddit's `fallback_url` is video-only, TikTok's `playAddr` is sometimes
empty. In every case the fix was to hand yt-dlp the *post permalink* and let it
resolve the streams. Run with ffmpeg available or accept worse output.

**Verify the bytes, not the exit code.** Three separate near-misses: Facebook
served JPEG from `.png` URLs, Instagram's silent carousel clips looked like a
merge failure but were faithful, and TikTok wrote an `.mp3` after a "successful"
download. Magic-byte sniffing and an `ffprobe` pass caught all three; exit codes
caught none of them.

### Security posture — all five

Cookie values never logged or written to any vault; verified by scanning every
metadata file against every cookie value across all platforms: **zero matches**
(Facebook 30x7, Instagram 25x8, Reddit 7x8, X 3x7, TikTok 4x10). Subprocess logs
replace cookie paths with `<cookies.txt>`. Account ids masked. All cookie files
gitignored via `cookies*.txt` / `*_cookies.txt`. No CAPTCHA, MFA or checkpoint
bypass anywhere — challenges are reported and the run stops.

### Not yet addressed, across all five

TikTok request signing (the only hard blocker), X creator/named-list support,
Reddit single-image posts (never sampled), Stories/highlights on Meta, private
accounts, comment threads, and incremental "what's new since last run" sync on
every platform.
