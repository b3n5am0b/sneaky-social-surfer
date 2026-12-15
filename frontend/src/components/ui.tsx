/**
 * The handful of chrome pieces Settings and Sources both draw with. Extracted
 * when Sources moved into its own pane -- two copies of a button that must look
 * identical is how two buttons stop looking identical.
 */

export const FIELD =
  'rounded-md bg-black/30 px-3 py-2 text-sm ring-1 ring-ink-line ring-inset';

export function Section({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section>
      <h2 className="mb-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">
        {title}
      </h2>
      {children}
    </section>
  );
}

export function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-md bg-black/20 px-3 py-2">
      <dt className="text-[11px] text-slate-500">{label}</dt>
      <dd className="text-slate-200">{value}</dd>
    </div>
  );
}

export function Button({
  children,
  onClick,
  disabled,
}: {
  children: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={
        'rounded-md bg-sky-500/15 px-3 py-2 text-sm text-sky-200 ring-1 ' +
        'ring-sky-400/30 ring-inset disabled:opacity-40'
      }
    >
      {children}
    </button>
  );
}
