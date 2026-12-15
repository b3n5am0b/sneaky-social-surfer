import { useState } from 'react';

import { mediaUrl } from '../api';
import { formatAgo, formatDuration } from '../format';
import { useSeenOnScrollPast } from '../hooks/useSeen';
import type { Item } from '../types';

import { Carousel } from './Carousel';
import { DeferredVideo } from './DeferredVideo';
import { PlatformBadge } from './PlatformBadge';
import { VideoPlayer } from './VideoPlayer';

interface Props {
  item: Item;
  autoplay: boolean;
  onSeen: (id: string) => void;
  onToggleLike: (item: Item) => void;
  onHide: (id: string) => void;
}

export function FeedCard({ item, autoplay, onSeen, onToggleLike, onHide }: Props) {
  const [expanded, setExpanded] = useState(false);
  // Media that is not on disk yet: a poster and a play button, not a player.
  const deferred = item.media_state !== 'complete';
  const hasVideo = deferred || item.media.some((file) => file.kind === 'video');
  const liked = item.liked_at !== null;

  // Video items report "seen" from the player; everything else from scrolling.
  const ref = useSeenOnScrollPast<HTMLElement>(!hasVideo && item.seen_at === null, () =>
    onSeen(item.id),
  );

  const markSeen = () => {
    if (item.seen_at === null) onSeen(item.id);
  };

  const text = item.text ?? '';
  const clipped = text.length > 220 && !expanded;
  const duration = formatDuration(item.media[0]?.duration ?? null);

  return (
    <article
      ref={ref}
      className="border-b border-ink-line bg-ink-soft pb-2"
      data-item-id={item.id}
    >
      <header className="flex items-center gap-2 px-3 py-2.5">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <PlatformBadge platform={item.platform} />
            <span className="truncate text-sm font-medium text-slate-100">
              {item.author.name ?? 'unknown'}
            </span>
          </div>
          <div className="mt-0.5 flex items-center gap-2 text-[11px] text-slate-400">
            <time dateTime={new Date((item.created_at ?? 0) * 1000).toISOString()}>
              {formatAgo(item.created_at ?? item.discovered_at)}
            </time>
            {item.source_label && <span className="truncate">· {item.source_label}</span>}
            {item.seen_at !== null && <span>· seen</span>}
          </div>
        </div>
        <button
          type="button"
          onClick={() => onHide(item.id)}
          aria-label="Hide this item"
          className="shrink-0 rounded-md px-2 py-1 text-slate-500 hover:bg-white/5"
        >
          ✕
        </button>
      </header>

      {item.title && (
        <h2 className="px-3 pb-2 text-[15px] leading-snug font-semibold text-slate-100">
          {item.title}
        </h2>
      )}

      {deferred ? (
        <DeferredVideo item={item} autoplay={autoplay} onSeen={markSeen} />
      ) : item.media.length > 1 ? (
        <Carousel
          media={item.media}
          alt={item.title ?? item.text ?? 'media'}
          onVideoSeen={markSeen}
          autoplay={autoplay}
        />
      ) : item.media.length === 1 ? (
        item.media[0].kind === 'video' ? (
          <VideoPlayer file={item.media[0]} onSeen={markSeen} autoplay={autoplay} />
        ) : (
          <img
            src={mediaUrl(item.media[0].url)}
            alt={item.title ?? item.text ?? 'photo'}
            loading="lazy"
            decoding="async"
            className="max-h-[70vh] w-full bg-black object-contain"
            width={item.media[0].width ?? undefined}
            height={item.media[0].height ?? undefined}
          />
        )
      ) : null}

      {text && (
        <p className="px-3 pt-2 text-sm leading-relaxed whitespace-pre-wrap text-slate-300">
          {clipped ? `${text.slice(0, 220)}…` : text}
          {text.length > 220 && (
            <button
              type="button"
              onClick={() => setExpanded(!expanded)}
              className="ml-1 text-sky-400"
            >
              {expanded ? 'less' : 'more'}
            </button>
          )}
        </p>
      )}

      <footer className="flex items-center gap-3 px-3 pt-2.5 text-sm">
        <button
          type="button"
          onClick={() => onToggleLike(item)}
          aria-pressed={liked}
          className={`rounded-full px-3 py-1.5 ring-1 ring-inset ${
            liked
              ? 'bg-rose-500/15 text-rose-300 ring-rose-500/40'
              : 'text-slate-300 ring-ink-line hover:bg-white/5'
          }`}
        >
          {liked ? '♥ Liked' : '♡ Like'}
        </button>
        <a
          href={item.permalink}
          target="_blank"
          rel="noreferrer noopener"
          className={
            'rounded-full px-3 py-1.5 text-slate-300 ring-1 ring-ink-line ' +
            'ring-inset hover:bg-white/5'
          }
        >
          Open original ↗
        </a>
        <span className="ml-auto text-[11px] text-slate-500">
          {duration || item.type}
        </span>
      </footer>
    </article>
  );
}
