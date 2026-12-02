import { cn } from "@/lib/utils";

/**
 * Stagehand mark: three nodes routed through a central junction, one path lit.
 * An orchestration graph, not a theatre motif. Pure SVG, gradient via <defs>.
 */
export function LogoMark({ className, animated = false }: { className?: string; animated?: boolean }) {
  return (
    <svg viewBox="0 0 32 32" className={cn("size-7", className)} aria-hidden="true">
      <defs>
        <linearGradient id="sh-mark" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#a78bfa" />
          <stop offset="0.55" stopColor="#6366f1" />
          <stop offset="1" stopColor="#22d3ee" />
        </linearGradient>
      </defs>
      <rect x="0.5" y="0.5" width="31" height="31" rx="8" fill="#111114" stroke="url(#sh-mark)" strokeOpacity="0.55" />
      <path d="M8 10.5 L16 16 L8 21.5" fill="none" stroke="#3f3f46" strokeWidth="1.6" strokeLinecap="round" />
      <path d="M16 16 L24 16" fill="none" stroke="url(#sh-mark)" strokeWidth="1.8" strokeLinecap="round"
            strokeDasharray={animated ? "3 3" : undefined} className={animated ? "animate-dash-flow" : undefined} />
      <path d="M8 10.5 L16 16" fill="none" stroke="url(#sh-mark)" strokeWidth="1.8" strokeLinecap="round" />
      <circle cx="8" cy="10.5" r="2.4" fill="#a78bfa" />
      <circle cx="8" cy="21.5" r="2.4" fill="#27272a" stroke="#3f3f46" />
      <circle cx="16" cy="16" r="3" fill="#0b0b0e" stroke="url(#sh-mark)" strokeWidth="1.6" />
      <circle cx="24" cy="16" r="2.4" fill="#22d3ee" />
    </svg>
  );
}

export function Logo({ className, compact = false }: { className?: string; compact?: boolean }) {
  return (
    <span className={cn("inline-flex items-center gap-2.5", className)}>
      <LogoMark />
      {!compact && <span className="text-md font-semibold tracking-tight">Stagehand</span>}
    </span>
  );
}
