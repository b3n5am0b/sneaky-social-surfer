import { useEffect, useState } from 'react';

import { authRequired, getAutoplay, getToken, verifyToken } from './api';
import { Feed } from './screens/Feed';
import { Liked } from './screens/Liked';
import { Saved } from './screens/Saved';
import { Settings } from './screens/Settings';
import { Unlock } from './screens/Unlock';

type Tab = 'feed' | 'liked' | 'saved' | 'settings';

const TABS: { id: Tab; label: string; icon: string }[] = [
  { id: 'feed', label: 'Feed', icon: '▤' },
  { id: 'liked', label: 'Liked', icon: '♥' },
  { id: 'saved', label: 'Saved', icon: '🔖' },
  { id: 'settings', label: 'Settings', icon: '⚙' },
];

/**
 * Four screens and a tab bar, no router. The tree is kept deliberately shallow
 * so it can be wrapped in Capacitor later without a redesign.
 */
type Access = 'checking' | 'open' | 'locked';

export default function App() {
  const [tab, setTab] = useState<Tab>('feed');
  const [autoplay, setAutoplayState] = useState(getAutoplay());
  const [access, setAccess] = useState<Access>('checking');

  // Verify up front rather than letting the first screen discover a 401.
  useEffect(() => {
    void (async () => {
      const required = await authRequired().catch(() => true);
      if (!required) {
        setAccess('open');
        return;
      }
      const token = getToken();
      const ok = token ? await verifyToken(token).catch(() => false) : false;
      setAccess(ok ? 'open' : 'locked');
    })();
  }, []);

  /**
   * A 401 from anywhere means the server's token changed under us. Lock the
   * whole app: the screens unmount, so nothing keeps showing content it can no
   * longer refresh. The stored token is left alone so the field comes back
   * prefilled and the typo is visible.
   */
  const onAuthError = () => setAccess('locked');

  if (access === 'checking') {
    return <p className="p-6 text-center text-sm text-slate-500">Checking access…</p>;
  }
  if (access === 'locked') {
    return <Unlock onUnlocked={() => setAccess('open')} />;
  }

  return (
    <div className="mx-auto flex min-h-full max-w-xl flex-col">
      <main className="flex-1 pb-16">
        {tab === 'feed' && <Feed autoplay={autoplay} onAuthError={onAuthError} />}
        {tab === 'liked' && <Liked autoplay={autoplay} />}
        {tab === 'saved' && <Saved autoplay={autoplay} />}
        {tab === 'settings' && (
          <Settings onAutoplayChange={setAutoplayState} onAuthError={onAuthError} />
        )}
      </main>

      <nav
        className={
          'fixed inset-x-0 bottom-0 z-20 mx-auto flex max-w-xl border-t ' +
          'border-ink-line bg-ink/95 pb-[env(safe-area-inset-bottom)] ' +
          'backdrop-blur'
        }
      >
        {TABS.map((entry) => (
          <button
            key={entry.id}
            type="button"
            onClick={() => setTab(entry.id)}
            aria-current={tab === entry.id}
            className={
              'flex-1 py-3 text-xs ' +
              (tab === entry.id ? 'text-sky-300' : 'text-slate-500')
            }
          >
            <span className="block text-base leading-none">{entry.icon}</span>
            {entry.label}
          </button>
        ))}
      </nav>
    </div>
  );
}
