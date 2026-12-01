import { Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import type { ModelPolicy, WorkflowNodeConfig } from "@/types";

import type { BuilderNode } from "./graph";
import { NODE_META } from "./nodeMeta";

interface NodeConfigPanelProps {
  node: BuilderNode | null;
  onChange: (patch: Partial<WorkflowNodeConfig>) => void;
  onDelete: (id: string) => void;
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <Label>{label}</Label>
      {children}
    </div>
  );
}

export function NodeConfigPanel({ node, onChange, onDelete }: NodeConfigPanelProps) {
  if (!node) {
    return (
      <aside className="flex w-72 shrink-0 flex-col rounded-lg border border-border bg-card p-4">
        <span className="text-sm text-muted-foreground">
          Select a node to edit its configuration.
        </span>
      </aside>
    );
  }

  const type = node.type as keyof typeof NODE_META;
  const config = node.data.config;
  const meta = NODE_META[type];

  const num = (v: string): number | undefined =>
    v === "" ? undefined : Number(v);

  return (
    <aside className="flex w-72 shrink-0 flex-col gap-4 overflow-auto rounded-lg border border-border bg-card p-4">
      <div className="flex items-center justify-between">
        <span className="text-sm font-medium">{meta.label} node</span>
        <Button size="icon" variant="ghost" onClick={() => onDelete(node.id)} title="Delete node">
          <Trash2 className="h-4 w-4 text-destructive" />
        </Button>
      </div>

      <Field label="Label">
        <Input
          value={config.label ?? ""}
          onChange={(e) => onChange({ label: e.target.value })}
        />
      </Field>

      {type === "input" && (
        <Field label="Input key (optional)">
          <Input
            value={config.inputKey ?? ""}
            onChange={(e) => onChange({ inputKey: e.target.value })}
            placeholder="query"
          />
        </Field>
      )}

      {type === "output" && (
        <Field label="Output key (optional)">
          <Input
            value={config.outputKey ?? ""}
            onChange={(e) => onChange({ outputKey: e.target.value })}
            placeholder="result"
          />
        </Field>
      )}

      {type === "agent" && (
        <>
          <Field label="Prompt">
            <Textarea
              value={config.prompt ?? ""}
              onChange={(e) => onChange({ prompt: e.target.value })}
              placeholder="You are a helpful agent…"
            />
          </Field>
          <Field label="Model policy">
            <Select
              value={config.modelPolicy ?? "adaptive"}
              onChange={(e) => onChange({ modelPolicy: e.target.value as ModelPolicy })}
            >
              <option value="cheap">cheap</option>
              <option value="strong">strong</option>
              <option value="adaptive">adaptive</option>
            </Select>
          </Field>
          <Field label="Allowed tools (comma-separated)">
            <Input
              value={(config.allowedTools ?? []).join(", ")}
              onChange={(e) =>
                onChange({
                  allowedTools: e.target.value
                    .split(",")
                    .map((t) => t.trim())
                    .filter(Boolean),
                })
              }
              placeholder="calculator, mock_search"
            />
          </Field>
          <Field label="Max retries">
            <Input
              type="number"
              value={config.maxRetries ?? ""}
              onChange={(e) => onChange({ maxRetries: num(e.target.value) })}
            />
          </Field>
          <Field label="Timeout (ms)">
            <Input
              type="number"
              value={config.timeoutMs ?? ""}
              onChange={(e) => onChange({ timeoutMs: num(e.target.value) })}
            />
          </Field>
          <Field label="Max cost (USD)">
            <Input
              type="number"
              step="0.01"
              value={config.maxCostUsd ?? ""}
              onChange={(e) => onChange({ maxCostUsd: num(e.target.value) })}
            />
          </Field>
          <Field label="Fallback model">
            <Select
              value={config.fallbackModel ?? ""}
              onChange={(e) => onChange({ fallbackModel: e.target.value })}
            >
              <option value="">none</option>
              <option value="cheap">cheap</option>
              <option value="strong">strong</option>
            </Select>
          </Field>
          <Field label="Mock fail first N calls (testing)">
            <Input
              type="number"
              value={config.failTimes ?? ""}
              onChange={(e) => onChange({ failTimes: num(e.target.value) })}
              placeholder="0"
            />
          </Field>
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <input
              type="checkbox"
              checked={Boolean(config.forceFailure)}
              onChange={(e) => onChange({ forceFailure: e.target.checked })}
            />
            Force mock failure (testing)
          </label>
        </>
      )}

      {type === "tool" && (
        <>
          <Field label="Tool name">
            <Select
              value={config.toolName ?? ""}
              onChange={(e) => onChange({ toolName: e.target.value })}
            >
              <option value="">— select —</option>
              <option value="calculator">calculator (read-only)</option>
              <option value="mock_search">mock_search (read-only)</option>
              <option value="mock_create_ticket">mock_create_ticket (side effect, idempotent)</option>
              <option value="mock_send_notification">
                mock_send_notification (side effect, needs reconciliation)
              </option>
            </Select>
          </Field>
          {config.toolName === "calculator" && (
            <Field label="Expression">
              <Input
                value={config.expression ?? ""}
                onChange={(e) => onChange({ expression: e.target.value })}
                placeholder="2 + 3 * 4"
              />
            </Field>
          )}
          {config.toolName === "mock_search" && (
            <Field label="Query">
              <Input
                value={config.query ?? ""}
                onChange={(e) => onChange({ query: e.target.value })}
                placeholder="compare langsmith and phoenix"
              />
            </Field>
          )}
          {config.toolName === "mock_create_ticket" && (
            <>
              <Field label="Title ({{field}} references upstream output)">
                <Input
                  value={String(config.title ?? "")}
                  onChange={(e) => onChange({ title: e.target.value })}
                  placeholder="Incident: {{incident}}"
                />
              </Field>
              <Field label="Severity">
                <Select
                  value={String(config.severity ?? "medium")}
                  onChange={(e) => onChange({ severity: e.target.value })}
                >
                  {["low", "medium", "high", "critical"].map((v) => (
                    <option key={v} value={v}>
                      {v}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Description">
                <Input
                  value={String(config.description ?? "")}
                  onChange={(e) => onChange({ description: e.target.value })}
                  placeholder="{{text}}"
                />
              </Field>
            </>
          )}
          {config.toolName === "mock_send_notification" && (
            <>
              <Field label="Recipient">
                <Input
                  value={String(config.recipient ?? "")}
                  onChange={(e) => onChange({ recipient: e.target.value })}
                  placeholder="oncall@example.com"
                />
              </Field>
              <Field label="Message">
                <Input
                  value={String(config.message ?? "")}
                  onChange={(e) => onChange({ message: e.target.value })}
                  placeholder="Ticket {{result.ticket_id}} opened"
                />
              </Field>
              <Field label="Simulate (demo)">
                <Select
                  value={String(config.simulate ?? "none")}
                  onChange={(e) => onChange({ simulate: e.target.value })}
                >
                  <option value="none">none</option>
                  <option value="lost_response">lost response (outcome unknown)</option>
                  <option value="transient_failure">transient failure (nothing sent)</option>
                </Select>
              </Field>
            </>
          )}
          <Field label="Timeout (ms)">
            <Input
              type="number"
              value={config.timeoutMs ?? ""}
              onChange={(e) => onChange({ timeoutMs: num(e.target.value) })}
            />
          </Field>
          <Field label="Max retries">
            <Input
              type="number"
              value={config.maxRetries ?? ""}
              onChange={(e) => onChange({ maxRetries: num(e.target.value) })}
            />
          </Field>
        </>
      )}

      {type === "router" && (
        <Field label="Condition / routing prompt">
          <Textarea
            value={config.condition ?? ""}
            onChange={(e) => onChange({ condition: e.target.value })}
            placeholder="Route to the agent if the query needs research…"
          />
        </Field>
      )}

      <span className="mt-2 text-[10px] text-muted-foreground">
        Node id: <code>{node.id}</code>
      </span>
    </aside>
  );
}
