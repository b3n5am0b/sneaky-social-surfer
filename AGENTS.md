# Working on Sneaky Social Surfer

A self-hosted, ad-free reader for social accounts you already have. Three parts:
a FastAPI `api`, a separate `worker` process that does all the fetching, and a
React PWA. State is one SQLite file plus media on disk.

`README.md` covers setup and how it works. This file is what gets you in
trouble if you don't know it.

## Layout

```
backend/sneaky_social_surfer/   the app
frontend/                       the PWA
reelvault/                      POC1 CLI -- a different program. Leave it alone.
```

The root `reelvault/` directory is the earlier CLI proof of concept. It is
still named that on purpose and `test_parsing.py` imports it.

## Commands

```bash
nix-shell                       # python, node, yt-dlp, ffmpeg, sqlite
cd backend  && ruff check --select E,F,I,W --line-length 100 sneaky_social_surfer
cd frontend && npx tsc --noEmit && npm run build
docker compose build && docker compose up -d
docker compose logs -f worker
```

Code style is in the global CLAUDE.md and enforced by the two commands above.
Run them once when you finish a change; don't rebuild the container to check
your work unless you are testing something that only breaks in the container.

## Rules that are not negotiable

These come from the project brief and are not up for redesign:

- Never log or return a cookie value. Replace cookie paths with
  `<cookies.txt>` in any message, and mask account ids.
- Never attempt to bypass a CAPTCHA, MFA or a checkpoint. Report
  `state='challenge'` and stop.
- Never hardcode a persisted query id. Scrape it from the page's own bundles.
- Hand yt-dlp the post permalink, never a CDN URL.
- Verify downloaded bytes, not exit codes. yt-dlp exits 0 on an empty result.
- Be honest about limitations and likely breakage. These platforms change.

## Architecture invariants

- **Adapters are the only platform-aware code.** Everything above
  `adapters/` works on `types.py` and cannot tell Reddit from YouTube. If a
  feature needs a platform name outside an adapter, the design is wrong.
- **Errors are a taxonomy, not a string.** `PlatformError` splits into
  `AuthError` / `RateLimited` / `ChallengeRequired` / `NotFound` /
  `SchemaError`, and the breaker behaves differently for each. Raising the
  wrong one has consequences: a 404 raised as `AuthError` marks working
  cookies expired and opens the breaker over somebody's typo.
- **A bad source must never break a run.** One wrong handle gets flagged on
  its own row; the other sources keep going.
- **One writer.** The worker owns every write to the vault. A second worker
  replica would corrupt the cursor bookkeeping.
- **The API never fetches.** A run takes minutes. The API queues a row and
  the worker picks it up.

## Things that cost hours to learn

- **yt-dlp rewrites the cookie jar** it is given via `--cookies`. Two
  processes pointed at the same file rotate each other's session tokens until
  it dies. Copy the jar per invocation.
- **SQLite needs one connection per thread.** FastAPI runs `def` endpoints in
  a threadpool; a shared connection hands some requests `InterfaceError` and
  others an empty result that looks like a 404 for media sitting on disk.
- **`.env` overrides every default in `config.py`.** If a setting looks
  ignored, check there first. It is not readable from every tool.
- **The container runs as uid 999.** `docker compose exec` runs as root and
  bypasses the entrypoint's privilege drop, so files created that way are
  root-owned and the app cannot read them.
- **Settings the UI changes live in the database**, not in `config.py` --
  the worker is a different process and cannot see the API's objects.

## Scope

This is a proof of concept. No unit tests, no documentation polish. Prove the
path works and move on.

**No inbox, chat or messaging.** Decided after probing both platforms, so don't
rediscover it: Messenger threads are end-to-end encrypted and the plaintext is
not on Meta's servers for any cookie to unlock, the non-encrypted path is a
proprietary sync protocol, and `mbasic`/`m.facebook.com` now redirect to the
same client-side app. Instagram's inbox API answers as authenticated and then
refuses with `4415001`, and its DMs are on the same encryption migration. A DM
vault would also store the other correspondent's private messages, which
nothing else here does. If it comes up, the only honest routes are Meta's
"Download your information" export or the Graph API via a Professional account
-- not a cookie-based reader.
