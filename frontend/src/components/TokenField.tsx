import { useState } from 'react';

import { setToken, verifyToken } from '../api';

interface Props {
  initial: string;
  onSaved: (token: string) => void;
  saveLabel?: string;
  autoFocus?: boolean;
}

/**
 * The API token input: reveal toggle, and the token is checked against the
 * server before it is stored. Storing an unverified token is what locks the
 * app out of its own data.
 */
export function TokenField({ initial, onSaved, saveLabel = 'Save', autoFocus }: Props) {
  const [value, setValue] = useState(initial);
  const [shown, setShown] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const candidate = value.trim();
      if (!(await verifyToken(candidate))) {
        setError('The server rejected that token. Nothing was saved.');
        return;
      }
      setToken(candidate);
      onSaved(candidate);
    } catch {
      setError('Could not reach the server to check the token.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <div className="flex gap-2">
        <div className="relative min-w-0 flex-1">
          <input
            id="token"
            type={shown ? 'text' : 'password'}
            value={value}
            autoFocus={autoFocus}
            autoComplete="off"
            spellCheck={false}
            onChange={(event) => setValue(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') void save();
            }}
            placeholder="AUTH_TOKEN"
            className={
              'w-full rounded-md bg-black/30 py-2 pr-10 pl-3 text-sm ' +
              'ring-1 ring-ink-line ring-inset'
            }
          />
          <button
            type="button"
            onClick={() => setShown(!shown)}
            aria-label={shown ? 'Hide token' : 'Show token'}
            aria-pressed={shown}
            className={
              'absolute inset-y-0 right-0 flex w-10 items-center justify-center ' +
              'text-slate-400 hover:text-slate-200'
            }
          >
            <EyeIcon off={shown} />
          </button>
        </div>
        <button
          type="button"
          onClick={() => void save()}
          disabled={busy}
          className={
            'shrink-0 rounded-md bg-sky-500/20 px-3 py-2 text-sm text-sky-200 ' +
            'ring-1 ring-sky-400/40 ring-inset disabled:opacity-50'
          }
        >
          {busy ? 'Checking…' : saveLabel}
        </button>
      </div>
      {error && <p className="mt-2 text-sm text-rose-300">{error}</p>}
    </div>
  );
}

function EyeIcon({ off }: { off: boolean }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      className="h-4 w-4"
      aria-hidden="true"
    >
      <path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7Z" />
      <circle cx="12" cy="12" r="3" />
      {off && <path d="M3 3 21 21" />}
    </svg>
  );
}
