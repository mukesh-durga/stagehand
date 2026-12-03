import { MousePointerClick, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { selectableModels, useModelCatalog } from "@/hooks/useModelCatalog";
import { cn } from "@/lib/utils";
import type { ModelCatalog, ModelPolicy, WorkflowNodeConfig } from "@/types";

import type { BuilderNode } from "./graph";
import { MEDIA_NODE_TYPES, NODE_META } from "./nodeMeta";
import { AgentToolsEditor } from "./AgentToolsEditor";
import { MediaNodeFields, ResourceFields } from "./MediaNodeFields";
import { RoutingPolicyEditor } from "./RoutingPolicyEditor";
import { RouterEditor } from "./RouterEditor";

interface NodeConfigPanelProps {
  node: BuilderNode | null;
  onChange: (patch: Partial<WorkflowNodeConfig>) => void;
  onDelete: (id: string) => void;
}

/** The label wraps its control, so the control is named for assistive tech. */
function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <Label className="flex flex-col gap-1">
      <span>{label}</span>
      {children}
    </Label>
  );
}

export function NodeConfigPanel({ node, onChange, onDelete }: NodeConfigPanelProps) {
  const catalog = useModelCatalog();
  if (!node) {
    return (
      <aside className="panel hidden w-80 shrink-0 flex-col items-center justify-center gap-3 p-6 text-center 2xl:flex">
        <span className="flex size-10 items-center justify-center rounded-xl border border-border bg-surface-raised text-subtle shadow-e1">
          <MousePointerClick className="size-5" aria-hidden="true" />
        </span>
        <span className="text-sm font-medium text-foreground">Inspector</span>
        <span className="max-w-[14rem] text-xs leading-relaxed text-muted-foreground">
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
    <aside key={node.id} aria-label="Node configuration" className={cn("panel flex w-full shrink-0 animate-slide-in-right flex-col gap-4 overflow-auto p-4 lg:w-80", meta.kind)}>
      <div className="-mx-4 -mt-4 flex items-center gap-2.5 rounded-t-xl border-b border-kind/20 bg-kind/[0.08] px-4 py-3">
        <span className={cn("flex size-8 shrink-0 items-center justify-center rounded-lg ring-1 ring-inset", meta.chip)}>
          <meta.icon className="size-4" aria-hidden="true" />
        </span>
        <div className="flex min-w-0 flex-1 flex-col">
          <span className="index-label min-w-0"><b className="!text-kind">Inspector</b><span aria-hidden="true">/</span><span className="truncate" title={node.id}>{node.id}</span></span>
          <span className="truncate text-sm font-medium">{meta.label} node</span>
        </div>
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
          <AgentModelFields config={config} onChange={onChange} catalog={catalog} />
          {!config.model && (config.modelPolicy ?? "adaptive") === "adaptive" && (
            <RoutingPolicyEditor config={config} onChange={onChange} />
          )}
          <ResourceFields config={config} onChange={onChange} />
          <AgentToolsEditor config={config} onChange={onChange} />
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
          <Field label="Fallback model">
            <Select
              value={config.fallbackModel ?? ""}
              onChange={(e) => onChange({ fallbackModel: e.target.value || undefined })}
            >
              <option value="">none</option>
              <option value="cheap">cheap role{roleHint(catalog, "cheap")}</option>
              <option value="strong">strong role{roleHint(catalog, "strong")}</option>
              {selectableModels(catalog).map((g) => (
                <optgroup key={g.provider} label={g.provider}>
                  {g.models.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </optgroup>
              ))}
            </Select>
          </Field>
          {/* These triggers only exist in the deterministic mock provider; on
              real inference they would silently do nothing, so they are hidden. */}
          {catalog?.provider_mode === "mock" && (
            <fieldset className="flex flex-col gap-2 rounded-md border border-dashed border-border p-2">
              <legend className="px-1 text-xs text-muted-foreground">Mock provider testing</legend>
              <Field label="Fail the first N calls">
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
                Always fail
              </label>
            </fieldset>
          )}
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

      {type === "router" && <RouterEditor config={config} onChange={onChange} />}

      {MEDIA_NODE_TYPES.has(type) && <MediaNodeFields type={type} config={config} onChange={onChange} />}

      <span className="mt-2 text-[10px] text-muted-foreground">
        Node id: <code>{node.id}</code>
      </span>
    </aside>
  );
}

function roleHint(catalog: ModelCatalog | null, role: "cheap" | "strong"): string {
  const name = catalog?.roles[role];
  return name ? ` (${name})` : "";
}

/** Which model an agent calls: a policy (roles from GET /models) or an exact model. */
function AgentModelFields({
  config,
  onChange,
  catalog,
}: {
  config: WorkflowNodeConfig;
  onChange: (patch: Partial<WorkflowNodeConfig>) => void;
  catalog: ModelCatalog | null;
}) {
  const groups = selectableModels(catalog);
  const pinned = config.model ?? "";
  const num = (v: string): number | undefined => (v === "" ? undefined : Number(v));
  return (
    <>
      <Field label="Model">
        <Select
          value={pinned}
          onChange={(e) => onChange({ model: e.target.value || undefined })}
        >
          <option value="">Choose by policy</option>
          {groups.map((g) => (
            <optgroup key={g.provider} label={g.provider === "ollama" ? "Installed on Ollama" : g.provider}>
              {g.models.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </optgroup>
          ))}
          {pinned && !groups.some((g) => g.models.includes(pinned)) && (
            <option value={pinned}>{pinned} (not installed)</option>
          )}
        </Select>
      </Field>
      {pinned ? (
        <p className="-mt-2 text-xs text-muted-foreground">
          Every call goes to <span className="font-mono text-foreground">{pinned}</span>.
        </p>
      ) : (
        <Field label="Model policy">
          <Select
            value={config.modelPolicy ?? "adaptive"}
            onChange={(e) => onChange({ modelPolicy: e.target.value as ModelPolicy })}
          >
            <option value="cheap">cheap{roleHint(catalog, "cheap")}</option>
            <option value="strong">strong{roleHint(catalog, "strong")}</option>
            <option value="adaptive">adaptive (UCB chooses per call)</option>
          </Select>
        </Field>
      )}
      <div className="grid grid-cols-2 gap-2">
        <Field label="Max output tokens">
          <Input
            type="number"
            min={1}
            value={config.maxTokens ?? ""}
            onChange={(e) => onChange({ maxTokens: num(e.target.value) })}
            placeholder="512"
          />
        </Field>
        <Field label="Temperature">
          <Input
            type="number"
            min={0}
            max={2}
            step={0.1}
            value={config.temperature ?? ""}
            onChange={(e) => onChange({ temperature: num(e.target.value) })}
            placeholder="0.2"
          />
        </Field>
      </div>
      <label className="flex items-center gap-2 text-xs text-muted-foreground">
        <input
          type="checkbox"
          checked={config.responseFormat !== undefined}
          disabled={typeof config.responseFormat === "object"}
          onChange={(e) => onChange({ responseFormat: e.target.checked ? "json" : undefined })}
        />
        {typeof config.responseFormat === "object"
          ? "Structured output (JSON Schema from the template)"
          : "Structured output (JSON)"}
      </label>
    </>
  );
}
