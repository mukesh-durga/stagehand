import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import type { RouterBranch, RouterCondition, WorkflowNodeConfig } from "@/types";

const OPS = [
  "eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in",
  "contains", "not_contains", "starts_with", "ends_with", "exists", "not_exists",
];

type Clause = { field: string; op: string; value?: unknown; ci?: boolean };

const isClause = (c: RouterCondition): c is Clause => "field" in c && "op" in c;

function parseValue(raw: string, op: string): unknown {
  if (op === "in" || op === "not_in") return raw.split(",").map((s) => s.trim()).filter(Boolean);
  const n = Number(raw);
  return raw.trim() !== "" && !Number.isNaN(n) ? n : raw;
}

function showValue(v: unknown): string {
  return Array.isArray(v) ? v.join(", ") : v == null ? "" : String(v);
}

/** One branch: a simple clause form, or raw JSON for compound conditions. */
function BranchRow({
  branch,
  onChange,
  onRemove,
}: {
  branch: RouterBranch;
  onChange: (b: RouterBranch) => void;
  onRemove: () => void;
}) {
  const [json, setJson] = useState(() => JSON.stringify(branch.condition, null, 1));
  const [jsonError, setJsonError] = useState<string | null>(null);
  const simple = isClause(branch.condition);
  const clause = simple ? (branch.condition as Clause) : null;
  const setClause = (patch: Partial<Clause>) =>
    onChange({ ...branch, condition: { ...(clause as Clause), ...patch } });

  return (
    <div className="flex flex-col gap-1 rounded-md border border-border p-2">
      <div className="flex items-center gap-1">
        <Input
          value={branch.id}
          onChange={(e) => onChange({ ...branch, id: e.target.value.replace(/[^\w-]/g, "") })}
          placeholder="branch id"
          aria-label="Branch id"
          className="h-7 text-xs"
        />
        <Button size="icon" variant="ghost" onClick={onRemove} title="Remove branch">
          <Trash2 className="h-3.5 w-3.5" />
        </Button>
      </div>
      {clause ? (
        <div className="grid grid-cols-2 gap-1">
          <Input
            value={clause.field}
            onChange={(e) => setClause({ field: e.target.value })}
            placeholder="json.label"
            aria-label="Condition field"
            className="h-7 min-w-0 text-xs"
          />
          <Select
            value={clause.op}
            onChange={(e) => setClause({ op: e.target.value })}
            aria-label="Condition operator"
            className="h-7 min-w-0 text-xs"
          >
            {OPS.map((o) => (
              <option key={o} value={o}>
                {o}
              </option>
            ))}
          </Select>
          {clause.op === "exists" || clause.op === "not_exists" ? null : (
            <Input
              value={showValue(clause.value)}
              onChange={(e) => setClause({ value: parseValue(e.target.value, clause.op) })}
              placeholder="value"
              aria-label="Condition value"
              className="col-span-2 h-7 text-xs"
            />
          )}
        </div>
      ) : (
        <Textarea
          value={json}
          className="font-mono text-[10px]"
          onChange={(e) => {
            setJson(e.target.value);
            try {
              onChange({ ...branch, condition: JSON.parse(e.target.value) as RouterCondition });
              setJsonError(null);
            } catch {
              setJsonError("invalid JSON");
            }
          }}
        />
      )}
      {jsonError && <span className="text-[10px] text-destructive">{jsonError}</span>}
      {clause && (
        <label className="flex items-center gap-1 text-[10px] text-muted-foreground">
          <input
            type="checkbox"
            checked={Boolean(clause.ci)}
            onChange={(e) => setClause({ ci: e.target.checked })}
          />
          case-insensitive
        </label>
      )}
    </div>
  );
}

/**
 * Router configuration: ordered branches with declarative conditions, an
 * optional default branch and the match mode. Connect each branch's handle on
 * the canvas to the node it should run. The server validates conditions.
 */
export function RouterEditor({
  config,
  onChange,
}: {
  config: WorkflowNodeConfig;
  onChange: (patch: Partial<WorkflowNodeConfig>) => void;
}) {
  const branches = config.branches ?? [];
  const setBranches = (next: RouterBranch[]) => onChange({ branches: next });

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <Label>Branches (evaluated in order)</Label>
        <Button
          size="sm"
          variant="outline"
          onClick={() =>
            setBranches([
              ...branches,
              { id: `branch${branches.length + 1}`, condition: { field: "json.label", op: "eq", value: "" } },
            ])
          }
        >
          <Plus className="h-3.5 w-3.5" /> Branch
        </Button>
      </div>
      {branches.length === 0 && (
        <span className="text-[10px] text-muted-foreground">
          No branches: this router passes data to every connected node.
        </span>
      )}
      {branches.map((b, i) => (
        <BranchRow
          key={i}
          branch={b}
          onChange={(nb) => setBranches(branches.map((x, j) => (j === i ? nb : x)))}
          onRemove={() => setBranches(branches.filter((_, j) => j !== i))}
        />
      ))}
      {branches.length > 0 && (
        <>
          <Label>Default branch (when nothing matches)</Label>
          <Select
            aria-label="Default branch (when nothing matches)"
            value={config.default ?? ""}
            onChange={(e) => onChange({ default: e.target.value || null })}
          >
            <option value="">— none (fail the run) —</option>
            {branches.map((b) => (
              <option key={b.id} value={b.id}>
                {b.id}
              </option>
            ))}
          </Select>
          <Label>Mode</Label>
          <Select
            aria-label="Router mode"
            value={config.mode ?? "first_match"}
            onChange={(e) => onChange({ mode: e.target.value as WorkflowNodeConfig["mode"] })}
          >
            <option value="first_match">first match</option>
            <option value="all_matches">all matches (fan out)</option>
          </Select>
        </>
      )}
    </div>
  );
}
