import { useId, useRef, type ReactNode } from "react";

import { cn } from "@/lib/utils";

export interface TabDef { id: string; label: ReactNode; count?: number }

/** WAI-ARIA tabs: arrows/Home/End move between tabs (automatic activation). */
/**
 * Pass `idBase` when the page renders the matching panels with
 * `tabPanelProps(idBase, id)`; only then do tabs point at them (aria-controls
 * must reference an element that exists).
 */
export function Tabs({ tabs, value, onChange, className, label, idBase }: {
  tabs: TabDef[]; value: string; onChange: (id: string) => void; className?: string; label: string; idBase?: string;
}) {
  const generated = useId();
  const base = idBase ?? generated;
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const idx = tabs.findIndex((t) => t.id === value);
  const go = (i: number) => {
    const n = (i + tabs.length) % tabs.length;
    onChange(tabs[n].id);
    refs.current[n]?.focus();
  };
  return (
    <div role="tablist" aria-label={label} className={cn("flex items-center gap-1 overflow-x-auto border-b border-border", className)}>
      {tabs.map((t, i) => (
        <button
          key={t.id}
          ref={(el) => { refs.current[i] = el; }}
          role="tab"
          id={`${base}-${t.id}`}
          aria-selected={t.id === value}
          aria-controls={idBase ? `${base}-${t.id}-panel` : undefined}
          tabIndex={t.id === value ? 0 : -1}
          onClick={() => onChange(t.id)}
          onKeyDown={(e) => {
            if (e.key === "ArrowRight") { e.preventDefault(); go(idx + 1); }
            else if (e.key === "ArrowLeft") { e.preventDefault(); go(idx - 1); }
            else if (e.key === "Home") { e.preventDefault(); go(0); }
            else if (e.key === "End") { e.preventDefault(); go(tabs.length - 1); }
          }}
          className={cn(
            "relative -mb-px inline-flex items-center gap-1.5 px-3 py-2 text-sm transition-colors duration-fast",
            "text-muted-foreground hover:text-foreground aria-selected:text-foreground",
            "after:absolute after:inset-x-2 after:-bottom-px after:h-px after:scale-x-0 after:bg-violet after:transition-transform after:duration-base",
            "aria-selected:after:scale-x-100",
          )}
        >
          {t.label}
          {t.count !== undefined && <span className="rounded-full bg-surface-raised px-1.5 text-2xs text-subtle">{t.count}</span>}
        </button>
      ))}
    </div>
  );
}

export function tabPanelProps(tabsId: string, id: string) {
  return { role: "tabpanel", id: `${tabsId}-${id}-panel`, "aria-labelledby": `${tabsId}-${id}` } as const;
}
