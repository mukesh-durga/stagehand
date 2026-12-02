import { ChevronRight, Menu as MenuIcon } from "lucide-react";
import { Link, useLocation } from "react-router-dom";

import { NAV } from "@/components/layout/nav";
import { StatusDot } from "@/components/ui/status";
import { Tooltip } from "@/components/ui/tooltip";
import { useAppStore } from "@/stores/appStore";
import type { ServiceStatus } from "@/types";

const toState = (s: ServiceStatus) => (s === "online" ? "completed" : s === "offline" ? "failed" : s === "checking" ? "queued" : "idle");
const word: Record<ServiceStatus, string> = { online: "Online", offline: "Offline", checking: "Checking…", unknown: "Unknown" };

function crumbs(path: string): { label: string; to?: string }[] {
  const flat = NAV.flatMap((g) => g.items);
  const top = flat.find((i) => path === i.to || path.startsWith(`${i.to}/`));
  const out: { label: string; to?: string }[] = top ? [{ label: top.label, to: top.to }] : [];
  if (/^\/workflows\/[^/]+\/builder/.test(path)) out.push({ label: "Builder" });
  else if (path === "/workflows/new") out.push({ label: "New workflow" });
  else if (/^\/runs\/[^/]+\/diff/.test(path)) out.push({ label: "Run" }, { label: "Compare" });
  else if (/^\/runs\/[^/]+$/.test(path)) out.push({ label: "Run" });
  else if (/^\/demos\/[^/]+$/.test(path)) out.push({ label: path.split("/").pop() ?? "" });
  return out;
}

export function Header({ onMenu }: { onMenu?: () => void }) {
  const backendStatus = useAppStore((s) => s.backendStatus);
  const dbStatus = useAppStore((s) => s.dbStatus);
  const { pathname } = useLocation();
  const trail = crumbs(pathname);
  return (
    <header className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-border bg-background/80 px-4 backdrop-blur md:px-6">
      <div className="flex min-w-0 items-center gap-2">
        {onMenu && (
          <button onClick={onMenu} aria-label="Open navigation" className="rounded-md p-1.5 text-muted-foreground hover:bg-surface-raised md:hidden">
            <MenuIcon className="size-4" />
          </button>
        )}
        <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-1.5 text-sm">
          {trail.map((c, i) => (
            <span key={`${c.label}-${i}`} className="flex min-w-0 items-center gap-1.5">
              {i > 0 && <ChevronRight className="size-3.5 shrink-0 text-subtle" aria-hidden="true" />}
              {c.to && i < trail.length - 1 ? (
                <Link to={c.to} className="truncate text-muted-foreground hover:text-foreground">{c.label}</Link>
              ) : (
                <span className="truncate font-medium text-foreground" aria-current={i === trail.length - 1 ? "page" : undefined}>{c.label}</span>
              )}
            </span>
          ))}
        </nav>
      </div>
      <div className="flex items-center gap-1.5 text-xs" aria-label="Service health">
        {([["API", backendStatus], ["DB", dbStatus]] as const).map(([name, s]) => (
          <Tooltip key={name} content={`${name === "API" ? "Backend API" : "Postgres"}: ${word[s]}`} side="bottom">
            <span tabIndex={0} className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface px-2.5 py-1 text-muted-foreground">
              <StatusDot state={toState(s)} />
              <span>{name}</span>
              <span className="sr-only">{word[s]}</span>
              <span className="hidden text-foreground sm:inline" aria-hidden="true">{word[s]}</span>
            </span>
          </Tooltip>
        ))}
      </div>
    </header>
  );
}
