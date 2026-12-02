import { useId, useState, type ReactElement, cloneElement } from "react";

import { cn } from "@/lib/utils";

/**
 * Tooltip on hover AND keyboard focus, described by aria-describedby.
 * Escape hides it. Content must be supplementary (never the only label).
 */
export function Tooltip({ content, children, side = "top" }: { content: string; children: ReactElement; side?: "top" | "bottom" }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const child = cloneElement(children, {
    "aria-describedby": open ? id : undefined,
    onMouseEnter: () => setOpen(true),
    onMouseLeave: () => setOpen(false),
    onFocus: () => setOpen(true),
    onBlur: () => setOpen(false),
    onKeyDown: (e: React.KeyboardEvent) => { if (e.key === "Escape") setOpen(false); },
  });
  return (
    <span className="relative inline-flex">
      {child}
      {open && (
        <span
          role="tooltip"
          id={id}
          className={cn(
            "pointer-events-none absolute left-1/2 z-50 w-max max-w-[260px] -translate-x-1/2 animate-fade-in rounded-md",
            "border border-border bg-surface-overlay px-2 py-1 text-xs text-foreground shadow-e2",
            side === "top" ? "bottom-full mb-1.5" : "top-full mt-1.5",
          )}
        >
          {content}
        </span>
      )}
    </span>
  );
}
