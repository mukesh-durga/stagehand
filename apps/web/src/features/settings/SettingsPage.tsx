import { LogOut } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { API_BASE_URL, ApiError, listSessions, logoutEverywhere, revokeSession } from "@/lib/api";
import { clearSession, getCurrentUser, logout } from "@/lib/auth";
import type { AuthSessionInfo } from "@/types";

function describeAgent(ua: string | null): string {
  if (!ua) return "Unknown client";
  const browser = /Firefox\//.test(ua) ? "Firefox" : /Edg\//.test(ua) ? "Edge" : /Chrome\//.test(ua) ? "Chrome"
    : /Safari\//.test(ua) ? "Safari" : ua.split(" ")[0];
  const os = /Mac OS X/.test(ua) ? "macOS" : /Windows/.test(ua) ? "Windows" : /Linux/.test(ua) ? "Linux" : "";
  return os ? `${browser} on ${os}` : browser;
}

export function SettingsPage() {
  const navigate = useNavigate();
  const user = getCurrentUser();
  const [sessions, setSessions] = useState<AuthSessionInfo[] | null>(null);
  const [sessionError, setSessionError] = useState<string | null>(null);

  const loadSessions = useCallback(async () => {
    try {
      setSessions(await listSessions());
      setSessionError(null);
    } catch (err) {
      setSessionError(err instanceof ApiError ? err.message : "Could not load sessions.");
    }
  }, []);

  useEffect(() => {
    void loadSessions();
  }, [loadSessions]);

  // Revoke first, then leave for the public site. Clearing the session makes
  // the route guard redirect to /signin, so navigate before clearing it.
  const handleSignOut = async () => {
    const done = logout(); // revokes this session on the server, then clears it
    navigate("/");
    await done;
  };

  const handleSignOutEverywhere = async () => {
    try {
      await logoutEverywhere();
    } finally {
      navigate("/");
      clearSession();
    }
  };

  const handleRevoke = async (id: string) => {
    await revokeSession(id);
    await loadSessions();
  };

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-6">
      <div className="flex flex-col gap-1.5">
        <span className="index-label"><b>Operate</b><span aria-hidden="true">/</span>Settings</span>
        <h1 className="text-[1.7rem] font-semibold leading-tight tracking-[-0.03em]">Settings</h1>
        <p className="text-sm text-muted-foreground">
          Application configuration.
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>API connection</CardTitle>
        </CardHeader>
        <CardContent className="text-sm">
          <span className="text-muted-foreground">Base URL: </span>
          <code>{API_BASE_URL}</code>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Session</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3 text-sm">
          {user && (
            <p>
              Signed in as <span className="font-medium">{user.name}</span>{" "}
              <span className="text-muted-foreground">({user.email})</span>
            </p>
          )}
          <p className="text-muted-foreground">
            Sign out of this workspace and return to the public site.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" className="w-fit" onClick={() => void handleSignOut()}>
              <LogOut className="h-4 w-4" />
              Sign out
            </Button>
            <Button variant="outline" className="w-fit" onClick={() => void handleSignOutEverywhere()}>
              Sign out everywhere
            </Button>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Active sessions</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2 text-sm">
          {sessionError && <span className="text-destructive">{sessionError}</span>}
          {sessions === null && !sessionError && <span className="text-muted-foreground">Loading…</span>}
          {sessions?.map((s) => (
            <div key={s.id} className="flex items-center justify-between gap-3 border-t border-border pt-2">
              <div className="flex flex-col">
                <span>
                  {describeAgent(s.user_agent)}
                  {s.current && <span className="ml-2 text-xs text-success">this device</span>}
                </span>
                <span className="text-xs text-muted-foreground">
                  {s.ip ?? "unknown address"} · last active {new Date(s.last_used_at).toLocaleString()}
                </span>
              </div>
              {!s.current && (
                <Button size="sm" variant="outline" onClick={() => void handleRevoke(s.id)}>
                  Revoke
                </Button>
              )}
            </div>
          ))}
        </CardContent>
      </Card>
    </div>
  );
}
