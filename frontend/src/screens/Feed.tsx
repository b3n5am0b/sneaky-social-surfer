import { useCallback, useEffect, useRef, useState } from 'react';

import { api, ApiError } from '../api';
import { FeedCard } from '../components/FeedCard';
import type { Item, Stats } from '../types';

const PLATFORMS = ['reddit', 'instagram', 'facebook', 'youtube'] as const;

interface Props {
  autoplay: boolean;
  onAuthError: () => void;
}

export function Feed({ autoplay, onAuthError }: Props) {
  const [items, setItems] = useState<Item[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [exhausted, setExhausted] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [platform, setPlatform] = useState<string | null>(null);
  // Unseen is the feed. 'Already seen' is the deliberate trip back.
  const [seen, setSeen] = useState(false);
  const [stats, setStats] = useState<Stats | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [queued, setQueued] = useState<string[] | null>(null);
  const sentinel = useRef<HTMLDivElement | null>(null);
  const inFlight = useRef(false);

  const load = useCallback(
    async (nextCursor: string | null, replace: boolean) => {
      if (inFlight.current) return;
      inFlight.current = true;
      setLoading(true);
      try {
        const page = await api.feed({ cursor: nextCursor, platform, seen });
        setItems((current) => (replace ? page.items : [...current, ...page.items]));
        setCursor(page.next_cursor);
        setExhausted(page.next_cursor === null);
        setError(null);
      } catch (exc) {
        if (exc instanceof ApiError && exc.status === 401) onAuthError();
        setError(exc instanceof Error ? exc.message : 'Could not load the feed.');
      } finally {
        inFlight.current = false;
        setLoading(false);
      }
    },
    [platform, seen, onAuthError],
  );

  useEffect(() => {
    setItems([]);
    setCursor(null);
    setExhausted(false);
    void load(null, true);
  }, [load]);

  useEffect(() => {
    api.stats().then(setStats).catch(() => undefined);
  }, [items.length === 0]);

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

  const patch = (id: string, changes: Partial<Item>) => {
    setItems((current) =>
      current.map((item) => (item.id === id ? { ...item, ...changes } : item)),
    );
  };

  const onSeen = (id: string) => {
    patch(id, { seen_at: Math.floor(Date.now() / 1000) });
    api.markSeen(id).catch(() => undefined);
  };

  const onToggleLike = (item: Item) => {
    const liked = item.liked_at !== null;
    patch(item.id, { liked_at: liked ? null : Math.floor(Date.now() / 1000) });
    const call = liked ? api.unlike(item.id) : api.like(item.id);
    call.catch(() => patch(item.id, { liked_at: item.liked_at }));
  };

  const onHide = (id: string) => {
    setItems((current) => current.filter((item) => item.id !== id));
    api.hide(id).catch(() => undefined);
  };

  const refresh = async () => {
    setRefreshing(true);
    setQueued(null);
    try {
      // Queue the fetch first, then reload: anything a worker finished since
      // the page was opened is already on disk and shows up immediately,
      // while the run just queued lands a few minutes later.
      const run = await api.runFetch().catch(() => null);
      setItems([]);
      setCursor(null);
      setExhausted(false);
      await load(null, true);
      window.scrollTo({ top: 0, behavior: 'smooth' });
      if (run) setQueued(run.platforms);
    } finally {
      setRefreshing(false);
    }
  };

  const pending = stats?.items_by_state.pending ?? 0;

  return (
    <div>
      <div
        className={
          'sticky top-0 z-10 border-b border-ink-line ' +
          'bg-ink/95 backdrop-blur'
        }
      >
        <div className="no-scrollbar flex items-center gap-2 overflow-x-auto px-3 py-2">
          <Chip active={platform === null} onClick={() => setPlatform(null)}>
            All
          </Chip>
          {PLATFORMS.map((name) => (
            <Chip
              key={name}
              active={platform === name}
              onClick={() => setPlatform(platform === name ? null : name)}
            >
              {name}
            </Chip>
          ))}
          <Chip active={seen} onClick={() => setSeen(!seen)}>
            Already seen
          </Chip>
        </div>
      </div>

      {error && (
        <p className="m-3 rounded-lg bg-rose-500/10 p-3 text-sm text-rose-300">{error}</p>
      )}

      {items.map((item) => (
        <FeedCard
          key={item.id}
          item={item}
          autoplay={autoplay}
          onSeen={onSeen}
          onToggleLike={onToggleLike}
          onHide={onHide}
        />
      ))}

      {!loading && items.length === 0 && !error && (
        <div
          className={
            'm-3 rounded-lg border border-ink-line p-4 text-sm text-slate-400'
          }
        >
          <p className="font-medium text-slate-200">Nothing in the feed yet.</p>
          <p className="mt-2">
            {seen
              ? 'Nothing here has been watched yet.'
              : platform
                ? `Nothing unseen from ${platform} has finished downloading yet.`
                : 'Items only appear once their media is fully downloaded.'}
            {pending > 0
              ? ` ${pending} item${pending === 1 ? ' is' : 's are'} queued across all` +
                ' platforms.'
              : ' Add cookies and sources in Settings, then press Fetch now.'}
          </p>
          <p className="mt-2">
            The first few fetch cycles are always thin — that is the download lagging
            discovery, not an error.
          </p>
        </div>
      )}

      <div ref={sentinel} className="h-px" />
      {loading && <p className="py-6 text-center text-sm text-slate-500">Loading…</p>}
      {exhausted && items.length > 0 && (
        <p className="pt-6 text-center text-sm text-slate-600">That is everything.</p>
      )}

      <div className="flex flex-col items-center gap-2 px-3 py-6">
        <button
          type="button"
          onClick={() => void refresh()}
          disabled={refreshing}
          className={
            'rounded-full bg-sky-500/20 px-5 py-2 text-sm font-medium text-sky-200 ' +
            'ring-1 ring-sky-400/40 ring-inset disabled:opacity-50'
          }
        >
          {refreshing ? 'Refreshing…' : '↻ Refresh'}
        </button>
        {queued && (
          <p className="text-center text-[11px] text-slate-500">
            Fetching {queued.join(', ')} in the background. New items appear here once
            their media has downloaded — give it a few minutes, then refresh again.
          </p>
        )}
      </div>
    </div>
  );
}

function Chip({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={
        'shrink-0 rounded-full px-3 py-1.5 text-xs font-medium capitalize ' +
        'ring-1 ring-inset ' +
        (active
          ? 'bg-sky-500/20 text-sky-200 ring-sky-400/40'
          : 'text-slate-400 ring-ink-line')
      }
    >
      {children}
    </button>
  );
}
