"""Media retention.

Metadata is kept forever -- it is tiny and it is what makes "have I already
seen this" work. Media files are capped at ``MEDIA_CAP_GB`` and evicted
least-recently-used above it.

Liked items are never evicted. That is the one place a like changes behaviour
rather than just being displayed, and it is why likes are worth storing at all
beyond showing them back to the user.

An evicted item keeps its row, gets ``media_state='skipped'``, and therefore
drops out of the feed. It is not deleted and not re-downloaded: re-fetching
something the user has already scrolled past would defeat the cap.
"""

import logging
from pathlib import Path

from . import repo

log = logging.getLogger(__name__)


def _delete_files(vault_dir, paths):
    """Remove files and any directories they leave empty. Returns bytes freed."""
    freed = 0
    parents = set()
    for rel in paths:
        path = Path(vault_dir) / rel
        try:
            if path.is_file():
                freed += path.stat().st_size
                path.unlink()
            parents.add(path.parent)
        except OSError as exc:
            log.warning('Could not delete %s: %s', rel, exc)
    for parent in parents:
        try:
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass
    return freed


def vault_bytes(conn):
    row = conn.execute('SELECT COALESCE(SUM(bytes), 0) AS n FROM media_files').fetchone()
    return row['n']


def evict(conn, settings):
    """Evict LRU media until the vault is under the cap."""
    cap = settings.media_cap_bytes
    total = vault_bytes(conn)
    if total <= cap:
        return {'evicted_items': 0, 'freed_bytes': 0, 'vault_bytes': total, 'cap': cap}

    # Least recently *looked at* first; an item never seen falls back to when it
    # was discovered, so the oldest unwatched media goes before fresh arrivals.
    candidates = conn.execute(
        'SELECT i.id, COALESCE(x.seen_at, i.discovered_at) AS recency, '
        '       COALESCE(SUM(m.bytes), 0) AS bytes '
        'FROM items i '
        'LEFT JOIN interactions x ON x.item_id = i.id '
        'JOIN media_files m ON m.item_id = i.id '
        "WHERE i.media_state = 'complete' AND x.liked_at IS NULL "
        'GROUP BY i.id ORDER BY recency ASC').fetchall()

    evicted, freed = 0, 0
    for row in candidates:
        if total - freed <= cap:
            break
        paths = [m['path'] for m in repo.media_for(conn, row['id'])]
        freed += _delete_files(settings.vault_dir, paths)
        conn.execute('DELETE FROM media_files WHERE item_id = ?', (row['id'],))
        repo.set_media_state(conn, row['id'], 'skipped',
                            'media evicted to stay under MEDIA_CAP_GB')
        evicted += 1
    conn.commit()

    remaining = vault_bytes(conn)
    if remaining > cap:
        log.warning('Vault still %.2f GB over the cap after evicting %d item(s): every '
                    'remaining item is liked', (remaining - cap) / 1024 ** 3, evicted)
    log.info('Evicted %d item(s), freed %.1f MB, vault now %.2f GB of %.2f GB',
             evicted, freed / 1024 ** 2, remaining / 1024 ** 3, cap / 1024 ** 3)
    return {'evicted_items': evicted, 'freed_bytes': freed,
            'vault_bytes': remaining, 'cap': cap}


def delete_item_media(conn, settings, item_id):
    """Drop one item's files, e.g. after a failed, partially-written download."""
    paths = [m['path'] for m in repo.media_for(conn, item_id)]
    freed = _delete_files(settings.vault_dir, paths)
    conn.execute('DELETE FROM media_files WHERE item_id = ?', (item_id,))
    conn.commit()
    return freed
