import { useCallback, useEffect, useRef, useState } from 'react';

import { api } from '../api';
import { FeedCard } from '../components/FeedCard';
import type { Item } from '../types';

/** Reels saved on the platform itself, mirrored into the vault. */
export function Saved({ autoplay }: { autoplay: boolean }) {
  const [items, setItems] = useState<Item[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [exhausted, setExhausted] = useState(false);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  const sentinel = useRef<HTMLDivElement | null>(null);
  const inFlight = useRef(false);

  const load = useCallback(
    async (nextCursor: string | null, replace: boolean) => {
      if (inFlight.current) return;
      inFlight.current = true;
      setLoading(true);
      try {
        const page = await api.saved({ cursor: nextCursor, q: query || null });
        setItems((current) => (replace ? page.items : [...current, ...page.items]));
        setCursor(page.next_cursor);
        setExhausted(page.next_cursor === null);
      } finally {
        inFlight.current = false;
        setLoading(false);
      }
    },
    [query],
  );

  // Debounce the box so a search does not fire a request per keystroke.
  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(search.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    setItems([]);
    setCursor(null);
    setExhausted(false);
    void load(null, true);
  }, [load]);

  useEffect(() => {
    const node = sentinel.current;
    if (!node || exhausted) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting) && cursor) void load(cursor, false);
      },
      { rootMargin: '600px' },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [cursor, exhausted, load]);

  return (
    <div>
      <div
        className={
          'sticky top-0 z-10 border-b border-ink-line bg-ink/95 px-3 py-2 backdrop-blur'
        }
      >
        <input
          type="search"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder="Search saved reels by title, caption or author"
          className={
            'w-full rounded-lg bg-ink-soft px-3 py-2 text-sm text-slate-100 ' +
            'ring-1 ring-ink-line ring-inset placeholder:text-slate-500 ' +
            'focus:ring-sky-400/50 focus:outline-none'
          }
        />
      </div>

      {items.map((item) => (
        <FeedCard
          key={item.id}
          item={item}
          autoplay={autoplay}
          onSeen={(id) => api.markSeen(id).catch(() => undefined)}
          onToggleLike={(entry) => {
            const liked = entry.liked_at !== null;
            setItems((current) =>
              current.map((row) =>
                row.id === entry.id
                  ? { ...row, liked_at: liked ? null : Math.floor(Date.now() / 1000) }
                  : row,
              ),
            );
            const call = liked ? api.unlike(entry.id) : api.like(entry.id);
            call.catch(() => undefined);
          }}
          onHide={(id) => {
            setItems((current) => current.filter((row) => row.id !== id));
            api.hide(id).catch(() => undefined);
          }}
        />
      ))}

      <div ref={sentinel} className="h-px" />
      {loading && <p className="py-6 text-center text-sm text-slate-500">Loading…</p>}
      {!loading && items.length === 0 && (
        <div className="m-3 rounded-lg border border-ink-line p-4 text-sm text-slate-400">
          {query ? (
            <p>Nothing saved matches “{query}”.</p>
          ) : (
            <>
              <p className="font-medium text-slate-200">No saved reels downloaded yet.</p>
              <p className="mt-2">
                The worker walks your Facebook saved collection a page at a time, on
                purpose — fetching it all at once is what gets a session rate-limited.
                Items show up here as their video finishes downloading.
              </p>
            </>
          )}
        </div>
      )}
    </div>
  );
}
