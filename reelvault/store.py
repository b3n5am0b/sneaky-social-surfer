"""Local storage for discovered metadata and downloaded media."""

import json
import logging
import re
import time
from pathlib import Path

log = logging.getLogger(__name__)

UNSAFE_RE = re.compile(r'[^A-Za-z0-9._-]+')

MEDIA_DIRS = {
    'reel': 'reels',
    'video': 'videos',
    'photo': 'photos',
    'album': 'albums',
    'link': 'links',
    'text': 'posts',
}


def safe_name(value, fallback='item', maxlen=60):
    cleaned = UNSAFE_RE.sub('_', str(value or '')).strip('_')
    return (cleaned or fallback)[:maxlen]


class Vault:
    """Directory layout:

        <root>/metadata/index.json      aggregated discovery index
        <root>/metadata/items/<id>.json per-item metadata
        <root>/media/<type>/...         downloaded media files
    """

    def __init__(self, root):
        self.root = Path(root)
        self.meta_dir = self.root / 'metadata'
        self.items_dir = self.meta_dir / 'items'
        self.media_dir = self.root / 'media'
        for d in (self.items_dir, self.media_dir):
            d.mkdir(parents=True, exist_ok=True)

    # -- metadata --------------------------------------------------------

    def item_path(self, item):
        return self.items_dir / f"{safe_name(item.get('post_id'), 'post')}.json"

    def has_item(self, item):
        return self.item_path(item).exists()

    def save_item(self, item):
        path = self.item_path(item)
        path.write_text(json.dumps(item, indent=2, ensure_ascii=False), encoding='utf-8')
        return path

    def media_path(self, item, filename):
        sub = MEDIA_DIRS.get(item.get('type'), 'other')
        d = self.media_dir / sub
        d.mkdir(parents=True, exist_ok=True)
        return d / filename

    def write_index(self, items):
        index = {
            'generated_at': int(time.time()),
            'item_count': len(items),
            'counts_by_type': {},
            'items': [],
        }
        for it in items:
            t = it.get('type', 'unknown')
            index['counts_by_type'][t] = index['counts_by_type'].get(t, 0) + 1
            index['items'].append({
                'post_id': it.get('post_id'),
                'type': t,
                'permalink': it.get('permalink'),
                'actor': (it.get('actor') or {}).get('name'),
                'created_at': it.get('created_at'),
                'text_preview': (it.get('text') or '')[:160] or None,
                'photo_count': len(it.get('photos') or []),
                'video_count': len(it.get('videos') or []),
                'link_count': len(it.get('links') or []),
                'downloads': it.get('downloads') or [],
            })
        path = self.meta_dir / 'index.json'
        path.write_text(json.dumps(index, indent=2, ensure_ascii=False), encoding='utf-8')
        log.info('Wrote index with %d items -> %s', len(items), path)
        return path

    def load_index(self):
        path = self.meta_dir / 'index.json'
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding='utf-8'))
