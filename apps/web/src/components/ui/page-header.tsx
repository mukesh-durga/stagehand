import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * The top of every app page: where you are (section / page), the title, one
 * sentence on what the page is for, and the page's actions on the right.
 */
export function PageHeader({ section, label, title, description, actions, className }: {
  /** Navigation group, e.g. "Observe". */
  section: string;
  /** Short name of the page within the group, e.g. "Runs". */
  label: string;
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("flex flex-col gap-4 md:flex-row md:items-end md:justify-between", className)}>
      <div className="flex min-w-0 flex-col gap-1.5">
        <span className="index-label"><b>{section}</b><span aria-hidden="true">/</span>{label}</span>
        <h1 className="text-[1.7rem] font-semibold leading-tight tracking-[-0.03em]">{title}</h1>
        {description && <p className="max-w-3xl text-sm leading-relaxed text-muted-foreground">{description}</p>}
      </div>
      {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}
