import { useRef } from 'react';

import { mediaUrl } from '../api';
import type { MediaFile } from '../types';

/** A video counts as seen once it has been played to the end. */
const SEEN_FRACTION = 0.95;

interface Props {
  file: MediaFile;
  onSeen?: () => void;
  autoplay: boolean;
}

export function VideoPlayer({ file, onSeen, autoplay }: Props) {
  const fired = useRef(false);

  const fire = () => {
    if (fired.current) return;
    fired.current = true;
    onSeen?.();
  };

  /* Some files end a hair short of their reported duration, so 95% counts. */
  const onTimeUpdate = (event: React.SyntheticEvent<HTMLVideoElement>) => {
    const node = event.currentTarget;
    if (node.duration && node.currentTime >= node.duration * SEEN_FRACTION) fire();
  };

  return (
    <video
      className="max-h-[80vh] w-full bg-black"
      src={mediaUrl(file.url)}
      preload="metadata"
      controls
      playsInline
      autoPlay={autoplay}
      muted={autoplay}
      onEnded={fire}
      onTimeUpdate={onTimeUpdate}
      width={file.width ?? undefined}
      height={file.height ?? undefined}
    />
  );
}
