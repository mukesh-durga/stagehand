import {
  Activity,
  CreditCard,
  Globe,
  LayoutDashboard,
  LayoutTemplate,
  Settings,
  Gauge,
  Split,
  Workflow,
} from "lucide-react";
import { Link, NavLink } from "react-router-dom";

import { cn } from "@/lib/utils";

const navItems = [
  { to: "/dashboard", label: "Dashboard", icon: LayoutDashboard },
  { to: "/workflows", label: "Workflows", icon: Workflow },
  { to: "/templates", label: "Templates", icon: LayoutTemplate },
  { to: "/runs", label: "Runs", icon: Activity },
  { to: "/routing", label: "Routing", icon: Split },
  { to: "/ops", label: "Operations", icon: Gauge },
  { to: "/usage", label: "Usage", icon: CreditCard },
  { to: "/settings", label: "Settings", icon: Settings },
];

export function Sidebar() {
  return (
    <aside className="flex w-56 flex-col border-r border-border bg-card">
      <Link
        to="/dashboard"
        title="Go to dashboard"
        aria-label="Go to dashboard"
        className="flex h-14 items-center gap-2 border-b border-border px-5 transition-colors hover:bg-secondary"
      >
        <Workflow className="h-5 w-5 text-primary" />
        <span className="font-semibold">Stagehand</span>
      </Link>
      <nav className="flex flex-col gap-1 p-3">
        {navItems.map(({ to, label, icon: Icon }) => (
          <NavLink
            key={to}
            to={to}
            className={({ isActive }) =>
              cn(
                "flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors",
                isActive
                  ? "bg-primary/15 text-primary"
                  : "text-muted-foreground hover:bg-secondary hover:text-foreground",
              )
            }
          >
            <Icon className="h-4 w-4" />
            {label}
          </NavLink>
        ))}
      </nav>

      <div className="mt-auto p-3">
        <Link
          to="/"
          title="Public site"
          className="flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground"
        >
          <Globe className="h-4 w-4" />
          Public site
        </Link>
      </div>
    </aside>
  );
}
