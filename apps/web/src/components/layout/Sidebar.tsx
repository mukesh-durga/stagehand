import { Globe, LogOut, Plus, Search } from "lucide-react";
import { Link, NavLink, useNavigate } from "react-router-dom";

import { Logo } from "@/components/brand/Logo";
import { visibleNav } from "@/components/layout/nav";
import { getCurrentUser, logout } from "@/lib/auth";
import { cn } from "@/lib/utils";

export function Sidebar({ onNavigate, onOpenPalette }: { onNavigate?: () => void; onOpenPalette?: () => void }) {
  const user = getCurrentUser();
  const navigate = useNavigate();
  const groups = visibleNav(user?.role === "admin");
  return (
    <aside className="flex h-full w-60 flex-col border-r border-border bg-surface-sunken bg-[linear-gradient(180deg,hsl(var(--violet)/0.05),transparent_28%)]" aria-label="Primary">
      <Link
        to="/dashboard"
        title="Go to dashboard"
        aria-label="Go to dashboard"
        onClick={onNavigate}
        className="flex h-14 items-center px-4 transition-opacity hover:opacity-90"
      >
        <Logo />
      </Link>
      <div className="flex items-center gap-1.5 px-3 pb-1">
        <Link
          to="/workflows/new"
          onClick={onNavigate}
          className="flex h-8 flex-1 items-center gap-2 rounded-lg border border-border bg-surface-raised px-2.5 text-sm font-medium text-foreground shadow-e1 transition-colors duration-fast hover:border-border-strong hover:bg-surface-overlay"
        >
          <Plus className="size-4 text-accent-foreground" aria-hidden="true" />
          New workflow
        </Link>
        {onOpenPalette && (
          <button
            onClick={onOpenPalette}
            aria-label="Jump to a page"
            title="Jump to… (⌘K)"
            className="flex size-8 items-center justify-center rounded-lg border border-border bg-surface-raised text-muted-foreground shadow-e1 transition-colors duration-fast hover:border-border-strong hover:text-foreground"
          >
            <Search className="size-4" aria-hidden="true" />
          </button>
        )}
      </div>
      <nav className="flex flex-1 flex-col gap-5 overflow-y-auto p-3">
        {groups.map((g) => (
          <div key={g.label} className="flex flex-col gap-px">
            <span className="px-2.5 pb-1.5 text-xs font-medium text-subtle">{g.label}</span>
            {g.items.map(({ to, label, icon: Icon }) => (
              <NavLink
                key={to}
                to={to}
                end={to === "/settings"}
                onClick={onNavigate}
                className={({ isActive }) =>
                  cn(
                    "group relative flex items-center gap-2.5 rounded-lg px-2.5 py-[7px] text-sm transition-colors duration-fast",
                    isActive
                      ? "bg-white/[0.07] font-medium text-foreground shadow-e1"
                      : "text-muted-foreground hover:bg-white/[0.04] hover:text-foreground",
                  )
                }
              >
                {({ isActive }) => (
                  <>
                    <Icon className={cn("size-4 transition-colors duration-fast", isActive ? "text-accent-foreground" : "text-subtle group-hover:text-muted-foreground")} />
                    {label}
                    {isActive && <span aria-hidden="true" className="ml-auto size-1.5 rounded-full bg-violet shadow-[0_0_8px_hsl(var(--violet))]" />}
                  </>
                )}
              </NavLink>
            ))}
          </div>
        ))}
      </nav>
      <div className="flex flex-col gap-1 border-t border-border p-3">
        <Link
          to="/"
          title="Public site"
          className="flex items-center gap-2.5 rounded-lg px-2.5 py-[7px] text-sm text-muted-foreground transition-colors hover:bg-white/[0.04] hover:text-foreground"
        >
          <Globe className="size-4 text-subtle" />
          Public site
        </Link>
        {user && (
          <div className="mt-1 flex items-center gap-2.5 rounded-lg border border-border bg-surface/70 px-2.5 py-2">
            <span aria-hidden="true" className="flex size-7 items-center justify-center rounded-full bg-gradient-to-br from-violet via-indigo to-blue text-2xs font-semibold text-white shadow-e1">
              {user.name.slice(0, 1).toUpperCase()}
            </span>
            <div className="flex min-w-0 flex-1 flex-col">
              <span className="truncate text-xs text-foreground">{user.name}</span>
              <span className="truncate text-2xs text-subtle">{user.role === "admin" ? "Admin" : user.email}</span>
            </div>
            <button
              aria-label="Sign out of this session"
              title="Sign out"
              onClick={() => void logout().then(() => navigate("/"))}
              className="rounded-md p-1 text-subtle hover:bg-surface-raised hover:text-foreground"
            >
              <LogOut className="size-3.5" />
            </button>
          </div>
        )}
      </div>
    </aside>
  );
}
