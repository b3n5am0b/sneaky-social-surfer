"""SQLite access and schema migrations.

One writer (the worker) and one reader (the API) share a file over a Docker
volume, so WAL is on and writes are short. Connections are plain ``sqlite3``
rather than async: FastAPI runs synchronous endpoints in a threadpool, and a
single-user POC gains nothing from a second, async flavour of every query.
"""

import logging
import sqlite3
import threading
import time
from pathlib import Path

from . import repo

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS platform_accounts (
  platform        TEXT PRIMARY KEY,
  enabled         INTEGER NOT NULL DEFAULT 1,
  status          TEXT NOT NULL DEFAULT 'unknown',
  status_detail   TEXT,
  username        TEXT,
  last_checked_at INTEGER,
  last_fetch_at   INTEGER
);

CREATE TABLE IF NOT EXISTS sources (
  id          INTEGER PRIMARY KEY,
  platform    TEXT NOT NULL,
  kind        TEXT NOT NULL,
  target      TEXT,
  enabled     INTEGER NOT NULL DEFAULT 1,
  cursor      TEXT,
  created_at  INTEGER NOT NULL,
  -- Did this target resolve the last time anyone looked? 'ok', 'not_found' or
  -- 'unknown'. A handle is a thing a user types, so being wrong is ordinary
  -- and has to be visible rather than buried in a log line.
  check_state  TEXT,
  check_detail TEXT,
  checked_at   INTEGER,
  UNIQUE(platform, kind, target)
);
-- SQLite treats NULLs as distinct in a UNIQUE constraint, so the constraint
-- above does not actually stop a second sources row for a 'home' feed, whose
-- target is NULL. This index is what makes the declared intent hold.
CREATE UNIQUE INDEX IF NOT EXISTS idx_sources_unique
  ON sources(platform, kind, COALESCE(target, ''));

CREATE TABLE IF NOT EXISTS items (
  id            TEXT PRIMARY KEY,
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
  media_state   TEXT NOT NULL DEFAULT 'pending',
  media_error   TEXT,
  raw_json      TEXT
);
CREATE INDEX IF NOT EXISTS idx_items_feed ON items(media_state, created_at DESC);

CREATE TABLE IF NOT EXISTS media_files (
  id         INTEGER PRIMARY KEY,
  item_id    TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  kind       TEXT NOT NULL,
  path       TEXT NOT NULL,
  bytes      INTEGER NOT NULL,
  mime       TEXT NOT NULL,
  width      INTEGER, height INTEGER, duration REAL,
  position   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_media_item ON media_files(item_id, position);

CREATE TABLE IF NOT EXISTS interactions (
  item_id   TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
  seen_at   INTEGER,
  liked_at  INTEGER,
  hidden_at INTEGER
);

CREATE TABLE IF NOT EXISTS fetch_runs (
  id           INTEGER PRIMARY KEY,
  platform     TEXT NOT NULL,
  source_id    INTEGER,
  started_at   INTEGER NOT NULL,
  finished_at  INTEGER,
  status       TEXT NOT NULL,
  items_found  INTEGER DEFAULT 0,
  items_stored INTEGER DEFAULT 0,
  error        TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_recent ON fetch_runs(started_at DESC);

-- Preferences changed from the UI rather than from .env. The API writes them
-- and the worker reads them, and those are separate processes, so a shared
-- table is the only place both can see the same value.
CREATE TABLE IF NOT EXISTS app_settings (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);

-- Breaker state lives outside platform_accounts so that clearing a breaker
-- never races with a status write from a concurrent check.
CREATE TABLE IF NOT EXISTS breakers (
  platform       TEXT PRIMARY KEY,
  failures       INTEGER NOT NULL DEFAULT 0,
  open_until     INTEGER,
  last_reason    TEXT,
  next_attempt_at INTEGER
);
"""

# Seeded so a fresh install has something that actually paginates. Personal home
# feeds on low-follow accounts return almost nothing (POC2_BRIEF.md section 9).
DEFAULT_SOURCES = (
    ('reddit', 'home', None),
    ('reddit', 'subreddit', 'videos'),
    ('reddit', 'subreddit', 'pics'),
    ('instagram', 'home', None),
    ('facebook', 'home', None),
    ('facebook', 'saved', None),
    ('youtube', 'home', None),
    ('youtube', 'shorts', None),
)


# The app shipped as ReelVault. A vault created under that name holds every
# item, cookie and cursor, and the rename must not orphan it.
LEGACY_DB_NAMES = ('reelvault.db',)


def adopt_legacy_db(path: Path) -> None:
    """Rename a database written under the app's previous name.

    Runs before the first connect, because SQLite would otherwise cheerfully
    create an empty file at the new path and the vault would look wiped.
    The -wal and -shm siblings move too: leaving a WAL behind loses whatever
    had not been checkpointed.
    """
    if path.exists():
        return
    for name in LEGACY_DB_NAMES:
        legacy = path.with_name(name)
        if not legacy.exists():
            continue
        for suffix in ('', '-wal', '-shm'):
            source = legacy.with_name(legacy.name + suffix)
            if source.exists():
                source.rename(path.with_name(path.name + suffix))
        log.info('Adopted the existing vault from %s', legacy.name)
        return


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA synchronous=NORMAL')
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('PRAGMA busy_timeout=30000')
    # The feed's ORDER BY calls this. Registered here because every connection
    # in both processes is built by this function, and a query using it against
    # a connection without it fails with 'no such function'.
    conn.create_function('item_jitter', 1, repo.item_jitter, deterministic=True)
    return conn


class ThreadLocalConnection:
    """One SQLite connection per thread, behind one object.

    A sqlite3 connection is not safe to use from two threads at once, and
    FastAPI runs every ``def`` endpoint in a threadpool. One shared connection
    survives a desktop browser poking at it one request at a time; a phone
    opening a feed fires a dozen media requests in the same instant, and then
    the threads interleave on one cursor -- raising InterfaceError on some
    requests and, worse, handing others an empty result that reads as a 404 for
    media that is sitting right there on disk.

    Attribute access is delegated, so callers keep using it as a connection.
    """

    def __init__(self, path: Path):
        self._path = path
        self._local = threading.local()

    def __getattr__(self, name):
        conn = getattr(self._local, 'conn', None)
        if conn is None:
            conn = connect(self._path)
            self._local.conn = conn
        return getattr(conn, name)


def _dedupe_sources(conn: sqlite3.Connection) -> None:
    """Collapse duplicate 'home' sources left by an earlier, NULL-tolerant run.

    Runs before the unique index is created, which would otherwise fail on a
    database that already has duplicates.
    """
    if not conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='sources'"
    ).fetchone():
        return
    dupes = conn.execute(
        'SELECT MIN(id) AS keep, GROUP_CONCAT(id) AS ids FROM sources '
        "GROUP BY platform, kind, COALESCE(target, '') HAVING COUNT(*) > 1").fetchall()
    for row in dupes:
        drop = [int(i) for i in row['ids'].split(',') if int(i) != row['keep']]
        placeholders = ','.join('?' * len(drop))
        conn.execute(f'UPDATE items SET source_id = ? WHERE source_id IN ({placeholders})',
                     [row['keep'], *drop])
        conn.execute(f'DELETE FROM sources WHERE id IN ({placeholders})', drop)
        log.info('Collapsed %d duplicate source row(s)', len(drop))
    if dupes:
        conn.commit()


def _add_columns(conn: sqlite3.Connection, table: str, columns) -> None:
    """Add columns an older schema did not have.

    ``CREATE TABLE IF NOT EXISTS`` is a no-op on a table that already exists, so
    a new column reaches an existing vault only through ALTER. Idempotent: the
    existing names are read first.
    """
    have = {row['name'] for row in conn.execute(f'PRAGMA table_info({table})')}
    for name, decl in columns:
        if name not in have:
            conn.execute(f'ALTER TABLE {table} ADD COLUMN {name} {decl}')
            log.info('Added %s.%s', table, name)


def migrate(conn: sqlite3.Connection) -> None:
    """Apply the schema. Idempotent, so it is safe on every boot."""
    current = conn.execute('PRAGMA user_version').fetchone()[0]
    _dedupe_sources(conn)
    conn.executescript(SCHEMA)
    _add_columns(conn, 'sources', (
        ('check_state', 'TEXT'),
        ('check_detail', 'TEXT'),
        ('checked_at', 'INTEGER'),
    ))
    if current != SCHEMA_VERSION:
        conn.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
        log.info('Schema at version %d', SCHEMA_VERSION)
    conn.commit()


def seed(conn: sqlite3.Connection, platforms) -> None:
    """Create the account rows and the default sources if they are absent."""
    now = int(time.time())
    for platform in platforms:
        conn.execute(
            'INSERT OR IGNORE INTO platform_accounts (platform) VALUES (?)', (platform,))
        conn.execute('INSERT OR IGNORE INTO breakers (platform) VALUES (?)', (platform,))
    for platform, kind, target in DEFAULT_SOURCES:
        if platform not in platforms:
            continue
        conn.execute(
            'INSERT OR IGNORE INTO sources (platform, kind, target, created_at) '
            'VALUES (?, ?, ?, ?)', (platform, kind, target, now))
    conn.commit()


def init(path: Path, platforms) -> sqlite3.Connection:
    adopt_legacy_db(path)
    conn = connect(path)
    migrate(conn)
    seed(conn, platforms)
    return conn
