import {
  Activity, CreditCard, FolderOpen, Gauge, KeyRound, LayoutDashboard, LayoutTemplate, Settings, Sparkles, Split, Workflow,
  type LucideIcon,
} from "lucide-react";

export interface NavItem { to: string; label: string; icon: LucideIcon; adminOnly?: boolean; hint: string }
export interface NavGroup { label: string; items: NavItem[] }

export const NAV: NavGroup[] = [
  { label: "Build", items: [
    { to: "/dashboard", label: "Dashboard", icon: LayoutDashboard, hint: "Runtime command center" },
    { to: "/workflows", label: "Workflows", icon: Workflow, hint: "Your workflows and the builder" },
    { to: "/templates", label: "Templates", icon: LayoutTemplate, hint: "Start from a ready-made workflow" },
    { to: "/files", label: "Files", icon: FolderOpen, hint: "Images, documents and audio for multimodal runs" },
  ] },
  { label: "Observe", items: [
    { to: "/runs", label: "Runs", icon: Activity, hint: "Executions, traces, replay and diff" },
    { to: "/routing", label: "Routing", icon: Split, hint: "Model routing and evaluation" },
    { to: "/demos", label: "Demos", icon: Sparkles, hint: "Guided demonstrations of the runtime" },
  ] },
  { label: "Operate", items: [
    { to: "/ops", label: "Operations", icon: Gauge, adminOnly: true, hint: "Queue, workers, dead letters (admin)" },
    { to: "/usage", label: "Usage", icon: CreditCard, hint: "Quotas, tokens and who pays for them" },
    { to: "/settings/providers", label: "Models", icon: KeyRound, hint: "Models and providers: your own API keys" },
    { to: "/settings", label: "Settings", icon: Settings, hint: "Account and sessions" },
  ] },
];

export function visibleNav(isAdmin: boolean): NavGroup[] {
  return NAV.map((g) => ({ ...g, items: g.items.filter((i) => !i.adminOnly || isAdmin) }));
}
