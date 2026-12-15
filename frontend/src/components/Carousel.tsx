import { useRef, useState } from 'react';

import { mediaUrl } from '../api';
import type { MediaFile } from '../types';

import { VideoPlayer } from './VideoPlayer';

interface Props {
  media: MediaFile[];
  alt: string;
  onVideoSeen?: () => void;
  autoplay: boolean;
}

/** Albums and carousels: one horizontal swipe row, snapped, with a dot row.
 *
 * Swiping is the only affordance a phone needs, but with the scrollbar hidden
 * a pointer has nothing to grab, so the arrows and the dots are both real
 * controls rather than decoration.
 */
export function Carousel({ media, alt, onVideoSeen, autoplay }: Props) {
  const [index, setIndex] = useState(0);
  const row = useRef<HTMLDivElement | null>(null);

  const onScroll = (event: React.UIEvent<HTMLDivElement>) => {
    const node = event.currentTarget;
    const next = Math.round(node.scrollLeft / Math.max(1, node.clientWidth));
    if (next !== index) setIndex(next);
  };

  const goTo = (position: number) => {
    const node = row.current;
    if (!node) return;
    const clamped = Math.max(0, Math.min(media.length - 1, position));
    node.scrollTo({ left: clamped * node.clientWidth, behavior: 'smooth' });
    setIndex(clamped);
  };

  return (
    <div className="relative">
      <div
        ref={row}
        className="snap-row no-scrollbar flex w-full overflow-x-auto"
        onScroll={onScroll}
        aria-label={`${media.length} items`}
      >
        {media.map((file) => (
          <div key={file.id} className="w-full shrink-0">
            {file.kind === 'video' ? (
              <VideoPlayer file={file} onSeen={onVideoSeen} autoplay={autoplay} />
            ) : (
              <img
                src={mediaUrl(file.url)}
                alt={alt}
                loading="lazy"
                decoding="async"
                className="max-h-[70vh] w-full bg-black object-contain"
                width={file.width ?? undefined}
                height={file.height ?? undefined}
              />
            )}
          </div>
        ))}
      </div>

      {index > 0 && <Arrow side="left" onClick={() => goTo(index - 1)} />}
      {index < media.length - 1 && <Arrow side="right" onClick={() => goTo(index + 1)} />}

      <div
        className={
          'pointer-events-none absolute top-2 right-2 rounded-full bg-black/60 ' +
          'px-2 py-0.5 text-[11px] text-slate-200'
        }
      >
        {index + 1}/{media.length}
      </div>

      <div className="flex justify-center gap-1.5 py-2">
        {media.map((file, position) => (
          <button
            key={file.id}
            type="button"
            onClick={() => goTo(position)}
            aria-label={`Go to item ${position + 1}`}
            aria-current={position === index}
            className={`h-2.5 w-2.5 rounded-full ${
              position === index ? 'bg-sky-400' : 'bg-slate-600'
            }`}
          />
        ))}
      </div>
    </div>
  );
}

function Arrow({ side, onClick }: { side: 'left' | 'right'; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={side === 'left' ? 'Previous' : 'Next'}
      className={
        'absolute top-1/2 -translate-y-1/2 rounded-full bg-black/55 px-2.5 py-2 ' +
        'text-lg leading-none text-white hover:bg-black/75 ' +
        (side === 'left' ? 'left-2' : 'right-2')
      }
    >
      {side === 'left' ? '‹' : '›'}
    </button>
  );
}
