import { useEffect, useRef, useState } from 'react';

import { api, mediaUrl } from '../api';
import { formatDuration } from '../format';
import type { Item } from '../types';

import { VideoPlayer } from './VideoPlayer';

const POLL_MS = 3000;
/** Long videos take minutes; give up telling the user about it after this. */
const POLL_LIMIT = 200;

interface Props {
  item: Item;
  autoplay: boolean;
  onSeen?: () => void;
}

/**
 * A video that was never prefetched: YouTube long-form is discovered with only
 * a poster, and the file is fetched when someone presses play. Pressing play
 * asks the worker for it and then waits — the player appears once the file is
 * on disk, because a half-written mp4 is not something to hand a <video>.
 */
export function DeferredVideo({ item, autoplay, onSeen }: Props) {
  const [state, setState] = useState(item.media_state);
  const [media, setMedia] = useState(item.media);
  const [error, setError] = useState<string | null>(item.media_error);
  const polls = useRef(0);

  const poster = media.find((file) => file.kind === 'photo');
  const video = media.find((file) => file.kind === 'video');
  const waiting = state === 'requested' || state === 'downloading';
  // Discovery records the length before anything is downloaded, so the cost of
  // pressing play is visible up front.
  const length = formatDuration(poster?.duration ?? null);

  useEffect(() => {
    if (!waiting) return;
    const timer = window.setInterval(async () => {
      if (polls.current++ > POLL_LIMIT) {
        setError('Still downloading. Leave it running and come back.');
        setState('deferred');
        return;
      }
      try {
        const fresh = await api.item(item.id);
        setMedia(fresh.media);
        setError(fresh.media_error);
        setState(fresh.media_state);
      } catch {
        // A blip while the worker holds the write lock; the next tick retries.
      }
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [waiting, item.id]);

  if (state === 'complete' && video) {
    return <VideoPlayer file={video} onSeen={onSeen} autoplay={autoplay} />;
  }

  const start = async () => {
    setError(null);
    polls.current = 0;
    setState('requested');
    try {
      const result = await api.requestDownload(item.id);
      setState(result.media_state);
    } catch {
      setError('Could not reach the server.');
      setState('deferred');
    }
  };

  return (
    <div className="relative bg-black">
      {poster ? (
        <img
          src={mediaUrl(poster.url)}
          alt={item.title ?? 'video'}
          loading="lazy"
          decoding="async"
          className="max-h-[70vh] w-full object-contain opacity-80"
          width={poster.width ?? undefined}
          height={poster.height ?? undefined}
        />
      ) : (
        <div className="aspect-video w-full" />
      )}

      <button
        type="button"
        onClick={() => void start()}
        disabled={waiting}
        aria-label={waiting ? 'Downloading' : 'Download and play'}
        className="absolute inset-0 flex flex-col items-center justify-center gap-2"
      >
        <span
          className={
            'flex h-14 w-14 items-center justify-center rounded-full ' +
            'bg-black/60 text-2xl text-white ring-1 ring-white/30'
          }
        >
          {waiting ? '⋯' : '▶'}
        </span>
        <span className="rounded-full bg-black/70 px-3 py-1 text-xs text-slate-200">
          {waiting ? 'Downloading…' : 'Play (downloads first)'}
        </span>
      </button>

      {length && (
        <span
          className={
            'pointer-events-none absolute bottom-2 right-2 rounded ' +
            'bg-black/75 px-1.5 py-0.5 text-xs font-medium tabular-nums text-white'
          }
        >
          {length}
        </span>
      )}

      {error && (
        <p className="bg-rose-500/10 px-3 py-2 text-xs text-rose-300">{error}</p>
      )}
    </div>
  );
}
