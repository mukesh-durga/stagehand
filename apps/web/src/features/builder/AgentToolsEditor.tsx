import { useEffect, useState } from "react";

import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { listTools } from "@/lib/api";
import type { ToolCatalogEntry, WorkflowNodeConfig } from "@/types";

interface Props {
  config: WorkflowNodeConfig;
  onChange: (patch: Partial<WorkflowNodeConfig>) => void;
}

const num = (v: string): number | undefined => (v === "" ? undefined : Number(v));

/**
 * Dynamic tool use for an agent node: the model chooses among the allowed
 * tools, within explicit limits. The allowlist is fixed when the workflow is
 * saved; nothing the model outputs can change it (see docs/agents.md).
 */
export function AgentToolsEditor({ config, onChange }: Props) {
  const [tools, setTools] = useState<ToolCatalogEntry[]>([]);
  const mode = config.executionMode ?? "single";
  const allowed = new Set(config.allowedTools ?? []);

  useEffect(() => {
    if (mode !== "tools") return;
    let alive = true;
    listTools()
      .then((t) => alive && setTools(t))
      .catch(() => alive && setTools([]));
    return () => {
      alive = false;
    };
  }, [mode]);

  const toggle = (name: string) => {
    const next = new Set(allowed);
    if (next.has(name)) next.delete(name);
    else next.add(name);
    onChange({ allowedTools: [...next] });
  };

  return (
    <div className="flex flex-col gap-3 rounded-md border border-border p-3">
      <div className="flex flex-col gap-1">
        <Label>Execution mode</Label>
        <Select
          aria-label="Execution mode"
          value={mode}
          onChange={(e) => onChange({ executionMode: e.target.value as "single" | "tools" })}
        >
          <option value="single">single model call</option>
          <option value="tools">agent with tools (model chooses)</option>
        </Select>
      </div>
      {mode === "tools" && (
        <>
          <fieldset className="flex flex-col gap-1">
            <legend className="mb-1 text-sm font-medium">Allowed tools</legend>
            {tools.length === 0 && (
              <span className="text-xs text-muted-foreground">Loading tool catalog…</span>
            )}
            {tools.map((t) => (
              <label key={t.name} className="flex items-start gap-2 text-xs">
                <input
                  type="checkbox"
                  checked={allowed.has(t.name)}
                  onChange={() => toggle(t.name)}
                  aria-label={`Allow ${t.name}`}
                />
                <span>
                  <span className="font-mono">{t.name}</span>
                  {t.side_effect && (
                    <span className="ml-1 rounded bg-amber-500/15 px-1 text-amber-600">side effect</span>
                  )}
                  <span className="block text-muted-foreground">{t.description}</span>
                </span>
              </label>
            ))}
          </fieldset>
          <div className="grid grid-cols-2 gap-2">
            <div className="flex flex-col gap-1">
              <Label>Max model calls</Label>
              <Input
                type="number"
                min={1}
                max={12}
                aria-label="Max model calls"
                value={config.maxIterations ?? ""}
                placeholder="4"
                onChange={(e) => onChange({ maxIterations: num(e.target.value) })}
              />
            </div>
            <div className="flex flex-col gap-1">
              <Label>Max tool calls</Label>
              <Input
                type="number"
                min={1}
                max={20}
                aria-label="Max tool calls"
                value={config.maxToolCalls ?? ""}
                placeholder="4"
                onChange={(e) => onChange({ maxToolCalls: num(e.target.value) })}
              />
            </div>
          </div>
          <div className="flex flex-col gap-1">
            <Label>When a limit is reached</Label>
            <Select
              aria-label="When a limit is reached"
              value={config.onLimit ?? "final_answer"}
              onChange={(e) => onChange({ onLimit: e.target.value as "final_answer" | "fail" })}
            >
              <option value="final_answer">ask for a final answer</option>
              <option value="fail">fail the step</option>
            </Select>
          </div>
          <div className="flex flex-col gap-1">
            <Label>Tool-call format</Label>
            <Select
              aria-label="Tool-call format"
              value={config.toolCallMode ?? "auto"}
              onChange={(e) =>
                onChange({ toolCallMode: e.target.value as "auto" | "native" | "structured" })
              }
            >
              <option value="auto">auto (native if supported)</option>
              <option value="native">native tool calling</option>
              <option value="structured">validated JSON actions</option>
            </Select>
          </div>
        </>
      )}
    </div>
  );
}
