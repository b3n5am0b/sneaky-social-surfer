import { getToken } from '../api';
import { TokenField } from '../components/TokenField';

/** Shown whenever the server will not accept the token this browser holds. */
export function Unlock({ onUnlocked }: { onUnlocked: () => void }) {
  return (
    <div className="mx-auto max-w-sm px-4 py-16">
      <h1 className="text-lg font-semibold text-slate-100">Sneaky Social Surfer is locked</h1>
      <p className="mt-2 text-sm text-slate-400">
        The server is refusing the token this browser has. Enter the{' '}
        <code className="text-slate-300">AUTH_TOKEN</code> from the server's{' '}
        <code className="text-slate-300">.env</code>.
      </p>
      <div className="mt-4">
        <TokenField initial={getToken()} onSaved={onUnlocked} saveLabel="Unlock" autoFocus />
      </div>
      <p className="mt-4 text-xs text-slate-500">
        The token is checked before it is stored, so a wrong one leaves this screen up
        rather than half-logging you in.
      </p>
    </div>
  );
}
