import { Clock, HardDrive, KeyRound } from "lucide-react";
import { Link } from "react-router-dom";

/**
 * Shown when a run ended with termination_reason "quota_exceeded": the run
 * stopped before any provider was called, and these are the ways forward.
 * Nothing here starts paid inference.
 */
export function QuotaStop() {
  const link = "inline-flex items-center gap-1.5 text-xs font-medium text-accent-foreground underline-offset-4 hover:underline";
  return (
    <div role="status" data-testid="quota-stop" className="flex flex-col gap-2 rounded-xl border border-warning/40 bg-warning/[0.07] p-4">
      <span className="text-sm font-medium text-foreground">Stopped by a daily quota, before any model was called</span>
      <span className="text-xs leading-relaxed text-muted-foreground">
        Nothing was charged and the run did not switch to a paid provider. Free quota resets at 00:00 UTC. Until then you can:
      </span>
      <ul className="flex flex-wrap gap-x-5 gap-y-1.5">
        <li><Link to="/usage" className={link}><Clock className="size-3.5" aria-hidden="true" /> See what ran out and when it resets</Link></li>
        <li><Link to="/settings/providers#keys" className={link}><KeyRound className="size-3.5" aria-hidden="true" /> Use your own provider key</Link></li>
        <li><Link to="/settings/providers#self-host" className={link}><HardDrive className="size-3.5" aria-hidden="true" /> Run Stagehand yourself</Link></li>
      </ul>
    </div>
  );
}
