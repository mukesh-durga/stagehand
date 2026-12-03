import { useEffect, useState } from "react";
import { Outlet, useLocation } from "react-router-dom";

import { CommandPalette } from "@/components/layout/CommandPalette";
import { Header } from "@/components/layout/Header";
import { Sidebar } from "@/components/layout/Sidebar";
import { useHealthPolling } from "@/hooks/useHealthPolling";
import { cn } from "@/lib/utils";

export function AppShell() {
  useHealthPolling();
  const [drawer, setDrawer] = useState(false);
  const [palette, setPalette] = useState(false);
  const { pathname } = useLocation();
  const fullBleed = /\/builder$|^\/workflows\/new$/.test(pathname);

  useEffect(() => setDrawer(false), [pathname]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPalette((p) => !p);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div className="flex h-screen overflow-hidden bg-background">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-3 focus:top-3 focus:z-50 focus:rounded-md focus:bg-surface-overlay focus:px-3 focus:py-2">
        Skip to content
      </a>
      <div className="hidden md:flex">
        <Sidebar onOpenPalette={() => setPalette(true)} />
      </div>
      {drawer && (
        <div className="fixed inset-0 z-40 md:hidden">
          <div className="absolute inset-0 animate-fade-in bg-background/70 backdrop-blur-sm" onClick={() => setDrawer(false)} aria-hidden="true" />
          <div className="relative h-full w-60 animate-slide-in-right shadow-e3">
            <Sidebar onNavigate={() => setDrawer(false)} />
          </div>
        </div>
      )}
      <div className="relative flex min-w-0 flex-1 flex-col overflow-hidden">
        <div aria-hidden="true" className="aurora" />
        <Header onMenu={() => setDrawer(true)} />
        <main id="main" tabIndex={-1} className={cn("relative flex-1 overflow-auto", fullBleed ? "" : "p-4 md:p-6 lg:p-8")}>
          <Outlet />
        </main>
      </div>
      <CommandPalette open={palette} onClose={() => setPalette(false)} />
    </div>
  );
}
