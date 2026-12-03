import { Compass } from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";

import { Button } from "@/components/ui/button";

/** An unknown address says so, instead of silently showing another page. */
export function NotFoundPage() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  return (
    <div className="mx-auto flex max-w-md flex-col items-center gap-4 py-24 text-center">
      <span className="grid size-12 place-items-center rounded-xl border border-border bg-surface-raised">
        <Compass className="size-5 text-muted-foreground" />
      </span>
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Page not found</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          There is no page at <code className="font-mono text-foreground">{pathname}</code>. Check the
          link, or start from the dashboard.
        </p>
      </div>
      <div className="flex gap-2">
        <Button onClick={() => navigate("/dashboard")}>Go to the dashboard</Button>
        <Button variant="outline" onClick={() => navigate("/workflows")}>
          Workflows
        </Button>
      </div>
    </div>
  );
}
