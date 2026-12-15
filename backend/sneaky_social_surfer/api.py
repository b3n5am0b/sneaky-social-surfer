"""The REST API, and the host for the built PWA.

Read-mostly: the worker owns writes to items and media, the API owns writes to
interactions, cookies and sources. Everything the frontend needs is here, and
nothing here ever returns a cookie value -- ``/api/settings/platforms`` reports
whether a file exists and how many cookies are in it, never what they are.
"""

import logging
import secrets
import time

from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import db, repo, retention
from .adapters import Registry
from .breaker import Breakers
from .config import PLATFORMS, QUALITY_HEIGHTS, QUALITY_TIERS, get_settings
from .cookies import CookieError, CookieStore
from .media import YTDLP
from .worker import configure_logging

log = logging.getLogger(__name__)

FEED_PAGE_SIZE = 20
MAX_FEED_PAGE_SIZE = 50
STREAM_CHUNK = 256 * 1024

# Cookie uploads are text files; anything larger is a mistake or an attack.
MAX_COOKIE_UPLOAD = 2 * 1024 * 1024

# Source checks per batch request. Each one is a real page fetch against the
# platform, so the cap is what keeps "check these 300 creators" from being a
# scrape; the client sends the rest in further calls, which also gives it
# something to show progress with.
MAX_BATCH_CHECK = 10


# -- request bodies -------------------------------------------------------

class CookiePaste(BaseModel):
    text: str = Field(min_length=1, description='A raw Netscape cookies.txt paste.')


class SourceCreate(BaseModel):
    platform: str
    kind: str
    target: str | None = None
    # A target is probed before it is stored. An account that exists but has
    # posted nothing yet is a real case, so the user can insist.
    skip_check: bool = False


class SourceUpdate(BaseModel):
    enabled: bool


class PlatformUpdate(BaseModel):
    enabled: bool


class PreferencesUpdate(BaseModel):
    video_quality: str | None = None


class SourceCheckBatch(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=MAX_BATCH_CHECK)


class FetchRequest(BaseModel):
    platform: str | None = None


# -- serialisation ---------------------------------------------------------

def media_payload(row):
    return {
        'id': row['id'],
        'kind': row['kind'],
        # The bytes are served by the API, never by the platform's CDN: nothing
        # about rendering the feed talks to a tracker.
        'url': f"/api/media/{row['id']}",
        'mime': row['mime'],
        'bytes': row['bytes'],
        'width': row['width'],
        'height': row['height'],
        'duration': row['duration'],
        'position': row['position'],
    }


def item_payload(conn, row):
    return {
        'id': row['id'],
        'platform': row['platform'],
        'type': row['type'],
        'permalink': row['permalink'],
        'author': {
            'name': row['author_name'],
            'handle': row['author_handle'],
            'url': row['author_url'],
        },
        'title': row['title'],
        'text': row['text'],
        'created_at': row['created_at'],
        'discovered_at': row['discovered_at'],
        'source_label': row['source_label'],
        'like_count': row['like_count'],
        'comment_count': row['comment_count'],
        'sponsored': bool(row['sponsored']),
        # 'complete' means the media is on disk; anything else is a poster and
        # a play button waiting for an on-demand fetch.
        'media_state': row['media_state'],
        'media_error': row['media_error'],
        'media': [media_payload(m) for m in repo.media_for(conn, row['id'])],
        'seen_at': row['seen_at'],
        'liked_at': row['liked_at'],
    }


def source_payload(row):
    return {
        'id': row['id'],
        'platform': row['platform'],
        'kind': row['kind'],
        'target': row['target'],
        'enabled': bool(row['enabled']),
        'has_cursor': bool(row['cursor']),
        # None means nobody has looked yet -- a source seeded at install time,
        # or one added before this column existed.
        'check_state': row['check_state'],
        'check_detail': row['check_detail'],
        'checked_at': row['checked_at'],
    }


def run_payload(row):
    return {
        'id': row['id'],
        'platform': row['platform'],
        'source_id': row['source_id'],
        'started_at': row['started_at'],
        'finished_at': row['finished_at'],
        'status': row['status'],
        'items_found': row['items_found'],
        'items_stored': row['items_stored'],
        'error': row['error'],
    }


# -- app -------------------------------------------------------------------

def create_app(settings=None):
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    settings.ensure_dirs()

    # Create and migrate the schema once, then hand every request its own
    # thread's connection -- see ThreadLocalConnection for why.
    db.init(settings.db_path, PLATFORMS).close()
    conn = db.ThreadLocalConnection(settings.db_path)
    cookie_store = CookieStore(settings.cookie_dir)
    registry = Registry(settings, cookie_store)
    breakers = Breakers(conn, settings)

    app = FastAPI(title='Sneaky Social Surfer', version='0.2.0', docs_url='/api/docs',
                  openapi_url='/api/openapi.json')
    app.state.settings = settings
    app.state.conn = conn

    def require_token(request: Request):
        """Single-user bearer auth. No token configured means no auth."""
        expected = settings.auth_token
        if not expected:
            return
        header = request.headers.get('authorization') or ''
        supplied = header[7:] if header[:7].lower() == 'bearer ' else ''
        if not supplied and request.url.path.startswith('/api/media/'):
            # A <video src> cannot send an Authorization header, so the media
            # route alone also accepts the token as a query parameter.
            supplied = request.query_params.get('token') or ''
        if not secrets.compare_digest(supplied, expected):
            raise HTTPException(status_code=401, detail='Invalid or missing token.')

    guard = [Depends(require_token)]

    def known_platform(platform):
        if platform not in registry:
            raise HTTPException(
                status_code=404,
                detail=f'Unknown platform "{platform}". v1 covers: '
                       f'{", ".join(registry.names)}.')
        return platform

    def known_item(item_id):
        row = repo.get_item(conn, item_id)
        if row is None:
            raise HTTPException(status_code=404, detail='No such item.')
        return row

    # -- feed --------------------------------------------------------------

    @app.get('/api/feed', dependencies=guard)
    def get_feed(cursor: str | None = None, platform: str | None = None,
                 seen: bool = False, limit: int = FEED_PAGE_SIZE):
        """The feed. Unseen by default; ``seen=true`` is the rewatch pile."""
        limit = max(1, min(limit, MAX_FEED_PAGE_SIZE))
        if platform:
            known_platform(platform)
        rows = repo.feed(conn, cursor, platform, seen, limit)
        has_more = len(rows) > limit
        rows = rows[:limit]
        return {
            'items': [item_payload(conn, row) for row in rows],
            'next_cursor': repo.encode_cursor(rows[-1]) if rows and has_more else None,
        }

    @app.get('/api/saved', dependencies=guard)
    def get_saved(cursor: str | None = None, q: str | None = None,
                  limit: int = FEED_PAGE_SIZE):
        """Items pulled from a platform's own saved collection."""
        limit = max(1, min(limit, MAX_FEED_PAGE_SIZE))
        rows = repo.saved_items(conn, (q or '').strip() or None, cursor, limit)
        has_more = len(rows) > limit
        rows = rows[:limit]
        return {
            'items': [item_payload(conn, row) for row in rows],
            'next_cursor': repo.encode_cursor(rows[-1]) if rows and has_more else None,
        }

    @app.get('/api/liked', dependencies=guard)
    def get_liked(limit: int = 100):
        rows = repo.liked_items(conn, max(1, min(limit, 500)))
        return {'items': [item_payload(conn, row) for row in rows]}

    @app.get('/api/items/{item_id}', dependencies=guard)
    def get_item(item_id: str):
        payload = item_payload(conn, known_item(item_id))
        # Shared article URLs are only interesting on the detail view, and
        # reading them means reading raw_json, which is too big to put in a
        # feed page.
        stored = conn.execute('SELECT raw_json FROM items WHERE id = ?',
                              (item_id,)).fetchone()
        payload['links'] = repo.stored_links(stored) if stored else []
        return payload

    @app.post('/api/items/{item_id}/seen', dependencies=guard)
    def mark_seen(item_id: str):
        known_item(item_id)
        repo.set_interaction(conn, item_id, 'seen_at', int(time.time()))
        return {'id': item_id, 'seen': True}

    @app.post('/api/items/{item_id}/like', dependencies=guard)
    def like(item_id: str):
        known_item(item_id)
        repo.set_interaction(conn, item_id, 'liked_at', int(time.time()))
        # Local only. Nothing is ever pushed back to the platform.
        return {'id': item_id, 'liked': True}

    @app.delete('/api/items/{item_id}/like', dependencies=guard)
    def unlike(item_id: str):
        known_item(item_id)
        repo.set_interaction(conn, item_id, 'liked_at', None)
        return {'id': item_id, 'liked': False}

    @app.post('/api/items/{item_id}/download', dependencies=guard)
    def request_download(item_id: str):
        """Ask for a deferred item's media. The worker picks it up within 15s.

        The API never downloads: a long video takes minutes and the worker owns
        every write to the vault.
        """
        known_item(item_id)
        state = repo.request_download(conn, item_id)
        return {'id': item_id, 'media_state': state}

    @app.post('/api/items/{item_id}/hide', dependencies=guard)
    def hide(item_id: str):
        known_item(item_id)
        repo.set_interaction(conn, item_id, 'hidden_at', int(time.time()))
        return {'id': item_id, 'hidden': True}

    # -- media -------------------------------------------------------------

    @app.get('/api/media/{media_id}', dependencies=guard)
    def get_media(media_id: int, request: Request):
        row = conn.execute(
            'SELECT path, mime, bytes FROM media_files WHERE id = ?',
            (media_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail='No such media file.')

        root = settings.vault_dir.resolve()
        path = (root / row['path']).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            # Stored paths are ours, but a traversal check costs nothing.
            raise HTTPException(status_code=410, detail='Media file is gone from the vault.')
        return _range_response(path, row['mime'], request.headers.get('range'))

    # -- settings ----------------------------------------------------------

    @app.get('/api/settings/platforms', dependencies=guard)
    def get_platforms():
        out = []
        for row in repo.accounts(conn):
            platform = row['platform']
            if platform not in registry:
                continue
            limits = settings.limits(platform)
            out.append({
                'platform': platform,
                'enabled': bool(row['enabled']),
                'status': row['status'],
                'status_detail': row['status_detail'],
                'username': row['username'],
                'last_checked_at': row['last_checked_at'],
                'last_fetch_at': row['last_fetch_at'],
                # Metadata about the cookie file. Never its contents.
                'cookies': cookie_store.info(platform),
                'breaker': breakers.state(platform),
                'interval_min': limits.interval_min,
                'items_per_run': limits.items_per_run,
                'source_kinds': list(registry.get(platform).supported_source_kinds),
            })
        return {'platforms': out}

    @app.put('/api/settings/platforms/{platform}/cookies', dependencies=guard)
    def put_cookies(platform: str, body: CookiePaste):
        known_platform(platform)
        try:
            result = cookie_store.write(platform, body.text)
        except CookieError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        registry.get(platform).invalidate()
        status = _check(platform)
        return {'saved': result, 'status': _status_payload(status)}

    @app.post('/api/settings/cookies/upload', dependencies=guard)
    async def upload_cookies(files: list[UploadFile] = File(...)):  # noqa: B008
        """One or more cookies.txt exports, split by domain and routed."""
        chunks = []
        for upload in files:
            data = await upload.read(MAX_COOKIE_UPLOAD + 1)
            if len(data) > MAX_COOKIE_UPLOAD:
                raise HTTPException(
                    status_code=413,
                    detail=f'{upload.filename} is larger than 2 MB; that is not a '
                           'cookies.txt file.')
            chunks.append(data.decode('utf-8', errors='replace'))
        try:
            saved = cookie_store.write_combined('\n'.join(chunks))
        except CookieError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        statuses = []
        for entry in saved:
            registry.get(entry['platform']).invalidate()
            statuses.append(_status_payload(_check(entry['platform'])))
        return {'saved': saved, 'statuses': statuses}

    @app.post('/api/settings/platforms/{platform}/check', dependencies=guard)
    def check_platform(platform: str):
        known_platform(platform)
        return _status_payload(_check(platform))

    @app.patch('/api/settings/platforms/{platform}', dependencies=guard)
    def update_platform(platform: str, body: PlatformUpdate):
        known_platform(platform)
        repo.set_account_enabled(conn, platform, body.enabled)
        return {'platform': platform, 'enabled': body.enabled}

    @app.post('/api/settings/platforms/{platform}/breaker/reset', dependencies=guard)
    def reset_breaker(platform: str):
        known_platform(platform)
        breakers.reset(platform)
        return {'platform': platform, 'breaker': breakers.state(platform)}

    @app.get('/api/settings/preferences', dependencies=guard)
    def get_preferences():
        """Preferences that live in the database rather than in .env.

        The tier list ships with the response so the UI never hardcodes a
        second copy of it.
        """
        return {
            'video_quality': repo.get_setting(
                conn, 'video_quality', settings.video_quality),
            'quality_tiers': [{'name': name, 'height': height}
                              for name, height in QUALITY_TIERS],
        }

    @app.patch('/api/settings/preferences', dependencies=guard)
    def update_preferences(body: PreferencesUpdate):
        if body.video_quality is not None:
            if body.video_quality not in QUALITY_HEIGHTS:
                raise HTTPException(
                    status_code=400,
                    detail=f'Unknown quality tier "{body.video_quality}". '
                           f'Expected one of: {", ".join(QUALITY_HEIGHTS)}.')
            repo.set_setting(conn, 'video_quality', body.video_quality)
        return get_preferences()

    @app.get('/api/settings/sources', dependencies=guard)
    def get_sources(platform: str | None = None):
        if platform:
            known_platform(platform)
        return {'sources': [source_payload(row)
                            for row in repo.sources(conn, platform=platform)]}

    @app.post('/api/settings/sources', dependencies=guard)
    def add_source(body: SourceCreate):
        known_platform(body.platform)
        adapter = registry.get(body.platform)
        if body.kind not in adapter.supported_source_kinds:
            raise HTTPException(
                status_code=400,
                detail=f'{body.platform} cannot ingest a "{body.kind}" source. '
                       f'It supports: {", ".join(adapter.supported_source_kinds)}.')
        target = (body.target or '').strip() or None
        if body.kind != 'home' and not target:
            raise HTTPException(status_code=400,
                                detail=f'A "{body.kind}" source needs a target.')

        # Look the target up before storing it. A handle that does not exist is
        # otherwise invisible until it has quietly contributed nothing to every
        # run for a week.
        state, detail = 'ok', None
        if target and not body.skip_check:
            state, detail = adapter.validate_source(body.kind, target)
            if state == 'not_found':
                raise HTTPException(status_code=404, detail=detail)

        row = repo.add_source(conn, body.platform, body.kind, target)
        repo.set_source_check(conn, row['id'], state, detail)
        return source_payload(repo.source(conn, row['id']))

    @app.patch('/api/settings/sources/{source_id}', dependencies=guard)
    def update_source(source_id: int, body: SourceUpdate):
        repo.set_source_enabled(conn, source_id, body.enabled)
        return {'id': source_id, 'enabled': body.enabled}

    @app.post('/api/settings/sources/check', dependencies=guard)
    def check_sources(body: SourceCheckBatch):
        """Re-check several targets in one call, paced per platform.

        Rate limiting is the whole design constraint here: a probe is a page
        fetch, and a few hundred fired back to back is exactly what gets an
        account a 429. Hence the per-request cap and the delay held between
        consecutive probes of the *same* platform -- different platforms have
        unrelated limits and need not wait for each other.
        """
        results, missing = [], []
        last_at: dict[str, float] = {}
        # dict.fromkeys dedupes while keeping the order the client asked for.
        for source_id in dict.fromkeys(body.ids):
            row = repo.source(conn, source_id)
            if row is None or row['platform'] not in registry:
                missing.append(source_id)
                continue
            platform = row['platform']
            elapsed = time.monotonic() - last_at.get(platform, float('-inf'))
            if elapsed < settings.source_check_delay_sec:
                time.sleep(settings.source_check_delay_sec - elapsed)
            last_at[platform] = time.monotonic()

            adapter = registry.get(platform)
            state, detail = adapter.validate_source(row['kind'], row['target'])
            repo.set_source_check(conn, source_id, state, detail)
            results.append(source_payload(repo.source(conn, source_id)))
        return {'results': results, 'missing': missing,
                'max_per_call': MAX_BATCH_CHECK}

    @app.post('/api/settings/sources/{source_id}/check', dependencies=guard)
    def check_source(source_id: int):
        """Look a stored target up again.

        Used both to clear a flag after fixing a handle and to confirm one that
        was added while the cookies were expired.
        """
        row = repo.source(conn, source_id)
        if row is None:
            raise HTTPException(status_code=404, detail='No such source.')
        if row['platform'] not in registry:
            raise HTTPException(
                status_code=400,
                detail=f'{row["platform"]} is not enabled in this build.')
        adapter = registry.get(row['platform'])
        state, detail = adapter.validate_source(row['kind'], row['target'])
        repo.set_source_check(conn, source_id, state, detail)
        return source_payload(repo.source(conn, source_id))

    @app.delete('/api/settings/sources/{source_id}', dependencies=guard)
    def delete_source(source_id: int):
        if not repo.delete_source(conn, source_id):
            raise HTTPException(status_code=404, detail='No such source.')
        return {'id': source_id, 'deleted': True}

    # -- fetching ------------------------------------------------------------

    @app.post('/api/fetch/run', dependencies=guard)
    def queue_fetch(body: FetchRequest | None = None):
        """Queue a run for the worker to pick up.

        The API never fetches: a run takes minutes and the worker owns that.
        Runs are queued as rows so they are visible in /api/fetch/runs
        immediately, which is what the Settings screen shows.
        """
        platforms = [known_platform(body.platform)] if body and body.platform \
            else list(registry.names)
        run_ids = [repo.start_run(conn, platform, status='queued')
                   for platform in platforms]
        return {'queued': run_ids, 'platforms': platforms}

    @app.get('/api/fetch/runs', dependencies=guard)
    def get_runs(limit: int = 25):
        return {'runs': [run_payload(row)
                         for row in repo.recent_runs(conn, max(1, min(limit, 200)))]}

    @app.get('/api/stats', dependencies=guard)
    def get_stats():
        data = repo.stats(conn)
        data['vault_cap_bytes'] = settings.media_cap_bytes
        data['fetch_enabled'] = settings.fetch_enabled
        data['drop_sponsored'] = settings.drop_sponsored
        data['ytdlp_available'] = bool(YTDLP)
        data['platforms'] = {
            row['platform']: {
                'status': row['status'],
                'last_fetch_at': row['last_fetch_at'],
                'breaker_open': breakers.state(row['platform'])['open'],
            }
            for row in repo.accounts(conn) if row['platform'] in registry
        }
        return data

    @app.get('/api/auth', dependencies=guard)
    def check_auth():
        """Succeeds only for a valid token, so a client can verify one.

        Without this the only way to test a token is to make a real request and
        hope, which is how a wrong token ends up stored and the app ends up
        showing stale content it can no longer refresh.
        """
        return {'ok': True}

    @app.get('/api/health')
    def health():
        # Whether a token is needed is not a secret: a 401 announces it anyway,
        # and the client needs to know before it decides to prompt.
        return {'ok': True, 'version': app.version,
                'auth_required': bool(settings.auth_token)}

    # -- helpers bound to this app ------------------------------------------

    def _check(platform):
        adapter = registry.get(platform)
        status = adapter.check()
        repo.set_account_status(conn, platform, status)
        if status.ok:
            breakers.reset(platform)
        return status

    def _status_payload(status):
        return {'ok': status.ok, 'state': status.state, 'detail': status.detail,
                'username': status.username}

    # -- the PWA -------------------------------------------------------------

    index = settings.static_dir / 'index.html'
    if index.is_file():
        @app.get('/{path:path}', include_in_schema=False)
        def spa(path: str):
            if path.startswith('api/'):
                raise HTTPException(status_code=404, detail='No such endpoint.')
            candidate = (settings.static_dir / path).resolve()
            root = settings.static_dir.resolve()
            if path and candidate.is_relative_to(root) and candidate.is_file():
                return FileResponse(candidate)
            # Any other path is a client-side route: hand back the shell.
            return FileResponse(index)
    else:
        @app.get('/', include_in_schema=False)
        def no_frontend():
            return JSONResponse(
                {'ok': True,
                 'detail': 'API is up; the PWA has not been built into '
                           f'{settings.static_dir}. See README.md.'})

    retention.evict(conn, settings)
    return app


def _range_response(path, mime, range_header):
    """Serve a file, honouring a single Range so video seeking works."""
    size = path.stat().st_size
    start, end = 0, size - 1
    partial = False

    if range_header and range_header.startswith('bytes='):
        spec = range_header[6:].split(',')[0].strip()
        first, _, last = spec.partition('-')
        try:
            if first:
                start = int(first)
                end = int(last) if last else size - 1
            elif last:
                # A suffix range: the final N bytes.
                start = max(0, size - int(last))
        except ValueError:
            start, end = 0, size - 1
        else:
            partial = True
        end = min(end, size - 1)
        if start > end or start >= size:
            return Response(status_code=416, headers={'Content-Range': f'bytes */{size}'})

    length = end - start + 1

    def stream():
        with open(path, 'rb') as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(STREAM_CHUNK, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    headers = {
        'Accept-Ranges': 'bytes',
        'Content-Length': str(length),
        'Cache-Control': 'private, max-age=86400',
    }
    if partial:
        headers['Content-Range'] = f'bytes {start}-{end}/{size}'
    return StreamingResponse(stream(), status_code=206 if partial else 200,
                             media_type=mime, headers=headers)


app = create_app()
