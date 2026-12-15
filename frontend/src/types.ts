export type Platform = 'reddit' | 'instagram' | 'facebook';

export type ItemType = 'reel' | 'video' | 'photo' | 'album' | 'link' | 'text';

export type AccountState =
  | 'ok'
  | 'expired'
  | 'rate_limited'
  | 'challenge'
  | 'error'
  | 'unknown';

export interface MediaFile {
  id: number;
  kind: 'video' | 'photo';
  url: string;
  mime: string;
  bytes: number;
  width: number | null;
  height: number | null;
  duration: number | null;
  position: number;
}

export interface Item {
  id: string;
  platform: Platform;
  type: ItemType;
  permalink: string;
  author: { name: string | null; handle: string | null; url: string | null };
  title: string | null;
  text: string | null;
  created_at: number | null;
  discovered_at: number;
  source_label: string | null;
  like_count: number | null;
  comment_count: number | null;
  sponsored: boolean;
  media: MediaFile[];
  /** 'complete' means the media is on disk. Anything else is a poster. */
  media_state: string;
  media_error: string | null;
  seen_at: number | null;
  liked_at: number | null;
  links?: string[];
}

export interface FeedPage {
  items: Item[];
  next_cursor: string | null;
}

export interface BreakerState {
  platform: string;
  failures: number;
  open: boolean;
  open_until: number | null;
  next_attempt_at: number | null;
  blocked_for: number | null;
  last_reason: string | null;
}

export interface PlatformSettings {
  platform: Platform;
  enabled: boolean;
  status: AccountState;
  status_detail: string | null;
  username: string | null;
  last_checked_at: number | null;
  last_fetch_at: number | null;
  cookies: { present: boolean; cookie_count: number; updated_at: number | null };
  breaker: BreakerState;
  interval_min: number;
  items_per_run: number;
  source_kinds: string[];
}

/**
 * Whether a source's target resolved last time anyone looked. 'unknown' is not
 * a soft 'not_found': it means the lookup itself could not happen -- expired
 * cookies, a 429 -- and says nothing about whether the handle is right.
 */
export type SourceCheckState = 'ok' | 'not_found' | 'unknown';

export interface Source {
  id: number;
  platform: Platform;
  kind: string;
  target: string | null;
  enabled: boolean;
  has_cursor: boolean;
  /** null when nobody has looked yet, e.g. a source seeded at install. */
  check_state: SourceCheckState | null;
  check_detail: string | null;
  checked_at: number | null;
}

export interface FetchRun {
  id: number;
  platform: string;
  source_id: number | null;
  started_at: number;
  finished_at: number | null;
  status: string;
  items_found: number;
  items_stored: number;
  error: string | null;
}

export interface QualityTier {
  name: string;
  /** Height cap in pixels. A ceiling, not a demand -- see config.py. */
  height: number;
}

/**
 * Preferences stored server-side rather than in localStorage: the worker does
 * the downloading, and it is a different process on a different machine as far
 * as the browser is concerned.
 */
export interface Preferences {
  video_quality: string;
  quality_tiers: QualityTier[];
}

export interface Stats {
  items_by_state: Record<string, number>;
  feed_items_by_platform: Record<string, number>;
  items_total: number;
  media_files: number;
  vault_bytes: number;
  vault_cap_bytes: number;
  liked: number;
  seen: number;
  fetch_enabled: boolean;
  drop_sponsored: boolean;
  ytdlp_available: boolean;
  platforms: Record<
    string,
    { status: string; last_fetch_at: number | null; breaker_open: boolean }
  >;
}
