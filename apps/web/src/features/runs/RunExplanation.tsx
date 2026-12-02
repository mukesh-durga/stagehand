import { AlertCircle, AlertTriangle, CheckCircle2, Info } from "lucide-react";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { Explanation } from "@/lib/runTrace";
import { cn } from "@/lib/utils";

const ICON = { error: AlertCircle, warning: AlertTriangle, info: Info, success: CheckCircle2 };
const TONE = {
  error: "text-destructive",
  warning: "text-amber-500",
  info: "text-sky-400",
  success: "text-success",
};

/**
 * "Why did this run end this way?" — the outcome first, then the decisions
 * that shaped it (recovery, budget, model choice, branches, retries, policy).
 */
export function RunExplanation({
  items,
  onSelectNode,
}: {
  items: Explanation[];
  onSelectNode?: (nodeId: string) => void;
}) {
  if (items.length === 0) return null;
  return (
    <Card data-testid="run-explanation">
      <CardHeader>
        <CardTitle>What happened</CardTitle>
      </CardHeader>
      <CardContent>
        <ul className="flex flex-col gap-2">
          {items.map((x, i) => {
            const Icon = ICON[x.tone];
            return (
              <li key={`${x.kind}-${i}`} className="flex gap-2 text-sm">
                <Icon className={cn("mt-0.5 h-4 w-4 shrink-0", TONE[x.tone])} />
                <div className="min-w-0">
                  <div className={cn(i === 0 && "font-medium")}>
                    {x.nodeId && onSelectNode ? (
                      <button className="text-left hover:underline" onClick={() => onSelectNode(x.nodeId!)}>
                        {x.title}
                      </button>
                    ) : (
                      x.title
                    )}
                  </div>
                  {x.detail && <div className="break-words text-xs text-muted-foreground">{x.detail}</div>}
                </div>
              </li>
            );
          })}
        </ul>
      </CardContent>
    </Card>
  );
}
