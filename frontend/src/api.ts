import type {
  FeedPage,
  FetchRun,
  Item,
  PlatformSettings,
  Preferences,
  Source,
  Stats,
} from './types';

/** Must not exceed the server's MAX_BATCH_CHECK, which rejects a longer list. */
export const CHECK_BATCH = 10;

const TOKEN_KEY = 'sneaky-social-surfer.token';
const AUTOPLAY_KEY = 'sneaky-social-surfer.autoplay';

/**
 * The app was called ReelVault. Carry anything stored under the old keys over
 * rather than silently logging out a browser that was already signed in -- on
 * a phone that reads as "the app is broken again", not "it was renamed".
 */
const LEGACY_KEYS: [string, string][] = [
  ['reelvault.token', TOKEN_KEY],
  ['reelvault.autoplay', AUTOPLAY_KEY],
];

for (const [legacy, current] of LEGACY_KEYS) {
  const value = localStorage.getItem(legacy);
  if (value !== null && localStorage.getItem(current) === null) {
    localStorage.setItem(current, value);
  }
  localStorage.removeItem(legacy);
}

export const getToken = (): string => localStorage.getItem(TOKEN_KEY) ?? '';

export const setToken = (token: string): void => {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
};

/** Autoplay is off by default, and stays a local preference. */
export const getAutoplay = (): boolean => localStorage.getItem(AUTOPLAY_KEY) === 'true';

export const setAutoplay = (on: boolean): void => {
  localStorage.setItem(AUTOPLAY_KEY, on ? 'true' : 'false');
};

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

const authHeaders = (): Record<string, string> => {
  const token = getToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
};

/**
 * A <video src> cannot send an Authorization header, so media URLs carry the
 * token as a query parameter instead. Same single-user token either way.
 */
export const mediaUrl = (url: string): string => {
  const token = getToken();
  return token ? `${url}?token=${encodeURIComponent(token)}` : url;
};

/**
 * Does the server want a token at all, and is this one accepted?
 *
 * Both are asked before anything is stored: a token that only gets tested by
 * the next real request leaves the app holding a credential it cannot use.
 */
export const authRequired = async (): Promise<boolean> => {
  const response = await fetch('/api/health');
  if (!response.ok) return true;
  const body = (await response.json()) as { auth_required?: boolean };
  return body.auth_required !== false;
};

export const verifyToken = async (candidate: string): Promise<boolean> => {
  const response = await fetch('/api/auth', {
    headers: candidate ? { Authorization: `Bearer ${candidate}` } : {},
  });
  return response.ok;
};

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { ...authHeaders(), ...(init.headers ?? {}) },
  });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      // Not JSON; the status line is the best we have.
    }
    throw new ApiError(response.status, detail);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

const postJson = <T>(path: string, body?: unknown): Promise<T> =>
  request<T>(path, {
    method: 'POST',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });

export const api = {
  feed: (params: {
    cursor?: string | null;
    platform?: string | null;
    /** The feed is unseen by default; this asks for the rewatch pile instead. */
    seen?: boolean;
  }): Promise<FeedPage> => {
    const query = new URLSearchParams();
    if (params.cursor) query.set('cursor', params.cursor);
    if (params.platform) query.set('platform', params.platform);
    if (params.seen) query.set('seen', 'true');
    return request<FeedPage>(`/api/feed?${query.toString()}`);
  },

  liked: (): Promise<{ items: Item[] }> => request('/api/liked'),

  item: (id: string): Promise<Item> => request(`/api/items/${encodeURIComponent(id)}`),

  markSeen: (id: string): Promise<unknown> =>
    postJson(`/api/items/${encodeURIComponent(id)}/seen`),

  like: (id: string): Promise<unknown> => postJson(`/api/items/${encodeURIComponent(id)}/like`),

  unlike: (id: string): Promise<unknown> =>
    request(`/api/items/${encodeURIComponent(id)}/like`, { method: 'DELETE' }),

  requestDownload: (id: string): Promise<{ id: string; media_state: string }> =>
    postJson(`/api/items/${encodeURIComponent(id)}/download`),

  hide: (id: string): Promise<unknown> => postJson(`/api/items/${encodeURIComponent(id)}/hide`),

  platforms: (): Promise<{ platforms: PlatformSettings[] }> =>
    request('/api/settings/platforms'),

  putCookies: (platform: string, text: string): Promise<unknown> =>
    request(`/api/settings/platforms/${platform}/cookies`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    }),

  uploadCookies: (files: FileList | File[]): Promise<unknown> => {
    const form = new FormData();
    for (const file of Array.from(files)) form.append('files', file);
    return request('/api/settings/cookies/upload', { method: 'POST', body: form });
  },

  checkPlatform: (platform: string): Promise<unknown> =>
    postJson(`/api/settings/platforms/${platform}/check`),

  setPlatformEnabled: (platform: string, enabled: boolean): Promise<unknown> =>
    request(`/api/settings/platforms/${platform}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    }),

  resetBreaker: (platform: string): Promise<unknown> =>
    postJson(`/api/settings/platforms/${platform}/breaker/reset`),

  preferences: (): Promise<Preferences> => request('/api/settings/preferences'),

  setVideoQuality: (quality: string): Promise<Preferences> =>
    request('/api/settings/preferences', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ video_quality: quality }),
    }),

  sources: (platform?: string | null): Promise<{ sources: Source[] }> =>
    request(`/api/settings/sources${platform ? `?platform=${platform}` : ''}`),

  /**
   * Rejects with a 404 when the platform says the target does not exist. Pass
   * skipCheck to store it regardless -- an account that exists but has posted
   * nothing yet looks identical to one that is not there.
   */
  addSource: (
    platform: string,
    kind: string,
    target: string | null,
    skipCheck = false,
  ): Promise<Source> =>
    postJson('/api/settings/sources', {
      platform,
      kind,
      target,
      skip_check: skipCheck,
    }),

  checkSource: (id: number): Promise<Source> =>
    postJson(`/api/settings/sources/${id}/check`),

  /**
   * Re-check several sources. The server caps the batch and paces the probes,
   * so send long selections in chunks of CHECK_BATCH rather than all at once.
   */
  checkSources: (
    ids: number[],
  ): Promise<{ results: Source[]; missing: number[]; max_per_call: number }> =>
    postJson('/api/settings/sources/check', { ids }),

  setSourceEnabled: (id: number, enabled: boolean): Promise<unknown> =>
    request(`/api/settings/sources/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    }),

  deleteSource: (id: number): Promise<unknown> =>
    request(`/api/settings/sources/${id}`, { method: 'DELETE' }),

  saved: (params: { cursor?: string | null; q?: string | null }): Promise<FeedPage> => {
    const query = new URLSearchParams();
    if (params.cursor) query.set('cursor', params.cursor);
    if (params.q) query.set('q', params.q);
    return request<FeedPage>(`/api/saved?${query.toString()}`);
  },

  runFetch: (platform?: string): Promise<{ queued: number[]; platforms: string[] }> =>
    postJson('/api/fetch/run', { platform: platform ?? null }),

  runs: (): Promise<{ runs: FetchRun[] }> => request('/api/fetch/runs'),

  stats: (): Promise<Stats> => request('/api/stats'),
};
