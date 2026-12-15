import { useCallback, useEffect, useMemo, useState } from 'react';

import { api, ApiError, CHECK_BATCH } from '../api';
import { Button, FIELD } from '../components/ui';
import { formatAgo } from '../format';
import type { PlatformSettings, Source, SourceCheckState } from '../types';

/**
 * Sources get their own pane because they are the one list in this app that
 * grows without bound: a few hundred creators per platform is an ordinary
 * amount to follow, and that does not fit under a heading next to the cookie
 * uploader. The list is therefore navigated rather than scrolled -- by
 * platform, then by search -- and the rows that need attention can be isolated
 * in one click.
 */

/** Rows added to the visible window each time. The full list stays in memory. */
const PAGE = 50;

const CHECK_BADGE: Record<SourceCheckState, { label: string; className: string }> = {
  ok: { label: '✓', className: 'text-emerald-400' },
  not_found: { label: '⚠ not found', className: 'text-rose-300' },
  unknown: { label: '? check failed', className: 'text-amber-300' },
};

/** A row nobody has looked at yet: added before this check existed, or seeded. */
const NEVER_CHECKED = { label: '? unchecked', className: 'text-slate-500' };

/**
 * "Needs attention" is everything not confirmed working, not just the known
 * failures. A row nobody has looked at is precisely the case this feature
 * exists for -- a handle added before the check existed sits there silently
 * contributing nothing, which is how kodekloud went unnoticed in the first
 * place. Unchecked rows resolve to 'ok' on their own at the next fetch run,
 * at no extra network cost, so this list empties itself.
 */
const needsAttention = (source: Source) => source.check_state !== 'ok';

interface Props {
  platforms: PlatformSettings[];
  onBack: () => void;
  onAuthError: () => void;
}

export function Sources({ platforms, onBack, onAuthError }: Props) {
  const [sources, setSources] = useState<Source[]>([]);
  const [platform, setPlatform] = useState<string>('all');
  const [query, setQuery] = useState('');
  const [flaggedOnly, setFlaggedOnly] = useState(false);
  const [visible, setVisible] = useState(PAGE);
  // Selection is separate from `enabled`: batch-checking a creator has nothing
  // to do with whether it is being fetched from.
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [progress, setProgress] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    // One request for every platform: counts per platform have to come from
    // somewhere, and filtering a few hundred rows in the browser is free.
    const data = await api.sources();
    setSources(data.sources);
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

  const toggleSelected = (id: number) =>
    setSelected((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  /**
   * Check every selected source, a chunk at a time.
   *
   * Chunked rather than fired as one request because the server paces probes
   * and caps the batch: a selection of 200 is 200 page fetches, and the only
   * honest way to run them is slowly, with the user watching it happen.
   */
  const checkSelected = async () => {
    const ids = [...selected];
    setBusy(true);
    setMessage(null);
    let done = 0;
    try {
      for (let at = 0; at < ids.length; at += CHECK_BATCH) {
        const chunk = ids.slice(at, at + CHECK_BATCH);
        setProgress(`Checking ${done + 1}-${done + chunk.length} of ${ids.length}…`);
        await api.checkSources(chunk);
        done += chunk.length;
        // Refresh as we go so flags appear while the rest are still running.
        await refresh();
      }
      setMessage(`Checked ${done} source${done === 1 ? '' : 's'} ✓`);
      setSelected(new Set());
    } catch (exc) {
      if (exc instanceof ApiError && exc.status === 401) onAuthError();
      setMessage(
        `Stopped after ${done} of ${ids.length}: ` +
          (exc instanceof Error ? exc.message : 'check failed.'),
      );
    } finally {
      setProgress(null);
      setBusy(false);
    }
  };

  const counts = useMemo(() => {
    const totals: Record<string, { all: number; flagged: number }> = {};
    for (const source of sources) {
      const bucket = (totals[source.platform] ??= { all: 0, flagged: 0 });
      bucket.all += 1;
      if (source.check_state === 'not_found') bucket.flagged += 1;
    }
    return totals;
  }, [sources]);

  const flaggedTotal = useMemo(
    () => sources.filter((source) => source.check_state === 'not_found').length,
    [sources],
  );

  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return sources.filter((source) => {
      if (platform !== 'all' && source.platform !== platform) return false;
      if (flaggedOnly && !needsAttention(source)) return false;
      if (!needle) return true;
      return (
        (source.target ?? '').toLowerCase().includes(needle) ||
        source.kind.toLowerCase().includes(needle)
      );
    });
  }, [sources, platform, flaggedOnly, query]);

  // A narrowed list should start at the top, not 200 rows down from the last one.
  useEffect(() => setVisible(PAGE), [platform, query, flaggedOnly]);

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
          Sources <span className="text-slate-500">({sources.length})</span>
        </h1>
      </div>

      {(progress ?? message) && (
        <p className="rounded-lg bg-sky-500/10 p-3 text-sm text-sky-200">
          {progress ?? message}
        </p>
      )}

      {flaggedTotal > 0 && !flaggedOnly && (
        <button
          type="button"
          onClick={() => setFlaggedOnly(true)}
          className={
            'w-full rounded-lg bg-rose-500/10 p-3 text-left text-sm text-rose-200 ' +
            'ring-1 ring-rose-500/30 ring-inset'
          }
        >
          {flaggedTotal} source{flaggedTotal === 1 ? '' : 's'} could not be found on
          the platform. Tap to review.
        </button>
      )}

      <AddSource platforms={platforms} onAdd={act} busy={busy} />

      <div className="-mx-3 flex gap-1 overflow-x-auto px-3 pb-1">
        <NavChip
          active={platform === 'all'}
          onClick={() => setPlatform('all')}
          label="all"
          count={sources.length}
          flagged={flaggedTotal}
        />
        {platforms.map((entry) => (
          <NavChip
            key={entry.platform}
            active={platform === entry.platform}
            onClick={() => setPlatform(entry.platform)}
            label={entry.platform}
            count={counts[entry.platform]?.all ?? 0}
            flagged={counts[entry.platform]?.flagged ?? 0}
          />
        ))}
      </div>

      <div className="flex gap-2">
        <input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Search handles and kinds"
          className={`min-w-0 flex-1 ${FIELD}`}
        />
        <button
          type="button"
          onClick={() => setFlaggedOnly(!flaggedOnly)}
          className={
            'shrink-0 rounded-md px-3 py-2 text-sm ring-1 ring-inset ' +
            (flaggedOnly
              ? 'bg-rose-500/15 text-rose-200 ring-rose-400/30'
              : 'bg-black/30 text-slate-400 ring-ink-line')
          }
        >
          ⚠ Needs attention
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-3 text-xs">
        <button
          type="button"
          onClick={() =>
            setSelected(new Set(shown.slice(0, visible).map((entry) => entry.id)))
          }
          className="text-sky-300"
        >
          Select shown ({Math.min(visible, shown.length)})
        </button>
        {selected.size > 0 && (
          <button
            type="button"
            onClick={() => setSelected(new Set())}
            className="text-slate-400"
          >
            Clear
          </button>
        )}
        <span className="flex-1" />
        {selected.size > 0 && (
          <Button onClick={() => void checkSelected()} disabled={busy}>
            Check {selected.size} selected
          </Button>
        )}
      </div>
      {selected.size > CHECK_BATCH && (
        <p className="text-xs text-slate-500">
          Checked in batches of {CHECK_BATCH}, paced on the server so a long run does
          not read as a scrape. Leave the pane open while it works.
        </p>
      )}

      <div className="space-y-1">
        {shown.slice(0, visible).map((source) => (
          <Row
            key={source.id}
            source={source}
            onAct={act}
            busy={busy}
            selected={selected.has(source.id)}
            onSelect={() => toggleSelected(source.id)}
          />
        ))}
        {shown.length === 0 && (
          <p className="py-6 text-center text-sm text-slate-500">
            {sources.length === 0
              ? 'No sources yet. Add a creator above.'
              : 'Nothing matches this filter.'}
          </p>
        )}
      </div>

      {shown.length > visible && (
        <Button onClick={() => setVisible(visible + PAGE)}>
          Show {Math.min(PAGE, shown.length - visible)} more of {shown.length}
        </Button>
      )}
    </div>
  );
}

function NavChip({
  active,
  onClick,
  label,
  count,
  flagged,
}: {
  active: boolean;
  onClick: () => void;
  label: string;
  count: number;
  flagged: number;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-current={active}
      className={
        'shrink-0 rounded-full px-3 py-1 text-xs ring-1 ring-inset ' +
        (active
          ? 'bg-sky-500/15 text-sky-200 ring-sky-400/30'
          : 'bg-black/30 text-slate-400 ring-ink-line')
      }
    >
      {label} <span className="text-slate-500">{count}</span>
      {flagged > 0 && <span className="ml-1 text-rose-300">⚠{flagged}</span>}
    </button>
  );
}

function Row({
  source,
  onAct,
  busy,
  selected,
  onSelect,
}: {
  source: Source;
  onAct: (label: string, work: () => Promise<unknown>) => Promise<void>;
  busy: boolean;
  selected: boolean;
  onSelect: () => void;
}) {
  const badge = source.check_state ? CHECK_BADGE[source.check_state] : NEVER_CHECKED;

  return (
    <div className="rounded-md bg-black/20 px-3 py-2 text-sm">
      <div className="flex items-center gap-2">
        <input
          type="checkbox"
          checked={selected}
          onChange={onSelect}
          aria-label={`Select ${source.target ?? source.kind}`}
        />
        <span className="shrink-0 rounded bg-black/40 px-1.5 py-0.5 text-[11px] text-slate-400">
          {source.kind}
        </span>
        <span className="min-w-0 flex-1 truncate text-slate-200">
          {source.target ?? <span className="text-slate-500">no target</span>}
        </span>
          <span className={`shrink-0 text-xs ${badge.className}`}>{badge.label}</span>
        <button
          type="button"
          disabled={busy}
          onClick={() =>
            void onAct('Source updated', () =>
              api.setSourceEnabled(source.id, !source.enabled),
            )
          }
          className={
            'shrink-0 rounded px-1.5 py-0.5 text-[11px] ring-1 ring-inset ' +
            (source.enabled
              ? 'bg-emerald-500/10 text-emerald-300 ring-emerald-500/30'
              : 'bg-black/40 text-slate-500 ring-ink-line')
          }
          title={source.enabled ? 'Being fetched from' : 'Paused'}
        >
          {source.enabled ? 'on' : 'off'}
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => void onAct('Checked', () => api.checkSource(source.id))}
          className="shrink-0 text-slate-500 hover:text-sky-300 disabled:opacity-40"
          aria-label="Check this source"
          title="Look this target up again"
        >
          ⟳
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => void onAct('Source removed', () => api.deleteSource(source.id))}
          className="shrink-0 text-slate-500 hover:text-rose-300 disabled:opacity-40"
          aria-label="Remove source"
        >
          ✕
        </button>
      </div>
      {source.check_state !== 'ok' && source.check_detail && (
        <p className="mt-1 pl-6 text-xs text-slate-500">
          {source.check_detail}
          {source.checked_at ? ` · ${formatAgo(source.checked_at)}` : ''}
        </p>
      )}
    </div>
  );
}

function AddSource({
  platforms,
  onAdd,
  busy,
}: {
  platforms: PlatformSettings[];
  onAdd: (label: string, work: () => Promise<unknown>) => Promise<void>;
  busy: boolean;
}) {
  const [platform, setPlatform] = useState('reddit');
  const [kind, setKind] = useState('subreddit');
  const [target, setTarget] = useState('');
  const [rejected, setRejected] = useState<string | null>(null);

  const kinds = platforms.find((entry) => entry.platform === platform)?.source_kinds ?? [];
  const needsTarget = kind !== 'home' && kind !== 'saved';

  const add = async (skipCheck: boolean) => {
    setRejected(null);
    try {
      await api.addSource(platform, kind, target.trim() || null, skipCheck);
      setTarget('');
      await onAdd('Source added', async () => undefined);
    } catch (exc) {
      // A 404 is the platform saying this target does not exist. It is the one
      // failure worth offering to override, so it is handled here rather than
      // going through onAdd's generic message.
      if (exc instanceof ApiError && exc.status === 404) {
        setRejected(exc.message);
        return;
      }
      await onAdd('Add source', async () => {
        throw exc;
      });
    }
  };

  return (
    <div className="rounded-lg bg-black/20 p-3">
      <div className="flex flex-wrap gap-2">
        <select
          value={platform}
          onChange={(event) => {
            setPlatform(event.target.value);
            const next = platforms.find((entry) => entry.platform === event.target.value);
            setKind(next?.source_kinds[0] ?? 'home');
            setRejected(null);
          }}
          className={FIELD}
        >
          {platforms.map((entry) => (
            <option key={entry.platform} value={entry.platform}>
              {entry.platform}
            </option>
          ))}
        </select>
        <select
          value={kind}
          onChange={(event) => {
            setKind(event.target.value);
            setRejected(null);
          }}
          className={FIELD}
        >
          {kinds.map((entry) => (
            <option key={entry} value={entry}>
              {entry}
            </option>
          ))}
        </select>
        <input
          value={target}
          onChange={(event) => {
            setTarget(event.target.value);
            setRejected(null);
          }}
          placeholder={needsTarget ? 'handle / subreddit / feed' : 'no target needed'}
          disabled={!needsTarget}
          className={`min-w-0 flex-1 disabled:opacity-40 ${FIELD}`}
        />
        <Button onClick={() => void add(false)} disabled={busy}>
          Add
        </Button>
      </div>

      {rejected && (
        <div className="mt-2 rounded-md bg-rose-500/10 p-2 text-xs text-rose-200">
          <p>{rejected}</p>
          <button
            type="button"
            onClick={() => void add(true)}
            className="mt-1 text-rose-300 underline"
          >
            Add it anyway
          </button>
        </div>
      )}
      <p className="mt-2 text-xs text-slate-500">
        A handle is looked up before it is stored, so a typo is caught here rather than
        quietly contributing nothing to every run.
      </p>
    </div>
  );
}
