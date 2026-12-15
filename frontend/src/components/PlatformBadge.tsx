const LABELS: Record<string, { label: string; className: string }> = {
  reddit: { label: 'Reddit', className: 'bg-orange-500/15 text-orange-300 ring-orange-500/30' },
  instagram: { label: 'Instagram', className: 'bg-pink-500/15 text-pink-300 ring-pink-500/30' },
  facebook: { label: 'Facebook', className: 'bg-blue-500/15 text-blue-300 ring-blue-500/30' },
  youtube: { label: 'YouTube', className: 'bg-red-500/15 text-red-300 ring-red-500/30' },
};

/** Every card says where it came from. That is the whole point of one feed. */
export function PlatformBadge({ platform }: { platform: string }) {
  const style = LABELS[platform] ?? {
    label: platform,
    className: 'bg-slate-500/15 text-slate-300 ring-slate-500/30',
  };
  return (
    <span
      className={
        'rounded-full px-2 py-0.5 text-[11px] font-medium ring-1 ring-inset ' +
        style.className
      }
    >
      {style.label}
    </span>
  );
}
