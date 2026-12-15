import { useEffect, useState } from 'react';

import { api } from '../api';
import { FeedCard } from '../components/FeedCard';
import type { Item } from '../types';

export function Liked({ autoplay }: { autoplay: boolean }) {
  const [items, setItems] = useState<Item[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    api
      .liked()
      .then((page) => setItems(page.items))
      .finally(() => setLoading(false));
  }, []);

  const onToggleLike = (item: Item) => {
    setItems((current) => current.filter((entry) => entry.id !== item.id));
    api.unlike(item.id).catch(() => undefined);
  };

  return (
    <div>
      <p className="px-3 py-3 text-xs text-slate-500">
        Likes are stored on this box only. Nothing is ever sent back to a platform. They
        also protect an item's media from being evicted when the vault fills up.
      </p>
      {items.map((item) => (
        <FeedCard
          key={item.id}
          item={item}
          autoplay={autoplay}
          onSeen={(id) => api.markSeen(id).catch(() => undefined)}
          onToggleLike={onToggleLike}
          onHide={(id) => {
            setItems((current) => current.filter((entry) => entry.id !== id));
            api.hide(id).catch(() => undefined);
          }}
        />
      ))}
      {loading && <p className="py-6 text-center text-sm text-slate-500">Loading…</p>}
      {!loading && items.length === 0 && (
        <p className="px-3 text-sm text-slate-500">Nothing liked yet.</p>
      )}
    </div>
  );
}
