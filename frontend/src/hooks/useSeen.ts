import { useEffect, useRef } from 'react';

/**
 * "Seen" for a still image, an album or a text post.
 *
 * A photo has no equivalent of playing to the end, so the closest honest
 * substitute is used instead: the card must have been at least half visible for
 * at least a second, and then scrolled fully out of view. Nothing measures how
 * long it was looked at, and nothing is reported anywhere -- the only consumer
 * is the local "unseen only" filter.
 */
const VISIBLE_RATIO = 0.5;
const DWELL_MS = 1000;

export function useSeenOnScrollPast<T extends HTMLElement>(
  active: boolean,
  onSeen: () => void,
) {
  const ref = useRef<T | null>(null);
  const callback = useRef(onSeen);
  callback.current = onSeen;

  useEffect(() => {
    const element = ref.current;
    if (!active || !element) return;

    let qualified = false;
    let timer: number | null = null;
    const clear = () => {
      if (timer !== null) window.clearTimeout(timer);
      timer = null;
    };

    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.intersectionRatio >= VISIBLE_RATIO) {
            if (!qualified && timer === null) {
              timer = window.setTimeout(() => {
                qualified = true;
                timer = null;
              }, DWELL_MS);
            }
          } else {
            clear();
            if (qualified && entry.intersectionRatio === 0) {
              qualified = false;
              callback.current();
            }
          }
        }
      },
      { threshold: [0, VISIBLE_RATIO] },
    );

    observer.observe(element);
    return () => {
      observer.disconnect();
      clear();
    };
  }, [active]);

  return ref;
}
