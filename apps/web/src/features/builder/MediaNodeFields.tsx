import { Plus, X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { useCapabilities, useCredentials, verifiedModels } from "@/hooks/useCapabilities";
import type { DocumentField, DocumentMode, ResourceMode, WorkflowNodeConfig, WorkflowNodeType } from "@/types";

import { acceptKind, KindChip } from "@/features/media/modality";

import { MEDIA_ACCEPTS } from "./nodeMeta";
import { StepReadiness } from "./StepReadiness";

type Patch = (patch: Partial<WorkflowNodeConfig>) => void;

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <Label className="flex flex-col gap-1">
      <span>{label}</span>
      {children}
      {hint && <span className="text-2xs font-normal leading-snug text-subtle">{hint}</span>}
    </Label>
  );
}

const num = (v: string): number | undefined => (v === "" ? undefined : Number(v));

/** Names in the run's `input.artifacts` this step reads. */
function ArtifactNames({ type, config, onChange }: { type: WorkflowNodeType; config: WorkflowNodeConfig; onChange: Patch }) {
  const raw = config.artifacts;
  const text = Array.isArray(raw) ? raw.join(", ") : (raw ?? "");
  const set = (v: string) => {
    const names = v.split(",").map((s) => s.trim()).filter(Boolean);
    // retrieve takes a list; the others take one name (or a list, for several).
    onChange({ artifacts: type === "retrieve" || names.length > 1 ? names : (names[0] ?? "") });
  };
  return (
    <Field
      label="Reads artifacts"
      hint="Names in the run's input.artifacts, comma-separated. Empty reads every file attached to the run."
    >
      <Input value={text} onChange={(e) => set(e.target.value)} placeholder={type === "transcribe" ? "call" : "invoice"} />
      <span className="kind-media flex flex-wrap items-center gap-1 pt-0.5 text-2xs font-normal text-subtle">
        Accepts
        {MEDIA_ACCEPTS[type].map((k) => <KindChip key={k} kind={acceptKind(k)} tone="kind" />)}
        {type === "retrieve" && <span>searched through their text</span>}
      </span>
    </Field>
  );
}

/**
 * Where a step's model calls may run. free_only stays on Stagehand-hosted
 * models; byok_only uses your own key; auto uses hosted models and moves to
 * an authorized key of yours only when hosted capacity is exhausted.
 */
export function ResourceFields({ config, onChange }: { config: WorkflowNodeConfig; onChange: Patch }) {
  const creds = useCredentials();
  const mode = config.resourceMode ?? "free_only";
  const active = creds.filter((c) => c.status === "active");
  const pinned = config.credentialId ?? "";
  return (
    <fieldset className="flex flex-col gap-2 rounded-lg border border-border p-2.5">
      <legend className="px-1 text-xs text-muted-foreground">Where this step's model calls run</legend>
      <Field
        label="Resource mode"
        hint={
          mode === "free_only"
            ? "Free: only Stagehand-hosted local models, within your daily quota. Never uses a paid provider."
            : mode === "byok_only"
              ? "You pay: only your own provider key. Your provider bills you; Stagehand shows an estimate."
              : "Free first: hosted models, then your key only when hosted quota or capability runs out. Each switch is traced."
        }
      >
        <Select value={mode} onChange={(e) => onChange({ resourceMode: e.target.value as ResourceMode })}>
          <option value="free_only">Free (hosted local models)</option>
          <option value="byok_only">My provider key only</option>
          <option value="auto">Auto (hosted, then my key)</option>
        </Select>
      </Field>
      {mode !== "free_only" && (
        <Field
          label="Provider key"
          hint={active.length === 0 ? "No active keys: add one in Settings → Models and providers." : "Named here, or any key you marked for auto-routing."}
        >
          <Select value={pinned} onChange={(e) => onChange({ credentialId: e.target.value || undefined })}>
            <option value="">{mode === "auto" ? "Any key marked auto-route" : "Choose a key"}</option>
            {active.map((c) => (
              <option key={c.id} value={c.id}>
                {c.label} · {c.provider_name}
              </option>
            ))}
            {pinned && !active.some((c) => c.id === pinned) && <option value={pinned}>unavailable key (revoked?)</option>}
          </Select>
        </Field>
      )}
    </fieldset>
  );
}

function VisionModel({ config, onChange, keyName, label }: { config: WorkflowNodeConfig; onChange: Patch; keyName: "model" | "visionModel"; label: string }) {
  const caps = useCapabilities();
  const models = verifiedModels(caps, "image_understanding");
  const value = String(config[keyName] ?? "");
  return (
    <Field label={label} hint="Only models whose image understanding passed a recorded probe are listed.">
      <Select value={value} onChange={(e) => onChange({ [keyName]: e.target.value || undefined })}>
        <option value="">Choose automatically</option>
        {models.map((m) => (
          <option key={m} value={m}>{m}</option>
        ))}
        {value && !models.includes(value) && <option value={value}>{value} (not verified for images)</option>}
      </Select>
    </Field>
  );
}

const DOC_MODES: Record<DocumentMode, string> = {
  auto: "Text layer when present, OCR for scans",
  native: "Text layer only (fails on scans)",
  ocr: "Tesseract OCR on every page",
  vision: "A vision model reads page images",
  combined: "Text and vision both; disagreements go to review",
};

function FieldsEditor({ config, onChange }: { config: WorkflowNodeConfig; onChange: Patch }) {
  const fields: DocumentField[] = (config.fields ?? []).map((f) =>
    typeof f === "string" ? { name: f, type: "string" } : f,
  );
  const set = (i: number, patch: Partial<DocumentField>) =>
    onChange({ fields: fields.map((f, j) => (j === i ? { ...f, ...patch } : f)) });
  return (
    <fieldset className="flex flex-col gap-2 rounded-lg border border-border p-2.5">
      <legend className="px-1 text-xs text-muted-foreground">Fields to extract</legend>
      {fields.map((f, i) => (
        <div key={i} className="flex flex-col gap-1 border-b border-border/60 pb-2 last:border-0 last:pb-0">
          <div className="flex items-center gap-1.5">
            <Input aria-label={`Field ${i + 1} name`} className="h-8 flex-1 font-mono text-xs" value={f.name}
                   onChange={(e) => set(i, { name: e.target.value })} placeholder="invoice_number" />
            <Select aria-label={`Field ${i + 1} type`} className="h-8 w-24 text-xs" value={f.type ?? "string"}
                    onChange={(e) => set(i, { type: e.target.value as DocumentField["type"] })}>
              {["string", "number", "integer", "date", "boolean"].map((t) => (
                <option key={t} value={t}>{t}</option>
              ))}
            </Select>
            <Button size="icon" variant="ghost" className="size-8" aria-label={`Remove field ${f.name || i + 1}`}
                    onClick={() => onChange({ fields: fields.filter((_, j) => j !== i) })}>
              <X className="size-3.5" />
            </Button>
          </div>
          <Input aria-label={`Field ${i + 1} description`} className="h-8 text-xs" value={f.description ?? ""}
                 onChange={(e) => set(i, { description: e.target.value })} placeholder="what it is (helps the model)" />
        </div>
      ))}
      <Button size="sm" variant="ghost" className="w-fit" disabled={fields.length >= 30}
              onClick={() => onChange({ fields: [...fields, { name: "", type: "string", description: "" }] })}>
        <Plus className="size-3.5" /> Add field
      </Button>
      <span className="text-2xs leading-snug text-subtle">
        A field not printed in the document comes back null and sends the run to review; values are never invented to fill it.
      </span>
    </fieldset>
  );
}

/** Configuration for the four multimodal step types. */
export function MediaNodeFields({ type, config, onChange }: { type: WorkflowNodeType; config: WorkflowNodeConfig; onChange: Patch }) {
  return (
    <>
      <ArtifactNames type={type} config={config} onChange={onChange} />
      <StepReadiness type={type} config={config} />

      {type === "vision" && (
        <>
          <Field label="Question or instruction">
            <Textarea value={config.prompt ?? ""} onChange={(e) => onChange({ prompt: e.target.value })}
                      placeholder="What error code does this screenshot show?" />
          </Field>
          <VisionModel config={config} onChange={onChange} keyName="model" label="Vision model" />
          <div className="grid grid-cols-2 gap-2">
            <Field label="Max output tokens">
              <Input type="number" min={1} value={config.maxTokens ?? ""} onChange={(e) => onChange({ maxTokens: num(e.target.value) })} placeholder="256" />
            </Field>
            <Field label="Max pages">
              <Input type="number" min={1} max={8} value={String(config.maxPages ?? "")} onChange={(e) => onChange({ maxPages: num(e.target.value) })} placeholder="4" />
            </Field>
          </div>
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <input type="checkbox" checked={config.responseFormat !== undefined} disabled={typeof config.responseFormat === "object"}
                   onChange={(e) => onChange({ responseFormat: e.target.checked ? "json" : undefined })} />
            {typeof config.responseFormat === "object" ? "Structured output (JSON Schema from the template)" : "Structured output (JSON)"}
          </label>
          <ResourceFields config={config} onChange={onChange} />
        </>
      )}

      {type === "document" && (
        <>
          <Field label="Reading mode" hint={DOC_MODES[(config.mode as DocumentMode) ?? "auto"]}>
            <Select value={String(config.mode ?? "auto")} onChange={(e) => onChange({ mode: e.target.value as DocumentMode })}>
              {Object.keys(DOC_MODES).map((m) => (
                <option key={m} value={m}>{m}</option>
              ))}
            </Select>
          </Field>
          <FieldsEditor config={config} onChange={onChange} />
          {(config.mode === "vision" || config.mode === "combined") && (
            <VisionModel config={config} onChange={onChange} keyName="visionModel" label="Vision model" />
          )}
          <div className="grid grid-cols-2 gap-2">
            <Field label="Min OCR confidence">
              <Input type="number" min={0} max={100} value={String(config.minOcrConfidence ?? "")}
                     onChange={(e) => onChange({ minOcrConfidence: num(e.target.value) })} placeholder="60" />
            </Field>
            <Field label="Max pages">
              <Input type="number" min={1} max={8} value={String(config.maxPages ?? "")} onChange={(e) => onChange({ maxPages: num(e.target.value) })} placeholder="4" />
            </Field>
          </div>
          <ResourceFields config={config} onChange={onChange} />
        </>
      )}

      {type === "transcribe" && (
        <>
          <Field label="Language" hint="An ISO code such as en, or auto to detect.">
            <Input value={config.language ?? "auto"} onChange={(e) => onChange({ language: e.target.value.trim() || "auto" })} />
          </Field>
          <p className="rounded-md border border-border bg-surface-raised px-2.5 py-2 text-2xs leading-relaxed text-muted-foreground">
            Speech to text only (whisper.cpp, on Stagehand's hardware). Tone, emotion, speaker identity and non-speech
            sounds are not captured; downstream steps see the transcript and its timestamps.
          </p>
        </>
      )}

      {type === "retrieve" && (
        <>
          <Field label="Query" hint="{{field}} references upstream output.">
            <Textarea value={config.query ?? ""} onChange={(e) => onChange({ query: e.target.value })} placeholder="{{text}}" />
          </Field>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Results (top k)">
              <Input type="number" min={1} max={20} value={config.topK ?? ""} onChange={(e) => onChange({ topK: num(e.target.value) })} placeholder="4" />
            </Field>
            <Field label="Min score">
              <Input type="number" min={0} max={1} step={0.05} value={config.minScore ?? ""} onChange={(e) => onChange({ minScore: num(e.target.value) })} placeholder="0.3" />
            </Field>
          </div>
          <Field label="Search" hint="Library searches every file you own; run searches only this run's artifacts.">
            <Select value={config.scope ?? "run"} onChange={(e) => onChange({ scope: e.target.value as "run" | "library" })}>
              <option value="run">This run's artifacts</option>
              <option value="library">My whole library</option>
            </Select>
          </Field>
        </>
      )}
    </>
  );
}
