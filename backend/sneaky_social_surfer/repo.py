"""Every SQL statement in one place.

The API and the worker both read and write the same tables, so the queries live
here rather than being written twice with two slightly different ideas of what
"visible in the feed" means.

The feed's definition of visible is a single rule, applied once:
``media_state = 'complete' AND hidden_at IS NULL``. Items whose media is still
downloading, failed or has been evicted are simply not in the feed -- the
frontend never renders a placeholder for media that is not on disk.
"""

import hashlib
import json
import logging
import time
from dataclasses import asdict

log = logging.getLogger(__name__)

# COALESCE because not every platform gives a creation timestamp; falling back
# to discovery time keeps those items in a sensible place instead of last.
SORT_KEY = 'COALESCE(i.created_at, i.discovered_at)'

# The feed is blended rather than strictly reverse-chronological. Items arrive
# in per-platform bursts -- one source finishes all of Instagram before the
# next starts on Facebook -- and most platforms give no creation timestamp, so
# a plain ORDER BY on the timestamp renders as one platform block after
# another. Items are bucketed into coarse windows instead and shuffled inside
# each window: an older window still sorts below a newer one, but within a
# window the order is a stable hash of the item id. Widen the window to mix
# harder, narrow it to stay closer to true chronology.
BLEND_WINDOW = 6 * 3600
BLEND_SLOTS = 1024
BLEND_KEY = (f'(CAST({SORT_KEY} / {BLEND_WINDOW} AS INTEGER) * {BLEND_SLOTS} '
             '+ item_jitter(i.id))')


def item_jitter(item_id):
    """A stable pseudo-random slot for an item id, used to blend the feed.

    Registered on every connection as the SQL function ``item_jitter``.
    Deterministic on purpose: SQLite's ``random()`` re-rolls per row on every
    query, so page two would overlap page one and drop items in between.
    """
    digest = hashlib.sha1(str(item_id or '').encode()).digest()
    return int.from_bytes(digest[:4], 'big') % BLEND_SLOTS

ITEM_COLUMNS = """
  i.id, i.platform, i.source_id, i.type, i.permalink, i.author_name, i.author_handle,
  i.author_url, i.title, i.text, i.created_at, i.discovered_at, i.sponsored,
  i.source_label, i.like_count, i.comment_count, i.media_state, i.media_error,
  x.seen_at, x.liked_at, x.hidden_at
"""


def now():
    return int(time.time())


# -- preferences ---------------------------------------------------------

def get_setting(conn, key, default=None):
    row = conn.execute('SELECT value FROM app_settings WHERE key = ?', (key,)).fetchone()
    return row['value'] if row else default


def set_setting(conn, key, value):
    conn.execute(
        'INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) '
        'ON CONFLICT(key) DO UPDATE SET value = excluded.value, '
        'updated_at = excluded.updated_at', (key, str(value), now()))
    conn.commit()


# -- items ---------------------------------------------------------------

def upsert_item(conn, item, source_id):
    """Insert a discovered item, or refresh the counters of a known one.

    Deduped on the id *and* the permalink: the same post reaches us through
    more than one source (a creator grid and the home feed), and on Facebook the
    same story can arrive under two different ids.
    """
    existing = conn.execute(
        'SELECT id FROM items WHERE id = ? OR permalink = ?',
        (item.id, item.permalink)).fetchone()
    if existing:
        conn.execute(
            'UPDATE items SET like_count = ?, comment_count = ? WHERE id = ?',
            (item.like_count, item.comment_count, existing['id']))
        return False

    conn.execute(
        'INSERT INTO items (id, platform, source_id, type, permalink, author_name, '
        'author_handle, author_url, title, text, created_at, discovered_at, sponsored, '
        'source_label, like_count, comment_count, media_state, raw_json) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (item.id, item.platform, source_id, item.type, item.permalink, item.actor.name,
         item.actor.username, item.actor.url, item.title, item.text, item.created_at,
         now(), int(bool(item.sponsored)), item.source_label, item.like_count,
         item.comment_count, 'deferred' if item.deferred else 'pending',
         _encode_raw(item)))
    return True


def _encode_raw(item):
    """What goes in ``items.raw_json``.

    The platform payload, for debugging -- plus the media references, because
    discovery and download are separate steps and the references have to
    survive in between. ``media_files`` holds files that exist; this holds
    files that are still wanted.
    """
    payload = {
        'media': [asdict(ref) for ref in item.media],
        'links': item.links,
        'raw': item.raw,
    }
    return json.dumps(payload, default=str)[:200000]


def stored_media_refs(row):
    """The media references recorded for a pending item."""
    try:
        payload = json.loads(row['raw_json'] or '{}')
    except (json.JSONDecodeError, TypeError):
        return []
    refs = payload.get('media') if isinstance(payload, dict) else None
    return [ref for ref in (refs or []) if isinstance(ref, dict) and ref.get('url')]


def stored_links(row):
    try:
        payload = json.loads(row['raw_json'] or '{}')
    except (json.JSONDecodeError, TypeError):
        return []
    links = payload.get('links') if isinstance(payload, dict) else None
    return [link for link in (links or []) if isinstance(link, str)]


# States an item can be shown in. Anything but 'complete' renders as a poster
# with a play button rather than a player; the media is not on disk yet.
VISIBLE_STATES = ('complete', 'deferred', 'requested', 'downloading')
_VISIBLE_SQL = "i.media_state IN ('complete', 'deferred', 'requested', 'downloading')"

# Saved collections are mirrored into the same items table, so the feed has to
# subtract them. NOT EXISTS rather than NOT IN: an item with no source row at
# all still belongs in the feed, and `NULL NOT IN (...)` would drop it.
_NOT_SAVED_SQL = (
    'NOT EXISTS (SELECT 1 FROM sources fs '
    "WHERE fs.id = i.source_id AND fs.kind = 'saved')"
)


def request_download(conn, item_id):
    """Mark a deferred item as wanted. Returns the new state, or None."""
    row = conn.execute(
        'SELECT media_state FROM items WHERE id = ?', (item_id,)).fetchone()
    if row is None:
        return None
    if row['media_state'] in ('deferred', 'failed'):
        conn.execute(
            "UPDATE items SET media_state = 'requested', media_error = NULL "
            'WHERE id = ?', (item_id,))
        conn.commit()
        return 'requested'
    return row['media_state']


def requested_items(conn, limit=4):
    """Items a user asked for, oldest request first."""
    return conn.execute(
        "SELECT * FROM items WHERE media_state = 'requested' "
        'ORDER BY discovered_at LIMIT ?', (limit,)).fetchall()


def set_media_state(conn, item_id, state, error=None):
    conn.execute('UPDATE items SET media_state = ?, media_error = ? WHERE id = ?',
                 (state, (error or None) and str(error)[:500], item_id))


def replace_media_files(conn, item_id, files):
    conn.execute('DELETE FROM media_files WHERE item_id = ?', (item_id,))
    for file in files:
        conn.execute(
            'INSERT INTO media_files (item_id, kind, path, bytes, mime, width, height, '
            'duration, position) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (item_id, file.kind, file.path, file.bytes, file.mime, file.width,
             file.height, file.duration, file.position))


def pending_items(conn, platform=None, limit=50):
    sql = "SELECT * FROM items WHERE media_state = 'pending'"
    params = []
    if platform:
        sql += ' AND platform = ?'
        params.append(platform)
    sql += ' ORDER BY discovered_at ASC LIMIT ?'
    params.append(limit)
    return conn.execute(sql, params).fetchall()


def media_for(conn, item_id):
    return conn.execute(
        'SELECT id, kind, path, bytes, mime, width, height, duration, position '
        'FROM media_files WHERE item_id = ? ORDER BY position, id', (item_id,)).fetchall()


def get_item(conn, item_id):
    return conn.execute(
        f'SELECT {ITEM_COLUMNS} FROM items i '
        'LEFT JOIN interactions x ON x.item_id = i.id WHERE i.id = ?',
        (item_id,)).fetchone()


def decode_cursor(cursor):
    """A feed cursor is '<sort_key>:<item_id>' -- stable under new arrivals."""
    if not cursor:
        return None
    head, _, item_id = str(cursor).partition(':')
    try:
        return int(head), item_id
    except ValueError:
        return None


def encode_cursor(row):
    """Both paging queries select their own ordering value as ``sort_key``.

    The feed orders by the blended key and the saved screen by plain time, so
    the cursor has to carry whichever one its query sorted on.
    """
    return f"{row['sort_key']}:{row['id']}"


def feed(conn, cursor=None, platform=None, seen=False, limit=20):
    """One page of the unified, reverse-chronological feed.

    Unseen is the default: the feed is for things you have not watched yet.
    ``seen=True`` is the other half -- going back to something on purpose.

    Items mirrored from a platform's own saved collection are excluded: they
    have their own screen and are not new arrivals to work through.
    """
    where = [_VISIBLE_SQL, 'x.hidden_at IS NULL', _NOT_SAVED_SQL]
    params = []
    if platform:
        where.append('i.platform = ?')
        params.append(platform)
    where.append('x.seen_at IS NOT NULL' if seen else 'x.seen_at IS NULL')
    decoded = decode_cursor(cursor)
    if decoded:
        sort_at, item_id = decoded
        where.append(f'({BLEND_KEY} < ? OR ({BLEND_KEY} = ? AND i.id < ?))')
        params += [sort_at, sort_at, item_id]

    sql = (f'SELECT {ITEM_COLUMNS}, {BLEND_KEY} AS sort_key FROM items i '
           'LEFT JOIN interactions x ON x.item_id = i.id '
           f"WHERE {' AND '.join(where)} "
           f'ORDER BY {BLEND_KEY} DESC, i.id DESC LIMIT ?')
    return conn.execute(sql, params + [limit + 1]).fetchall()


def liked_items(conn, limit=100):
    return conn.execute(
        f'SELECT {ITEM_COLUMNS} FROM items i '
        'JOIN interactions x ON x.item_id = i.id '
        'WHERE x.liked_at IS NOT NULL ORDER BY x.liked_at DESC LIMIT ?',
        (limit,)).fetchall()


def saved_items(conn, query=None, cursor=None, limit=20):
    """One page of items that came from a platform's own saved collection.

    Same cursor shape as the feed, so the two screens page identically.
    """
    where = [_VISIBLE_SQL, 'x.hidden_at IS NULL', "s.kind = 'saved'"]
    params = []
    if query:
        # Reels carry no real title, so the caption and the author are what a
        # search can usefully match.
        where.append('(i.title LIKE ? OR i.text LIKE ? OR i.author_name LIKE ?)')
        params += [f'%{query}%'] * 3
    decoded = decode_cursor(cursor)
    if decoded:
        sort_at, item_id = decoded
        where.append(f'({SORT_KEY} < ? OR ({SORT_KEY} = ? AND i.id < ?))')
        params += [sort_at, sort_at, item_id]

    sql = (f'SELECT {ITEM_COLUMNS}, {SORT_KEY} AS sort_key FROM items i '
           'LEFT JOIN interactions x ON x.item_id = i.id '
           'JOIN sources s ON s.id = i.source_id '
           f"WHERE {' AND '.join(where)} "
           f'ORDER BY {SORT_KEY} DESC, i.id DESC LIMIT ?')
    return conn.execute(sql, params + [limit + 1]).fetchall()


# -- interactions ---------------------------------------------------------

def _touch_interaction(conn, item_id):
    conn.execute('INSERT OR IGNORE INTO interactions (item_id) VALUES (?)', (item_id,))


def set_interaction(conn, item_id, column, value):
    """Set seen_at / liked_at / hidden_at. ``column`` is never user input."""
    assert column in ('seen_at', 'liked_at', 'hidden_at')
    _touch_interaction(conn, item_id)
    conn.execute(f'UPDATE interactions SET {column} = ? WHERE item_id = ?',
                 (value, item_id))
    conn.commit()


# -- sources --------------------------------------------------------------

def sources(conn, platform=None, enabled_only=False):
    sql = 'SELECT * FROM sources'
    where, params = [], []
    if platform:
        where.append('platform = ?')
        params.append(platform)
    if enabled_only:
        where.append('enabled = 1')
    if where:
        sql += ' WHERE ' + ' AND '.join(where)
    return conn.execute(sql + ' ORDER BY platform, kind, target', params).fetchall()


def source(conn, source_id):
    return conn.execute('SELECT * FROM sources WHERE id = ?', (source_id,)).fetchone()


def set_source_check(conn, source_id, state, detail=None):
    """Record whether a source's target resolved.

    ``detail`` is a human sentence for the UI, never a URL with a token or a
    cookie in it -- the adapters produce these messages and are held to that.
    """
    conn.execute(
        'UPDATE sources SET check_state = ?, check_detail = ?, checked_at = ? '
        'WHERE id = ?', (state, detail, now(), source_id))
    conn.commit()


def add_source(conn, platform, kind, target):
    conn.execute(
        'INSERT OR IGNORE INTO sources (platform, kind, target, created_at) '
        'VALUES (?, ?, ?, ?)', (platform, kind, target, now()))
    conn.commit()
    return conn.execute(
        'SELECT * FROM sources WHERE platform = ? AND kind = ? AND target IS ?',
        (platform, kind, target)).fetchone()


def delete_source(conn, source_id):
    cur = conn.execute('DELETE FROM sources WHERE id = ?', (source_id,))
    conn.commit()
    return cur.rowcount > 0


def set_source_enabled(conn, source_id, enabled):
    conn.execute('UPDATE sources SET enabled = ? WHERE id = ?',
                 (1 if enabled else 0, source_id))
    conn.commit()


def set_source_cursor(conn, source_id, cursor):
    conn.execute('UPDATE sources SET cursor = ? WHERE id = ?', (cursor, source_id))
    conn.commit()


# -- accounts -------------------------------------------------------------

def accounts(conn):
    return conn.execute('SELECT * FROM platform_accounts ORDER BY platform').fetchall()


def account(conn, platform):
    return conn.execute('SELECT * FROM platform_accounts WHERE platform = ?',
                        (platform,)).fetchone()


def set_account_status(conn, platform, status):
    """Record the result of a check. ``detail`` never contains a cookie value."""
    conn.execute(
        'UPDATE platform_accounts SET status = ?, status_detail = ?, username = ?, '
        'last_checked_at = ? WHERE platform = ?',
        (status.state, status.detail, status.username, now(), platform))
    conn.commit()


def mark_fetched(conn, platform):
    conn.execute('UPDATE platform_accounts SET last_fetch_at = ? WHERE platform = ?',
                 (now(), platform))
    conn.commit()


def set_account_enabled(conn, platform, enabled):
    conn.execute('UPDATE platform_accounts SET enabled = ? WHERE platform = ?',
                 (1 if enabled else 0, platform))
    conn.commit()


# -- fetch runs -----------------------------------------------------------

def start_run(conn, platform, source_id=None, status='running'):
    cur = conn.execute(
        'INSERT INTO fetch_runs (platform, source_id, started_at, status) '
        'VALUES (?, ?, ?, ?)', (platform, source_id, now(), status))
    conn.commit()
    return cur.lastrowid


def finish_run(conn, run_id, status, items_found=0, items_stored=0, error=None):
    conn.execute(
        'UPDATE fetch_runs SET finished_at = ?, status = ?, items_found = ?, '
        'items_stored = ?, error = ? WHERE id = ?',
        (now(), status, items_found, items_stored, error and str(error)[:500], run_id))
    conn.commit()


def claim_queued_runs(conn):
    """Take the runs the API queued. Returns the claimed rows."""
    rows = conn.execute(
        "SELECT * FROM fetch_runs WHERE status = 'queued' ORDER BY id").fetchall()
    for row in rows:
        conn.execute("UPDATE fetch_runs SET status = 'running' WHERE id = ?", (row['id'],))
    conn.commit()
    return rows


def recent_runs(conn, limit=25):
    return conn.execute(
        'SELECT * FROM fetch_runs ORDER BY started_at DESC, id DESC LIMIT ?',
        (limit,)).fetchall()


# -- stats ----------------------------------------------------------------

def stats(conn):
    by_state = {
        row['media_state']: row['n'] for row in conn.execute(
            'SELECT media_state, COUNT(*) AS n FROM items GROUP BY media_state')
    }
    by_platform = {
        row['platform']: row['n'] for row in conn.execute(
            "SELECT platform, COUNT(*) AS n FROM items WHERE media_state = 'complete' "
            'GROUP BY platform')
    }
    totals = conn.execute(
        'SELECT COUNT(*) AS files, COALESCE(SUM(bytes), 0) AS bytes FROM media_files'
    ).fetchone()
    liked = conn.execute(
        'SELECT COUNT(*) AS n FROM interactions WHERE liked_at IS NOT NULL').fetchone()
    seen = conn.execute(
        'SELECT COUNT(*) AS n FROM interactions WHERE seen_at IS NOT NULL').fetchone()
    return {
        'items_by_state': by_state,
        'feed_items_by_platform': by_platform,
        'items_total': sum(by_state.values()),
        'media_files': totals['files'],
        'vault_bytes': totals['bytes'],
        'liked': liked['n'],
        'seen': seen['n'],
    }
