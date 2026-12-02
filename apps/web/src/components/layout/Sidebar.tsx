import { Globe, LogOut } from "lucide-react";
import { Link, NavLink, useNavigate } from "react-router-dom";

import { Logo } from "@/components/brand/Logo";
import { visibleNav } from "@/components/layout/nav";
import { Kbd } from "@/components/ui/kbd";
import { getCurrentUser, logout } from "@/lib/auth";
import { cn } from "@/lib/utils";

export function Sidebar({ onNavigate, onOpenPalette }: { onNavigate?: () => void; onOpenPalette?: () => void }) {
  const user = getCurrentUser();
  const navigate = useNavigate();
  const groups = visibleNav(user?.role === "admin");
  return (
    <aside className="flex h-full w-60 flex-col border-r border-border bg-surface-sunken" aria-label="Primary">
      <Link
        to="/dashboard"
        title="Go to dashboard"
        aria-label="Go to dashboard"
        onClick={onNavigate}
        className="flex h-14 items-center border-b border-border px-4 transition-colors hover:bg-surface"
      >
        <Logo />
      </Link>
      {onOpenPalette && (
        <button
          onClick={onOpenPalette}
          className="mx-3 mt-3 flex h-8 items-center gap-2 rounded-md border border-border bg-surface px-2.5 text-xs text-subtle transition-colors hover:border-border-strong hover:text-muted-foreground"
        >
          <span className="flex-1 text-left">Jump to…</span>
          <Kbd>⌘</Kbd><Kbd>K</Kbd>
        </button>
      )}
      <nav className="flex flex-1 flex-col gap-5 overflow-y-auto p-3">
        {groups.map((g) => (
          <div key={g.label} className="flex flex-col gap-0.5">
            <span className="eyebrow px-2.5 pb-1.5">{g.label}</span>
            {g.items.map(({ to, label, icon: Icon }) => (
              <NavLink
                key={to}
                to={to}
                onClick={onNavigate}
                className={({ isActive }) =>
                  cn(
                    "group relative flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm transition-colors duration-fast",
                    isActive
                      ? "bg-surface-raised text-foreground shadow-e1"
                      : "text-muted-foreground hover:bg-surface hover:text-foreground",
                  )
                }
              >
                {({ isActive }) => (
                  <>
                    {isActive && <span aria-hidden="true" className="absolute inset-y-1.5 left-0 w-0.5 rounded-full bg-violet" />}
                    <Icon className={cn("size-4", isActive ? "text-accent-foreground" : "text-subtle group-hover:text-muted-foreground")} />
                    {label}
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
          className="flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm text-muted-foreground transition-colors hover:bg-surface hover:text-foreground"
        >
          <Globe className="size-4 text-subtle" />
          Public site
        </Link>
        {user && (
          <div className="mt-1 flex items-center gap-2.5 rounded-md px-2.5 py-1.5">
            <span aria-hidden="true" className="flex size-6 items-center justify-center rounded-full bg-gradient-to-br from-violet to-cyan text-2xs font-semibold text-white">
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
