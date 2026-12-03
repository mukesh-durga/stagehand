import { lazy, Suspense, useEffect, useState, type ComponentType } from "react";
import { Navigate, Outlet, Route, Routes } from "react-router-dom";

import { AppShell } from "@/components/layout/AppShell";
import { LoadingBlock } from "@/components/ui/loading";
import { LandingPage } from "@/features/public/LandingPage";
import { SignInPage } from "@/features/public/SignInPage";
import { SignUpPage } from "@/features/public/SignUpPage";
import { SIGNED_OUT_EVENT, getToken, hasSession, lastRefreshFailure, refreshAccessToken } from "@/lib/auth";
import { NotFoundPage } from "@/features/NotFoundPage";

/**
 * Code splitting (Phase 36). The landing and auth pages are in the entry
 * chunk; every app page loads on demand. The builder and run debugger pull in
 * React Flow only when they are opened.
 */
const page = <K extends string>(load: () => Promise<Record<K, ComponentType>>, name: K) =>
  lazy(() => load().then((m) => ({ default: m[name] })));

const DashboardPage = page(() => import("@/features/dashboard/DashboardPage"), "DashboardPage");
const WorkflowsPage = page(() => import("@/features/workflows/WorkflowsPage"), "WorkflowsPage");
const BuilderPage = page(() => import("@/features/builder/BuilderPage"), "BuilderPage");
const RunsListPage = page(() => import("@/features/runs/RunsListPage"), "RunsListPage");
const RunDetailPage = page(() => import("@/features/runs/RunDetailPage"), "RunDetailPage");
const RunDiffPage = page(() => import("@/features/runs/RunDiffPage"), "RunDiffPage");
const RoutingPage = page(() => import("@/features/routing/RoutingPage"), "RoutingPage");
const DemosPage = page(() => import("@/features/demos/DemosPage"), "DemosPage");
const OpsPage = page(() => import("@/features/ops/OpsPage"), "OpsPage");
const TemplatesPage = page(() => import("@/features/templates/TemplatesPage"), "TemplatesPage");
const UsagePage = page(() => import("@/features/usage/UsagePage"), "UsagePage");
const SettingsPage = page(() => import("@/features/settings/SettingsPage"), "SettingsPage");
const ProvidersPage = page(() => import("@/features/settings/ProvidersPage"), "ProvidersPage");
const FilesPage = page(() => import("@/features/files/FilesPage"), "FilesPage");
const DesignSystemPage = page(() => import("@/features/design/DesignSystemPage"), "DesignSystemPage");

/** Pages inside the shell suspend here, so the sidebar and header stay put while a chunk loads. */
function PageSuspense() {
  return (
    <Suspense fallback={<LoadingBlock label="Loading page…" />}>
      <Outlet />
    </Suspense>
  );
}

/**
 * Route guard. The access token lives in memory, so after a reload it is
 * restored from the refresh cookie before the app renders. Visitors without a
 * session, or whose session ends (expired, revoked, signed out elsewhere), go
 * to /signin.
 */
function RequireAuth() {
  const [state, setState] = useState<"checking" | "ok" | "out" | "unreachable">(() =>
    getToken() ? "ok" : hasSession() ? "checking" : "out",
  );
  useEffect(() => {
    if (state !== "checking") return;
    let live = true;
    void refreshAccessToken().then((token) => {
      if (!live) return;
      if (token) setState("ok");
      // The API could not be reached: the session may be fine. Wait and retry
      // instead of sending the user to sign in (and orphaning the session).
      else if (hasSession() && lastRefreshFailure() === "unreachable") setState("unreachable");
      else setState("out");
    });
    return () => {
      live = false;
    };
  }, [state]);
  useEffect(() => {
    if (state !== "unreachable") return;
    const retry = window.setTimeout(() => setState("checking"), 5000);
    return () => window.clearTimeout(retry);
  }, [state]);
  useEffect(() => {
    const onSignedOut = () => setState("out");
    window.addEventListener(SIGNED_OUT_EVENT, onSignedOut);
    return () => window.removeEventListener(SIGNED_OUT_EVENT, onSignedOut);
  }, []);
  if (state === "checking") {
    return <div className="p-6 text-sm text-muted-foreground">Restoring your session…</div>;
  }
  if (state === "unreachable") {
    return (
      <div role="alert" data-testid="api-unreachable" className="mx-auto mt-24 flex max-w-md flex-col items-center gap-3 p-6 text-center">
        <h1 className="text-lg font-semibold">Can’t reach the Stagehand API</h1>
        <p className="text-sm text-muted-foreground">
          Your session is kept. Retrying every 5 seconds; check that the API is running.
        </p>
        <button
          type="button"
          onClick={() => setState("checking")}
          className="rounded-md border border-border px-3 py-1.5 text-sm hover:bg-surface-raised"
        >
          Retry now
        </button>
      </div>
    );
  }
  return state === "ok" ? <Outlet /> : <Navigate to="/signin" replace />;
}

export function App() {
  return (
    <Routes>
      {/* Public marketing + auth pages (no app shell). */}
      <Route path="/" element={<LandingPage />} />
      <Route path="/signin" element={<SignInPage />} />
      <Route path="/signup" element={<SignUpPage />} />
      {/* Back-compat: the old /login route now points at sign in. */}
      <Route path="/login" element={<Navigate to="/signin" replace />} />

      {/* App pages — require the local auth flag; unauthed users go to /signin. */}
      <Route element={<RequireAuth />}>
        <Route element={<AppShell />}>
          <Route element={<PageSuspense />}>
          <Route path="/dashboard" element={<DashboardPage />} />
          <Route path="/workflows" element={<WorkflowsPage />} />
          <Route path="/workflows/new" element={<BuilderPage />} />
          <Route path="/workflows/:workflowId/builder" element={<BuilderPage />} />
          <Route path="/runs" element={<RunsListPage />} />
          <Route path="/runs/:runId" element={<RunDetailPage />} />
          <Route path="/runs/:runId/diff/:otherRunId" element={<RunDiffPage />} />
          <Route path="/routing" element={<RoutingPage />} />
          <Route path="/ops" element={<OpsPage />} />
          <Route path="/templates" element={<TemplatesPage />} />
          <Route path="/usage" element={<UsagePage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="/settings/providers" element={<ProvidersPage />} />
          <Route path="/files" element={<FilesPage />} />
          <Route path="/demos" element={<DemosPage />} />
          <Route path="/design-system" element={<DesignSystemPage />} />
          <Route path="*" element={<NotFoundPage />} />
          </Route>
        </Route>
      </Route>
    </Routes>
  );
}
