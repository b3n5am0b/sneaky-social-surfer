import { useCallback, useEffect, useState } from 'react';

import { api, ApiError } from '../api';
import { Button, FIELD } from '../components/ui';
import { formatAgo } from '../format';
import type { PlatformSettings } from '../types';

/**
 * Platforms and their cookies, in their own pane for the same reason Sources
 * got one: each platform card carries a status, a breaker, a paste box and two
 * buttons, and four of them stacked under a heading pushed everything else in
 * Settings below the fold.
 */

const STATE_STYLES: Record<string, string> = {
  ok: 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30',
  expired: 'bg-amber-500/15 text-amber-300 ring-amber-500/30',
  rate_limited: 'bg-orange-500/15 text-orange-300 ring-orange-500/30',
  challenge: 'bg-rose-500/15 text-rose-300 ring-rose-500/30',
  error: 'bg-rose-500/15 text-rose-300 ring-rose-500/30',
  unknown: 'bg-slate-500/15 text-slate-300 ring-slate-500/30',
};

const STATE_LABELS: Record<string, string> = {
  ok: 'OK',
  expired: 'Cookies expired',
  rate_limited: 'Rate limited',
  challenge: 'Checkpoint',
  error: 'Error',
  unknown: 'Not checked',
};

interface Props {
  onBack: () => void;
  onAuthError: () => void;
}

export function Platforms({ onBack, onAuthError }: Props) {
  const [platforms, setPlatforms] = useState<PlatformSettings[]>([]);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    const data = await api.platforms();
    setPlatforms(data.platforms);
  }, []);

  useEffect(() => {
    refresh().catch((exc: Error) => {
      if (exc instanceof ApiError && exc.status === 401) onAuthError();
      setMessage(exc.message);
    });
  }, [refresh, onAuthError]);

  const act = async (label: string, work: () => Promise<unknown>) => {
    setBusy(true);
    setMessage(null);
    try {
      await work();
      await refresh();
      setMessage(`${label} ✓`);
    } catch (exc) {
      if (exc instanceof ApiError && exc.status === 401) onAuthError();
      setMessage(exc instanceof Error ? exc.message : `${label} failed.`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4 px-3 py-4 pb-10">
      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={onBack}
          className="text-sm text-sky-300"
          aria-label="Back to settings"
        >
          ← Settings
        </button>
        <h1 className="flex-1 text-sm font-semibold text-slate-200">
          Platforms &amp; cookies
        </h1>
      </div>

      {message && (
        <p className="rounded-lg bg-sky-500/10 p-3 text-sm text-sky-200">{message}</p>
      )}

      <p className="text-xs text-slate-500">
        Cookie expiry is the single thing most likely to break this in daily use, so it
        is shown here rather than buried in worker logs.
      </p>

      <div className="space-y-4">
        {platforms.map((platform) => (
          <PlatformCard
            key={platform.platform}
            platform={platform}
            busy={busy}
            onSaveCookies={(text) =>
              act(`${platform.platform} cookies saved`, () =>
                api.putCookies(platform.platform, text),
              )
            }
            onCheck={() =>
              act(`${platform.platform} checked`, () =>
                api.checkPlatform(platform.platform),
              )
            }
            onToggle={(enabled) =>
              act(`${platform.platform} ${enabled ? 'enabled' : 'disabled'}`, () =>
                api.setPlatformEnabled(platform.platform, enabled),
              )
            }
            onResetBreaker={() =>
              act('Breaker cleared', () => api.resetBreaker(platform.platform))
            }
          />
        ))}
      </div>

      <div className="rounded-lg border border-dashed border-ink-line p-3">
        <p className="text-sm font-medium text-slate-200">Combined upload</p>
        <p className="mt-1 text-xs text-slate-500">
          Drop one or more cookies.txt exports here. Entries are split by domain and
          routed to the right platform.
        </p>
        <input
          type="file"
          multiple
          accept=".txt,text/plain"
          className="mt-2 w-full text-xs text-slate-400"
          onChange={(event) => {
            const files = event.target.files;
            if (files && files.length > 0) {
              void act('Cookies uploaded', () => api.uploadCookies(files));
            }
          }}
        />
      </div>
    </div>
  );
}

function PlatformCard({
  platform,
  busy,
  onSaveCookies,
  onCheck,
  onToggle,
  onResetBreaker,
}: {
  platform: PlatformSettings;
  busy: boolean;
  onSaveCookies: (text: string) => void;
  onCheck: () => void;
  onToggle: (enabled: boolean) => void;
  onResetBreaker: () => void;
}) {
  const [paste, setPaste] = useState('');
  const state = platform.status;

  return (
    <div className="rounded-lg border border-ink-line p-3">
      <div className="flex items-center gap-2">
        <span className="flex-1 text-sm font-medium text-slate-100 capitalize">
          {platform.platform}
        </span>
        <span
          className={
            'rounded-full px-2 py-0.5 text-[11px] ring-1 ring-inset ' +
            (STATE_STYLES[state] ?? STATE_STYLES.unknown)
          }
        >
          {STATE_LABELS[state] ?? state}
        </span>
        <input
          type="checkbox"
          checked={platform.enabled}
          onChange={(event) => onToggle(event.target.checked)}
          aria-label={`Enable ${platform.platform}`}
        />
      </div>

      <p className="mt-1 text-xs text-slate-400">
        {platform.status_detail ?? 'No check has run yet.'}
      </p>
      <p className="mt-1 text-[11px] text-slate-500">
        {platform.cookies.present
          ? `${platform.cookies.cookie_count} cookies stored, updated ${formatAgo(
              platform.cookies.updated_at,
            )}`
          : 'No cookies stored'}
        {' · checked '}
        {formatAgo(platform.last_checked_at)}
        {' · every '}
        {platform.interval_min}m / {platform.items_per_run} items
      </p>

      {platform.breaker.open && (
        <div className="mt-2 rounded-md bg-rose-500/10 p-2 text-[11px] text-rose-200">
          Circuit breaker open: {platform.breaker.last_reason}
          <button type="button" onClick={onResetBreaker} className="ml-2 underline">
            clear
          </button>
        </div>
      )}

      <textarea
        value={paste}
        onChange={(event) => setPaste(event.target.value)}
        placeholder={`Paste a Netscape cookies.txt export for ${platform.platform}`}
        rows={3}
        className={`mt-2 w-full p-2 font-mono text-[11px] ${FIELD}`}
      />
      <div className="mt-2 flex gap-2">
        <Button
          disabled={busy || paste.trim().length === 0}
          onClick={() => {
            onSaveCookies(paste);
            setPaste('');
          }}
        >
          Save cookies
        </Button>
        <Button disabled={busy} onClick={onCheck}>
          Check now
        </Button>
      </div>
    </div>
  );
}
