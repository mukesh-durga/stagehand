import { AlertCircle } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { AuthShell } from "@/features/public/AuthShell";
import { ApiError, authSignup } from "@/lib/api";
import { setSession } from "@/lib/auth";

const INVITE_REQUIRED = (import.meta.env.VITE_SIGNUP_INVITE as string | undefined) === "true";

export function SignUpPage() {
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [inviteCode, setInviteCode] = useState("");
  // Shown when the build says invites are required, or once the server asks for one.
  const [needsInvite, setNeedsInvite] = useState(INVITE_REQUIRED);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (password.length < 8) {
      setError("Password must be at least 8 characters.");
      return;
    }
    setSubmitting(true);
    try {
      const res = await authSignup({
        name, email, password, ...(inviteCode.trim() ? { invite_code: inviteCode.trim() } : {}),
      });
      setSession(res);
      navigate("/dashboard");
    } catch (err) {
      if (err instanceof ApiError && err.status === 403 && /invite code/i.test(err.message)) {
        setNeedsInvite(true);
      }
      setError(
        err instanceof ApiError ? err.message : "Something went wrong. Please try again.",
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AuthShell
      title="Create your Stagehand account"
      subtitle="Free, local and open source. No API keys needed."
      footer={<>
        Already have an account?{" "}
            <Link to="/signin" className="font-medium text-accent-foreground hover:underline">
              Sign in
            </Link>
      </>}
    >
          {error && (
            <div role="alert" className="mt-4 flex items-center gap-2 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-sm text-destructive">
              <AlertCircle className="h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          <form className="mt-6 flex flex-col gap-4" onSubmit={onSubmit}>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="name">Name</Label>
              <Input
                id="name"
                type="text"
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Ada Lovelace"
                autoComplete="name"
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="email">Email</Label>
              <Input
                id="email"
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@example.com"
                autoComplete="email"
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="password">Password</Label>
              <Input
                id="password"
                type="password"
                required
                minLength={8}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="At least 8 characters"
                autoComplete="new-password"
              />
            </div>
            {needsInvite && (
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="invite">Invite code</Label>
                <Input
                  id="invite"
                  type="text"
                  required
                  value={inviteCode}
                  onChange={(e) => setInviteCode(e.target.value)}
                  placeholder="From the person who invited you"
                  autoComplete="off"
                  aria-describedby="invite-help"
                />
                <p id="invite-help" className="text-xs text-muted-foreground">
                  This hosted demo has limited free capacity, so new accounts need an invite.
                  You can also self-host Stagehand without one.
                </p>
              </div>
            )}
            <Button type="submit" size="lg" className="mt-1 w-full" loading={submitting}>
              Create Account
            </Button>
          </form>
    </AuthShell>
  );
}
