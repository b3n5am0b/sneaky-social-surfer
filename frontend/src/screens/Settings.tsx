import { useCallback, useEffect, useState } from 'react';

import { api, ApiError, getAutoplay, getToken, setAutoplay } from '../api';
import { TokenField } from '../components/TokenField';
import { Button, Section, Stat } from '../components/ui';
import { formatAgo, formatBytes } from '../format';
import type { FetchRun, PlatformSettings, Preferences, Source, Stats } from '../types';

import { Platforms } from './Platforms';
import { Sources } from './Sources';

interface Props {
  onAutoplayChange: (on: boolean) => void;
  onAuthError: () => void;
}

export function Settings({ onAutoplayChange, onAuthError }: Props) {
  const [platforms, setPlatforms] = useState<PlatformSettings[]>([]);
  const [sources, setSources] = useState<Source[]>([]);
  const [stats, setStats] = useState<Stats | null>(null);
  const [prefs, setPrefs] = useState<Preferences | null>(null);
  const [runs, setRuns] = useState<FetchRun[]>([]);
  const [autoplay, setAutoplayValue] = useState(getAutoplay());
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Sources is a pane rather than a section: it is the one list here that grows
  // to hundreds of rows, and it needs its own navigation to stay usable.
  const [pane, setPane] = useState<'main' | 'sources' | 'platforms'>('main');

  const flaggedSources = sources.filter(
    (source) => source.check_state === 'not_found',
  ).length;
  const okPlatforms = platforms.filter(
    (platform) => platform.status === 'ok',
  ).length;

  const refresh = useCallback(async () => {
    const [platformData, sourceData, statsData, runData, prefData] = await Promise.all([
      api.platforms(),
      api.sources(),
      api.stats(),
      api.runs(),
      api.preferences(),
    ]);
    setPlatforms(platformData.platforms);
    setSources(sourceData.sources);
    setStats(statsData);
    setRuns(runData.runs);
    setPrefs(prefData);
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

  if (pane === 'sources') {
    return (
      <Sources
        platforms={platforms}
        onBack={() => void refresh().then(() => setPane('main'))}
        onAuthError={onAuthError}
      />
    );
  }
  if (pane === 'platforms') {
    return (
      <Platforms
        onBack={() => void refresh().then(() => setPane('main'))}
        onAuthError={onAuthError}
      />
    );
  }

  return (
    <div className="space-y-6 px-3 py-4 pb-10">
      {message && (
        <p className="rounded-lg bg-sky-500/10 p-3 text-sm text-sky-200">{message}</p>
      )}

      <Section title="Access">
        <label className="block text-xs text-slate-400" htmlFor="token">
          API token (only needed if AUTH_TOKEN is set on the server)
        </label>
        <div className="mt-1">
          <TokenField
            initial={getToken()}
            onSaved={() => void act('Token saved', async () => undefined)}
          />
        </div>
        <label className="mt-3 flex items-center gap-2 text-sm text-slate-300">
          <input
            type="checkbox"
            checked={autoplay}
            onChange={(event) => {
              setAutoplayValue(event.target.checked);
              setAutoplay(event.target.checked);
              onAutoplayChange(event.target.checked);
            }}
          />
          Autoplay video (off by default)
        </label>
      </Section>

      <Section title="Video quality">
        <p className="mb-3 text-xs text-slate-500">
          A ceiling, not a demand: a download takes the best rendition at or below this
          height, so an upload that does not publish this tier lands on the next one down.
        </p>
        <div className="space-y-1">
          {prefs?.quality_tiers.map((tier) => (
            <label
              key={tier.name}
              className="flex items-center gap-2 text-sm text-slate-300"
            >
              <input
                type="radio"
                name="video-quality"
                checked={prefs.video_quality === tier.name}
                disabled={busy}
                onChange={() =>
                  void act(`Quality: ${tier.name}`, () => api.setVideoQuality(tier.name))
                }
              />
              <span className="capitalize">{tier.name}</span>
              <span className="text-slate-500">{tier.height}p</span>
            </label>
          ))}
        </div>
        <p className="mt-2 text-xs text-slate-500">
          Applies to the next download. Anything already in the vault keeps the quality it
          was fetched at.
        </p>
      </Section>

      <Section title="Platforms">
        <p className="mb-3 text-xs text-slate-500">
          Cookie expiry is the single thing most likely to break this in daily use.
        </p>
        <button
          type="button"
          onClick={() => setPane('platforms')}
          className={
            'flex w-full items-center gap-3 rounded-md bg-black/20 px-3 py-3 ' +
            'text-left text-sm'
          }
        >
          <span className="flex-1 text-slate-200">
            Platforms &amp; cookies
            <span className="block text-xs text-slate-500">
              {okPlatforms} of {platforms.length} signed in
            </span>
          </span>
          {platforms.length - okPlatforms > 0 && (
            <span className="shrink-0 rounded-full bg-amber-500/15 px-2 py-0.5 text-xs text-amber-300">
              ⚠ {platforms.length - okPlatforms}
            </span>
          )}
          <span className="shrink-0 text-slate-500">›</span>
        </button>
      </Section>

      <Section title="Sources">
        <p className="mb-3 text-xs text-slate-500">
          Creator grids, subreddits and custom feeds paginate reliably where a personal
          home feed may return almost nothing.
        </p>
        <button
          type="button"
          onClick={() => setPane('sources')}
          className={
            'flex w-full items-center gap-3 rounded-md bg-black/20 px-3 py-3 ' +
            'text-left text-sm'
          }
        >
          <span className="flex-1 text-slate-200">
            Manage sources
            <span className="block text-xs text-slate-500">
              {sources.length} across {new Set(sources.map((s) => s.platform)).size}{' '}
              platform{new Set(sources.map((s) => s.platform)).size === 1 ? '' : 's'}
            </span>
          </span>
          {flaggedSources > 0 && (
            <span className="shrink-0 rounded-full bg-rose-500/15 px-2 py-0.5 text-xs text-rose-300">
              ⚠ {flaggedSources}
            </span>
          )}
          <span className="shrink-0 text-slate-500">›</span>
        </button>
      </Section>

      <Section title="Vault">
        {stats && (
          <dl className="grid grid-cols-2 gap-2 text-sm">
            <Stat label="In the feed" value={String(stats.items_by_state.complete ?? 0)} />
            <Stat label="Waiting" value={String(stats.items_by_state.pending ?? 0)} />
            <Stat label="Failed" value={String(stats.items_by_state.failed ?? 0)} />
            <Stat label="Liked" value={String(stats.liked)} />
            <Stat
              label="Vault size"
              value={`${formatBytes(stats.vault_bytes)} / ${formatBytes(
                stats.vault_cap_bytes,
              )}`}
            />
            <Stat label="Media files" value={String(stats.media_files)} />
          </dl>
        )}
        <div className="mt-3 flex gap-2">
          <Button onClick={() => act('Fetch queued', () => api.runFetch())} disabled={busy}>
            Fetch now
          </Button>
          <Button onClick={() => act('Refreshed', refresh)} disabled={busy}>
            Refresh
          </Button>
        </div>
        {stats && !stats.fetch_enabled && (
          <p className="mt-2 text-xs text-amber-300">
            FETCH_ENABLED is false: no scheduled runs. Fetch now still works.
          </p>
        )}
      </Section>

      <Section title="Recent runs">
        <div className="space-y-1 text-xs">
          {runs.map((run) => (
            <div key={run.id} className="flex items-baseline gap-2 text-slate-400">
              <span className="w-20 shrink-0 text-slate-300">{run.platform}</span>
              <span className="w-24 shrink-0">{run.status}</span>
              <span className="w-24 shrink-0">{formatAgo(run.started_at)}</span>
              <span className="min-w-0 flex-1 truncate">
                {run.error ?? `${run.items_stored} new of ${run.items_found}`}
              </span>
            </div>
          ))}
          {runs.length === 0 && <p className="text-slate-500">No runs yet.</p>}
        </div>
      </Section>
    </div>
  );
}

