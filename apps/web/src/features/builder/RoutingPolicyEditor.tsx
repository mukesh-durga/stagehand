import { useState } from "react";

import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import type { RoutingPolicyConfig, RoutingPolicyType, WorkflowNodeConfig } from "@/types";

interface Props {
  config: WorkflowNodeConfig;
  onChange: (patch: Partial<WorkflowNodeConfig>) => void;
}

const num = (v: string): number | undefined => (v === "" ? undefined : Number(v));

const TYPES: { value: RoutingPolicyType; label: string }[] = [
  { value: "ucb1", label: "UCB1 (default)" },
  { value: "sliding_window_ucb", label: "Sliding-window UCB (shifting workloads)" },
  { value: "discounted_ucb", label: "Discounted UCB" },
  { value: "rule", label: "Rules (conditions on the step input)" },
  { value: "always_cheap", label: "Always cheap" },
  { value: "always_strong", label: "Always strong" },
];

/**
 * How an adaptive agent step picks its model (docs/routing.md). The API
 * validates the same fields when the workflow is saved.
 */
export function RoutingPolicyEditor({ config, onChange }: Props) {
  const policy: RoutingPolicyConfig = config.routingPolicy ?? {};
  const type = policy.type ?? "ucb1";
  const [rulesText, setRulesText] = useState(JSON.stringify(policy.rules ?? [], null, 2));
  const [rulesError, setRulesError] = useState<string | null>(null);
  const set = (patch: Partial<RoutingPolicyConfig>) => onChange({ routingPolicy: { ...policy, ...patch } });
  const learns = type === "ucb1" || type === "sliding_window_ucb" || type === "discounted_ucb";

  return (
    <div className="space-y-2 rounded-md border border-border p-2">
      <Label className="text-xs">Routing policy</Label>
      <Select value={type} onChange={(e) => set({ type: e.target.value as RoutingPolicyType })}>
        {TYPES.map((t) => (
          <option key={t.value} value={t.value}>
            {t.label}
          </option>
        ))}
      </Select>
      {learns && (
        <label className="block text-xs text-muted-foreground">
          Exploration (0–10, blank = server default)
          <Input
            type="number"
            step="0.1"
            value={policy.exploration ?? ""}
            onChange={(e) => set({ exploration: num(e.target.value) })}
          />
        </label>
      )}
      {type === "sliding_window_ucb" && (
        <label className="block text-xs text-muted-foreground">
          Window (observations, 2–10000)
          <Input
            type="number"
            value={policy.window ?? ""}
            onChange={(e) => set({ window: num(e.target.value) })}
          />
        </label>
      )}
      {type === "discounted_ucb" && (
        <label className="block text-xs text-muted-foreground">
          Discount γ (0.5–0.9999)
          <Input
            type="number"
            step="0.01"
            value={policy.gamma ?? ""}
            onChange={(e) => set({ gamma: num(e.target.value) })}
          />
        </label>
      )}
      {type === "rule" && (
        <>
          <label className="block text-xs text-muted-foreground">
            Default model
            <Select value={policy.default ?? "cheap"} onChange={(e) => set({ default: e.target.value })}>
              <option value="cheap">cheap</option>
              <option value="strong">strong</option>
            </Select>
          </label>
          <label className="block text-xs text-muted-foreground">
            Rules (JSON: [{"{"}"when": condition, "model": "strong"{"}"}], router condition language)
            <Textarea
              value={rulesText}
              onChange={(e) => {
                setRulesText(e.target.value);
                try {
                  const parsed = JSON.parse(e.target.value);
                  if (!Array.isArray(parsed)) throw new Error("must be a JSON array");
                  setRulesError(null);
                  set({ rules: parsed });
                } catch (err) {
                  setRulesError((err as Error).message);
                }
              }}
            />
          </label>
          {rulesError && <p className="text-xs text-destructive">{rulesError}</p>}
        </>
      )}
    </div>
  );
}
