import { useEffect, useState } from "react";
import { Navigate, Outlet, Route, Routes } from "react-router-dom";

import { AppShell } from "@/components/layout/AppShell";
import { BuilderPage } from "@/features/builder/BuilderPage";
import { DashboardPage } from "@/features/dashboard/DashboardPage";
import { LandingPage } from "@/features/public/LandingPage";
import { SignInPage } from "@/features/public/SignInPage";
import { SignUpPage } from "@/features/public/SignUpPage";
import { OpsPage } from "@/features/ops/OpsPage";
import { RoutingPage } from "@/features/routing/RoutingPage";
import { TemplatesPage } from "@/features/templates/TemplatesPage";
import { UsagePage } from "@/features/usage/UsagePage";
import { RunDetailPage } from "@/features/runs/RunDetailPage";
import { RunDiffPage } from "@/features/runs/RunDiffPage";
import { RunsListPage } from "@/features/runs/RunsListPage";
import { SettingsPage } from "@/features/settings/SettingsPage";
import { WorkflowsPage } from "@/features/workflows/WorkflowsPage";
import { SIGNED_OUT_EVENT, getToken, hasSession, refreshAccessToken } from "@/lib/auth";

/**
 * Route guard. The access token lives in memory, so after a reload it is
 * restored from the refresh cookie before the app renders. Visitors without a
 * session, or whose session ends (expired, revoked, signed out elsewhere), go
 * to /signin.
 */
function RequireAuth() {
  const [state, setState] = useState<"checking" | "ok" | "out">(() =>
    getToken() ? "ok" : hasSession() ? "checking" : "out",
  );
  useEffect(() => {
    if (state !== "checking") return;
    let live = true;
    void refreshAccessToken().then((token) => {
      if (live) setState(token ? "ok" : "out");
    });
    return () => {
      live = false;
    };
  }, [state]);
  useEffect(() => {
    const onSignedOut = () => setState("out");
    window.addEventListener(SIGNED_OUT_EVENT, onSignedOut);
    return () => window.removeEventListener(SIGNED_OUT_EVENT, onSignedOut);
  }, []);
  if (state === "checking") {
    return <div className="p-6 text-sm text-muted-foreground">Restoring your session…</div>;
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
          <Route path="*" element={<Navigate to="/dashboard" replace />} />
        </Route>
      </Route>
    </Routes>
  );
}
