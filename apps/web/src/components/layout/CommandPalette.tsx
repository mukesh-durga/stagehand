import { CornerDownLeft, Search } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router-dom";

import { visibleNav } from "@/components/layout/nav";
import { Kbd } from "@/components/ui/kbd";
import { getCurrentUser } from "@/lib/auth";
import { cn } from "@/lib/utils";

/** ⌘K / Ctrl+K: jump to any page. A combobox with a listbox of results. */
export function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const navigate = useNavigate();
  const [q, setQ] = useState("");
  const [active, setActive] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const items = useMemo(() => {
    const all = visibleNav(getCurrentUser()?.role === "admin").flatMap((g) => g.items.map((i) => ({ ...i, group: g.label })));
    const extra = [{ to: "/workflows/new", label: "New workflow", hint: "Open an empty canvas", group: "Actions", icon: all[1]?.icon }];
    const needle = q.trim().toLowerCase();
    const hits = [...extra, ...all].filter((i) => !needle || `${i.label} ${i.hint}`.toLowerCase().includes(needle));
    // Label matches first, so "routing" opens Routing before a page that only mentions it.
    return needle ? hits.sort((a, b) => Number(!a.label.toLowerCase().includes(needle)) - Number(!b.label.toLowerCase().includes(needle))) : hits;
  }, [q]);

  useEffect(() => {
    if (open) {
      setQ("");
      setActive(0);
      requestAnimationFrame(() => input.current?.focus());
    }
  }, [open]);
  useEffect(() => setActive(0), [q]);

  if (!open) return null;
  const go = (to: string) => { onClose(); navigate(to); };
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-start justify-center p-4 pt-[14vh]">
      <div className="absolute inset-0 animate-fade-in bg-background/70 backdrop-blur-sm" onClick={onClose} aria-hidden="true" />
      <div role="dialog" aria-modal="true" aria-label="Jump to a page" className="relative w-full max-w-xl animate-scale-in overflow-hidden rounded-2xl border border-border bg-surface-overlay shadow-e3">
        <div className="flex items-center gap-2.5 border-b border-border px-4">
          <Search className="size-4 text-subtle" aria-hidden="true" />
          <input
            ref={input}
            role="combobox"
            aria-expanded="true"
            aria-controls="cmdk-list"
            aria-activedescendant={items[active] ? `cmdk-${active}` : undefined}
            aria-label="Search pages"
            placeholder="Search pages and actions…"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") { e.preventDefault(); setActive((a) => Math.min(items.length - 1, a + 1)); }
              else if (e.key === "ArrowUp") { e.preventDefault(); setActive((a) => Math.max(0, a - 1)); }
              else if (e.key === "Enter" && items[active]) { e.preventDefault(); go(items[active].to); }
              else if (e.key === "Escape") { e.preventDefault(); onClose(); }
            }}
            className="h-12 flex-1 bg-transparent text-md outline-none placeholder:text-subtle"
          />
          <Kbd>Esc</Kbd>
        </div>
        <ul id="cmdk-list" role="listbox" aria-label="Results" className="max-h-80 overflow-y-auto p-1.5">
          {items.length === 0 && <li className="px-3 py-6 text-center text-sm text-subtle">No matches</li>}
          {items.map((it, i) => {
            const Icon = it.icon;
            return (
              <li
                key={it.to}
                id={`cmdk-${i}`}
                role="option"
                aria-selected={i === active}
                onMouseEnter={() => setActive(i)}
                onClick={() => go(it.to)}
                className={cn("flex cursor-pointer items-center gap-3 rounded-lg px-3 py-2", i === active && "bg-surface-raised")}
              >
                {Icon && <Icon className="size-4 text-subtle" aria-hidden="true" />}
                <span className="flex flex-1 flex-col">
                  <span className="text-sm text-foreground">{it.label}</span>
                  <span className="text-xs text-subtle">{it.hint}</span>
                </span>
                <span className="eyebrow">{it.group}</span>
                {i === active && <CornerDownLeft className="size-3.5 text-subtle" aria-hidden="true" />}
              </li>
            );
          })}
        </ul>
      </div>
    </div>,
    document.body,
  );
}
