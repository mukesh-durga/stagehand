import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import { cn } from "@/lib/utils";

export interface MenuItem { label: string; onSelect: () => void; icon?: ReactNode; danger?: boolean; shortcut?: string; disabled?: boolean }

/**
 * Dropdown menu (WAI-ARIA menu button): Enter/Space/ArrowDown opens and
 * focuses the first item, arrows move, Home/End jump, Escape closes and
 * returns focus to the trigger, Tab closes.
 */
export function Menu({ trigger, items, align = "end", label }: {
  trigger: (props: { "aria-haspopup": "menu"; "aria-expanded": boolean; "aria-controls": string; onClick: () => void; onKeyDown: (e: React.KeyboardEvent) => void; ref: React.Ref<HTMLButtonElement> }) => ReactNode;
  items: MenuItem[]; align?: "start" | "end"; label: string;
}) {
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const id = useId();
  const btn = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const enabled = items.map((it, i) => (it.disabled ? -1 : i)).filter((i) => i >= 0);

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      if (!list.current?.contains(e.target as Node) && !btn.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  useEffect(() => {
    if (open) list.current?.querySelectorAll<HTMLElement>("[role=menuitem]")[active]?.focus();
  }, [open, active]);

  const openAt = (i: number) => { setActive(i); setOpen(true); };
  const move = (delta: number) => {
    const pos = enabled.indexOf(active);
    setActive(enabled[(pos + delta + enabled.length) % enabled.length]);
  };
  const close = () => { setOpen(false); btn.current?.focus(); };

  return (
    <div className="relative inline-block">
      {trigger({
        "aria-haspopup": "menu", "aria-expanded": open, "aria-controls": id, ref: btn,
        onClick: () => (open ? setOpen(false) : openAt(enabled[0] ?? 0)),
        onKeyDown: (e) => {
          if (["ArrowDown", "Enter", " "].includes(e.key)) { e.preventDefault(); openAt(enabled[0] ?? 0); }
          if (e.key === "ArrowUp") { e.preventDefault(); openAt(enabled[enabled.length - 1] ?? 0); }
        },
      })}
      {open && (
        <div
          ref={list}
          id={id}
          role="menu"
          aria-label={label}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") { e.preventDefault(); move(1); }
            else if (e.key === "ArrowUp") { e.preventDefault(); move(-1); }
            else if (e.key === "Home") { e.preventDefault(); setActive(enabled[0]); }
            else if (e.key === "End") { e.preventDefault(); setActive(enabled[enabled.length - 1]); }
            else if (e.key === "Escape") { e.preventDefault(); close(); }
            else if (e.key === "Tab") setOpen(false);
          }}
          className={cn(
            "absolute z-40 mt-1.5 min-w-[200px] animate-scale-in rounded-lg border border-border bg-surface-overlay p-1 shadow-e3",
            align === "end" ? "right-0 origin-top-right" : "left-0 origin-top-left",
          )}
        >
          {items.map((it, i) => (
            <button
              key={it.label}
              role="menuitem"
              tabIndex={i === active ? 0 : -1}
              disabled={it.disabled}
              onClick={() => { setOpen(false); it.onSelect(); }}
              className={cn(
                "flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-left text-sm outline-none",
                "focus:bg-surface-raised disabled:opacity-40 [&_svg]:size-4",
                it.danger ? "text-destructive" : "text-foreground",
              )}
            >
              {it.icon}
              <span className="flex-1">{it.label}</span>
              {it.shortcut && <kbd className="text-2xs text-subtle">{it.shortcut}</kbd>}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
