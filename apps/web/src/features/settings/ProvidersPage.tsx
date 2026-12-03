import {
  Cable,
  Check,
  CircleDashed,
  FlaskConical,
  HardDrive,
  KeyRound,
  LockKeyhole,
  PlugZap,
  Receipt,
  RefreshCw,
  RotateCw,
  Server,
  ShieldCheck,
  Trash2,
  Wrench,
  X,
} from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { LoadingBlock } from "@/components/ui/loading";
import { PageHeader } from "@/components/ui/page-header";
import { Select } from "@/components/ui/select";
import { ErrorState } from "@/components/ui/states";
import { STATE_TONES, StatusDot, type ExecState } from "@/components/ui/status";
import { KindGlyph, type DataKind } from "@/features/media/modality";
import { useCapabilities } from "@/hooks/useCapabilities";
import {
  ApiError,
  createCredential,
  deleteCredential,
  discoverModels,
  getCredential,
  getModelCapabilities,
  getProviderCatalog,
  listCredentials,
  revokeCredential,
  rotateCredential,
  testCredential,
  updateCredential,
} from "@/lib/api";
import { cn } from "@/lib/utils";
import type {
  CapabilityState,
  ModelCapabilities,
  ModelCapabilityEntry,
  ModelRole,
  ProviderCatalogEntry,
  ProviderCredential,
} from "@/types";

/** Capability columns of the hosted matrix. `ids` are capability ids from GET /models/capabilities. */
const COLUMNS: { key: string; label: string; ids: string[]; kind?: DataKind; note?: string }[] = [
  { key: "text", label: "Text", ids: ["text_generation"], kind: "text" },
  { key: "vision", label: "Vision", ids: ["image_understanding"], kind: "image" },
  { key: "docs", label: "Documents", ids: ["text_extraction", "ocr"], kind: "pdf", note: "PDF text layer or OCR" },
  { key: "speech", label: "Speech", ids: ["audio_transcription"], kind: "audio", note: "transcription only" },
  { key: "embed", label: "Embeddings", ids: ["embedding"], kind: "vectors", note: "text only" },
  { key: "json", label: "JSON", ids: ["structured_output"], kind: "json" },
  { key: "tools", label: "Tools", ids: ["tool_calling"] },
];
const CAP_WORD: Record<string, string> = {
  text_generation: "text", image_understanding: "images", text_extraction: "PDF text", ocr: "OCR",
  audio_transcription: "speech", embedding: "embeddings", structured_output: "JSON", tool_calling: "tools",
};
const ROLE_WORD: Record<string, string> = { light: "light", strong: "strong", vision: "vision", embedding: "embeddings", eval: "judge" };

const ROLES: { id: ModelRole; label: string }[] = [
  { id: "light", label: "Light (cheap)" },
  { id: "strong", label: "Strong" },
  { id: "vision", label: "Vision" },
];

const STATE_STYLE: Record<CapabilityState, { cls: string; Icon: typeof Check; word: string }> = {
  verified: { cls: "text-success ring-success/30 bg-success/10", Icon: Check, word: "verified" },
  declared: { cls: "text-muted-foreground ring-border bg-surface-raised", Icon: CircleDashed, word: "declared" },
  simulated: { cls: "text-info ring-info/30 bg-info/10", Icon: CircleDashed, word: "simulated" },
  failed: { cls: "text-destructive ring-destructive/30 bg-destructive/10", Icon: X, word: "failed" },
};

/** A capability state, shown with an icon and a word (never colour alone). */
function CapState({ state, label }: { state: CapabilityState | undefined; label: string }) {
  if (!state) return null;
  const s = STATE_STYLE[state];
  return (
    <span title={`${label}: ${s.word}`} className={cn("inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 text-2xs ring-1 ring-inset", s.cls)}>
      <s.Icon className="size-3" aria-hidden="true" />
      {label}
      <span className="sr-only">: {s.word}</span>
    </span>
  );
}

/** One cell of the matrix: the state of each capability in the column, or a dash. */
function MatrixCell({ m, col }: { m: ModelCapabilityEntry; col: (typeof COLUMNS)[number] }) {
  const present = col.ids.filter((id) => m.capabilities[id]);
  if (present.length === 0) return <span className="text-border-strong" aria-label="not offered">–</span>;
  return (
    <span className="inline-flex flex-wrap items-center justify-center gap-1">
      {present.map((id) => {
        const s = STATE_STYLE[m.capabilities[id]];
        return (
          <span key={id} title={`${CAP_WORD[id] ?? id}: ${s.word}`}
                className={cn("inline-flex items-center gap-1 rounded-full ring-1 ring-inset", s.cls, col.ids.length > 1 ? "px-1.5 py-0.5 text-[10px]" : "size-5 justify-center")}>
            <s.Icon className="size-3" aria-hidden="true" />
            {col.ids.length > 1 && (CAP_WORD[id] ?? id)}
            <span className="sr-only">{col.ids.length > 1 ? `: ${s.word}` : `${CAP_WORD[id] ?? id}: ${s.word}`}</span>
          </span>
        );
      })}
    </span>
  );
}

const sizeOf = (m: ModelCapabilityEntry): string | null => {
  const b = m.resources.size_bytes ?? m.resources.model_file_bytes;
  return typeof b === "number" ? (b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.round(b / 1e6)} MB`) : typeof m.resources.version === "string" ? m.resources.version.replace(/^tesseract /, "v") : null;
};

/** Hosted models and processors as a comparison matrix: one row each, one column per capability. */
function CapabilityMatrix({ caps }: { caps: ModelCapabilities }) {
  const groups = [
    { title: "Models", hint: "run on Ollama", rows: caps.models.filter((m) => m.kind === "model") },
    { title: "Processors", hint: "deterministic tools, no model", rows: caps.models.filter((m) => m.kind === "processor") },
  ].filter((g) => g.rows.length > 0);
  return (
    <div className="-mx-5 overflow-x-auto px-5" tabIndex={0} role="region" aria-label="Model capabilities" data-scroll-x>
      <table className="w-full min-w-[760px] border-separate border-spacing-0 text-left text-xs">
        <thead>
          <tr className="kind-media text-muted-foreground">
            <th scope="col" className="left-0 z-10 border-b border-border py-2 pr-3 font-medium max-lg:sticky max-lg:bg-surface">Model or processor</th>
            <th scope="col" className="border-b border-border px-2 py-2 font-medium">Role</th>
            {COLUMNS.map((c) => (
              <th key={c.key} scope="col" className="border-b border-border px-2 py-2 text-center font-medium" title={c.note}>
                <span className="inline-flex flex-col items-center gap-1">
                  {c.kind ? <KindGlyph kind={c.kind} className="text-kind" /> : <Wrench className="size-3.5 text-kind" aria-hidden="true" />}
                  {c.label}
                </span>
              </th>
            ))}
            <th scope="col" className="border-b border-border py-2 pl-2 text-right font-medium">Status</th>
          </tr>
        </thead>
        {groups.map((g) => (
          <tbody key={g.title}>
            <tr>
              <th scope="rowgroup" colSpan={COLUMNS.length + 3} className="left-0 pb-1 pt-4 text-left max-lg:sticky max-lg:bg-surface">
                <span className="index-label"><b>{g.title}</b><span aria-hidden="true">/</span>{g.hint}</span>
              </th>
            </tr>
            {g.rows.map((m) => (
              <tr key={m.model} className="group">
                <th scope="row" className="left-0 z-10 border-b border-border/50 py-2 pr-3 text-left font-normal group-hover:bg-surface-raised max-lg:sticky max-lg:bg-surface">
                  <span className="font-mono text-foreground">{m.model}</span>
                  <span className="block text-2xs text-subtle">{[m.provider, sizeOf(m), m.context_length ? `${Math.round(m.context_length / 1000)}k context` : null].filter(Boolean).join(" · ")}</span>
                </th>
                <td className="border-b border-border/50 px-2 py-2 group-hover:bg-surface-raised">
                  {m.roles.length > 0
                    ? <span className="flex flex-wrap gap-1">{m.roles.map((r) => <Badge key={r} variant="violet">{ROLE_WORD[r] ?? r}</Badge>)}</span>
                    : <span className="text-subtle" title="No routing role is assigned to this entry.">—</span>}
                </td>
                {COLUMNS.map((c) => (
                  <td key={c.key} className="border-b border-border/50 px-2 py-2 text-center group-hover:bg-surface-raised"><MatrixCell m={m} col={c} /></td>
                ))}
                <td className="border-b border-border/50 py-2 pl-2 text-right group-hover:bg-surface-raised">
                  {m.available ? <Badge variant="success">available</Badge> : <Badge variant="muted">not loaded</Badge>}
                </td>
              </tr>
            ))}
          </tbody>
        ))}
      </table>
    </div>
  );
}

function HostedModels() {
  const [caps, setCaps] = useState<ModelCapabilities | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    getModelCapabilities().then(setCaps).catch(() => setError(true));
  }, []);
  return (
    <Card id="hosted" className="scroll-mt-24">
      <CardHeader className="flex-row flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1.5">
          <span className="index-label"><b>01</b><span aria-hidden="true">/</span>Free</span>
          <CardTitle className="text-base text-foreground">Stagehand-hosted models</CardTitle>
        </div>
        <Badge variant="success">Free · daily quota</Badge>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        <p className="max-w-3xl text-muted-foreground">
          Open models and processors on Stagehand's own hardware. A capability is <b className="font-medium text-foreground">verified</b> only
          after a recorded probe of a real call passed; <b className="font-medium text-foreground">declared</b> means the
          runtime reports it but it was not probed, so steps that need it will not use that model.
        </p>
        <ul className="flex flex-wrap gap-x-4 gap-y-1 text-2xs text-subtle" aria-label="Capability states">
          {(Object.keys(STATE_STYLE) as CapabilityState[]).filter((k) => k !== "simulated" || caps?.models.some((m) => Object.values(m.capabilities).includes("simulated"))).map((k) => {
            const s = STATE_STYLE[k];
            return (
              <li key={k} className="inline-flex items-center gap-1.5">
                <span className={cn("inline-flex size-4 items-center justify-center rounded-full ring-1 ring-inset", s.cls)}><s.Icon className="size-2.5" aria-hidden="true" /></span>
                <span><span className="text-muted-foreground">{s.word}</span>: {caps?.states[k] ?? ""}</span>
              </li>
            );
          })}
        </ul>
        {error && <span role="alert" className="text-destructive">Could not load model capabilities.</span>}
        {!caps && !error && <LoadingBlock label="Loading model capabilities" rows={4} />}
        {caps && caps.workers_reporting === 0 && (
          <span className="text-warning">No worker is reporting capabilities right now; runs will queue until one starts.</span>
        )}
        {caps && caps.models.length > 0 && <CapabilityMatrix caps={caps} />}
        <p className="text-2xs leading-relaxed text-subtle">
          Speech is transcription only: tone, emotion and speakers are not analysed. Embeddings are text embeddings: images and audio are
          searched through their extracted or transcribed text, not through cross-modal vectors.
        </p>
      </CardContent>
    </Card>
  );
}

/** The server sends only the last 4 characters ("…3a91"), or a word. */
function keyHint(hint: string | null): string {
  if (!hint || hint === "none") return "no key";
  if (hint === "set") return "key set";
  if (hint === "revoked") return "key wiped";
  return `key ${hint}`;
}

/** Poll a credential until its last test changes (the worker runs the test). */
async function waitForTest(id: string, since: string | null, tries = 20): Promise<ProviderCredential> {
  let cred = await getCredential(id);
  for (let i = 0; i < tries && cred.last_test.at === since; i++) {
    await new Promise((r) => setTimeout(r, 1500));
    cred = await getCredential(id);
  }
  return cred;
}

/**
 * How each integration was checked (docs/multimodal/README.md, "Limitations").
 * No paid provider was ever called: the hosted providers' adapters are tested
 * against an emulator, and live connectivity was verified only for an
 * OpenAI-compatible endpoint (a local Ollama /v1).
 */
const EVIDENCE: Record<string, { variant: "info" | "success"; label: string; detail: string }> = {
  openai: { variant: "info", label: "emulator-tested", detail: "Adapter tested against an emulator of this API. Not yet verified against the live service." },
  anthropic: { variant: "info", label: "emulator-tested", detail: "Adapter tested against an emulator of this API. Not yet verified against the live service." },
  gemini: { variant: "info", label: "emulator-tested", detail: "Adapter tested against an emulator of this API. Not yet verified against the live service." },
  openai_compatible: { variant: "success", label: "verified live, local endpoint", detail: "Verified end to end against a local OpenAI-compatible server (Ollama /v1)." },
};
const MONOGRAM: Record<string, string> = { openai: "OA", anthropic: "AN", gemini: "GM", openai_compatible: "API" };

/** A text monogram, not a logo: provider marks are their owners' trademarks. */
function Monogram({ provider, className }: { provider: string; className?: string }) {
  return (
    <span aria-hidden="true" className={cn("flex size-9 shrink-0 items-center justify-center rounded-lg border border-border-strong bg-surface-raised font-mono text-[10px] font-medium tracking-wider text-muted-foreground shadow-e1", className)}>
      {MONOGRAM[provider] ?? provider.slice(0, 2).toUpperCase()}
    </span>
  );
}

function Section({ title, children, className }: { title: string; children: React.ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-col gap-2.5 border-t border-border px-5 py-4", className)}>
      <span className="eyebrow">{title}</span>
      {children}
    </div>
  );
}

function ConnectionCard({ cred, onChange, onRemoved }: {
  cred: ProviderCredential;
  onChange: (c: ProviderCredential) => void;
  onRemoved: (id: string) => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [rotateOpen, setRotateOpen] = useState(false);
  const [confirm, setConfirm] = useState<"revoke" | "remove" | null>(null);
  const [newKey, setNewKey] = useState("");
  const [probe, setProbe] = useState("");
  const [probeConsent, setProbeConsent] = useState(false);
  const [limit, setLimit] = useState(cred.daily_spend_limit_usd?.toString() ?? "");
  const active = cred.status === "active";
  const models = cred.models.models ?? [];

  const act = async (name: string, fn: () => Promise<ProviderCredential | void>) => {
    setBusy(name);
    setError(null);
    try {
      const c = await fn();
      if (c) onChange(c);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Request failed.");
    } finally {
      setBusy(null);
    }
  };

  const test = () => act("test", async () => {
    await testCredential(cred.id);
    return waitForTest(cred.id, cred.last_test.at);
  });
  const discover = () => act("discover", async () => {
    const names = probe.split(",").map((s) => s.trim()).filter(Boolean).slice(0, 3);
    await discoverModels(cred.id, probeConsent ? names : []);
    return waitForTest(cred.id, cred.last_test.at, names.length ? 60 : 20);
  });
  const probes = cred.models.probes ?? {};
  const checking = busy === "test" || busy === "discover";
  const conn: { state: ExecState; word: string } = checking ? { state: "running", word: busy === "test" ? "testing…" : "discovering…" }
    : cred.last_test.status === "ok" ? { state: "completed", word: "connected" }
    : cred.last_test.status === "failed" ? { state: "failed", word: "failed" }
    : { state: "idle", word: "not tested" };

  return (
    <article data-testid="connection-card" aria-label={`${cred.label}, ${cred.provider_name}`}
             className={cn("overflow-hidden rounded-xl border border-border bg-surface-raised/60 shadow-e1 transition-opacity duration-base", !active && "opacity-70")}>
      <header className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
        <div className="flex min-w-0 items-center gap-3">
          <Monogram provider={cred.provider} />
          <div className="flex min-w-0 flex-col">
            <span className="truncate text-sm font-medium text-foreground">{cred.label}</span>
            <span className="truncate text-xs text-muted-foreground">
              {cred.provider_name}
              {cred.base_url ? <> · <span className="font-mono">{cred.base_url.replace(/^https?:\/\//, "")}</span></> : null}
            </span>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant="outline" className="font-mono"><LockKeyhole className="size-3" aria-hidden="true" />yours · {keyHint(cred.secret_hint)}</Badge>
          {active ? <Badge variant="success">active</Badge> : <Badge variant="destructive">{cred.status}</Badge>}
        </div>
      </header>

      <Section title="Connection">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 flex-col gap-0.5 text-xs" role="status">
            <span className={cn("flex items-center gap-2 font-medium", STATE_TONES[conn.state].text)}>
              <StatusDot state={conn.state} className="size-2" />
              {conn.word}
              {!checking && cred.last_test.status === "ok" && cred.last_test.latency_ms != null && (
                <span className="font-mono font-normal text-muted-foreground">{cred.last_test.latency_ms} ms</span>
              )}
            </span>
            {!checking && cred.last_test.detail && <span className="text-muted-foreground">{cred.last_test.detail}</span>}
            {!checking && cred.last_test.at && <span className="text-2xs text-subtle">checked {new Date(cred.last_test.at).toLocaleString()} by a worker</span>}
            {!checking && !cred.last_test.status && <span className="text-muted-foreground">Nothing has been sent to this provider yet.</span>}
          </div>
          {active && (
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="outline" onClick={() => void test()} loading={busy === "test"} disabled={busy !== null}>
                <PlugZap className="size-3.5" /> Test connection
              </Button>
              <Button size="sm" variant="outline" onClick={() => void discover()} loading={busy === "discover"} disabled={busy !== null}>
                <RefreshCw className="size-3.5" /> Discover models
              </Button>
            </div>
          )}
        </div>
        {EVIDENCE[cred.provider] && (
          <span className="flex items-start gap-1.5 text-2xs leading-relaxed text-subtle">
            <FlaskConical className="mt-px size-3 shrink-0" aria-hidden="true" /> {EVIDENCE[cred.provider].detail}
          </span>
        )}
        {error && <span role="alert" className="text-xs text-destructive">{error}</span>}
      </Section>

      {active && (
        <Section title={`Default models${models.length ? ` · ${models.length} discovered` : ""}`}>
          <div className="grid gap-2 sm:grid-cols-3">
            {ROLES.map((r) => (
              <Label key={r.id} className="flex flex-col gap-1 text-xs">
                <span>{r.label} model</span>
                <Input
                  list={`models-${cred.id}`}
                  className="font-mono text-xs"
                  defaultValue={cred.default_models[r.id] ?? ""}
                  placeholder={models[0]?.id ?? "model id"}
                  onBlur={(e) => {
                    const v = e.target.value.trim() || null;
                    if (v !== (cred.default_models[r.id] ?? null)) {
                      void act("models", () => updateCredential(cred.id, { default_models: { ...cred.default_models, [r.id]: v } }));
                    }
                  }}
                />
              </Label>
            ))}
            <datalist id={`models-${cred.id}`}>
              {models.slice(0, 200).map((m) => (
                <option key={m.id} value={m.id} />
              ))}
            </datalist>
          </div>
          <span className="text-2xs text-subtle">
            Discovered models are <b className="font-medium text-muted-foreground">declared</b> until a probe passes: media steps use a model on this key only once its capability is verified.
          </span>
          {Object.keys(probes).length > 0 && (
            <div className="flex flex-col gap-1.5 text-xs">
              {Object.entries(probes).map(([m, p]) => (
                <div key={m} className="flex flex-wrap items-center gap-1.5">
                  <span className="font-mono">{m}</span>
                  {Object.entries(p.results).map(([cap, r]) => (
                    <CapState key={cap} state={r.passed ? "verified" : "failed"} label={cap.replace(/_/g, " ")} />
                  ))}
                </div>
              ))}
            </div>
          )}
          <details className="rounded-lg border border-border bg-surface-sunken px-3 py-2 text-xs">
            <summary className="cursor-pointer select-none text-muted-foreground">Probe capabilities (optional, may be charged by your provider)</summary>
            <div className="mt-2 flex flex-col gap-2">
              <Label className="flex flex-col gap-1">
                <span>Models to probe (up to 3, comma-separated)</span>
                <Input value={probe} onChange={(e) => setProbe(e.target.value)} placeholder="gpt-4o-mini" />
              </Label>
              <label className="flex items-start gap-2 text-muted-foreground">
                <input type="checkbox" className="mt-0.5" checked={probeConsent} onChange={(e) => setProbeConsent(e.target.checked)} />
                Send a few tiny test requests (text, JSON, one image) through my key. My provider may bill them.
              </label>
              <span className="text-subtle">Then press Discover models. Only a passed probe marks a capability verified.</span>
            </div>
          </details>
        </Section>
      )}

      {active && (
        <Section title="Routing and spend">
          <div className="grid gap-3 sm:grid-cols-[1fr_auto] sm:items-start">
            <label className="flex items-start gap-2.5 text-xs leading-relaxed">
              <input type="checkbox" className="mt-0.5" checked={cred.auto_route}
                     onChange={(e) => void act("auto", () => updateCredential(cred.id, { auto_route: e.target.checked }))} />
              <span>
                Allow steps in <b className="font-medium">auto</b> mode to use this key when hosted quota runs out
                <span className="block text-2xs text-subtle">Off by default. Steps in free mode never use a key, and every switch is written to the trace.</span>
              </span>
            </label>
            <Label className="flex flex-col gap-1 text-xs">
              <span>Daily spend limit (USD)</span>
              <Input className="h-8 w-36 font-mono" type="number" min={0} step="0.01" value={limit} placeholder="no limit"
                     onChange={(e) => setLimit(e.target.value)}
                     onBlur={() => {
                       const v = limit.trim() === "" ? null : Number(limit);
                       if (v !== cred.daily_spend_limit_usd) void act("limit", () => updateCredential(cred.id, { daily_spend_limit_usd: v }));
                     }} />
            </Label>
          </div>
          <span className="text-2xs text-subtle">{cred.spend_limit_note}</span>
        </Section>
      )}

      <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-border bg-surface-sunken/60 px-5 py-2.5 text-2xs text-subtle">
        <span className="flex items-center gap-1.5"><Receipt className="size-3" aria-hidden="true" />{cred.billing}</span>
        <span className="flex flex-wrap items-center gap-1">
          {active && (
            <>
              <Button size="sm" variant="ghost" onClick={() => setRotateOpen(true)} disabled={busy !== null}>
                <RotateCw className="size-3.5" aria-hidden="true" /> Rotate key
              </Button>
              <Button size="sm" variant="ghost" className="text-destructive" disabled={busy !== null} onClick={() => setConfirm("revoke")}>
                Revoke
              </Button>
            </>
          )}
          <Button size="sm" variant="ghost" className="text-destructive" disabled={busy !== null} onClick={() => setConfirm("remove")}>
            <Trash2 className="size-3.5" aria-hidden="true" /> Remove
          </Button>
        </span>
      </footer>

      <ConfirmDialog
        open={confirm === "revoke"}
        onClose={() => setConfirm(null)}
        title={`Revoke "${cred.label}"?`}
        description="The stored key is wiped at once. Steps using it stop working until you add a key again."
        confirmLabel="Revoke key"
        onConfirm={() => { setConfirm(null); void act("revoke", () => revokeCredential(cred.id)); }}
      />
      <ConfirmDialog
        open={confirm === "remove"}
        onClose={() => setConfirm(null)}
        title={`Remove "${cred.label}"?`}
        description="The connection and its stored key are deleted and cannot be recovered."
        confirmLabel="Remove connection"
        onConfirm={() => { setConfirm(null); void act("delete", async () => { await deleteCredential(cred.id); onRemoved(cred.id); }); }}
      />
      <Dialog
        open={rotateOpen}
        onClose={() => { setRotateOpen(false); setNewKey(""); }}
        title="Rotate key"
        description="The new key replaces the old one immediately; the old ciphertext is discarded."
        footer={
          <Button size="sm" disabled={newKey.length < 8 || busy !== null} loading={busy === "rotate"}
                  onClick={() => void act("rotate", async () => {
                    const c = await rotateCredential(cred.id, newKey);
                    setNewKey("");
                    setRotateOpen(false);
                    return c;
                  })}>
            Rotate
          </Button>
        }
      >
        <Label className="flex flex-col gap-1 text-sm">
          <span>New API key</span>
          <Input type="password" autoComplete="off" spellCheck={false} value={newKey} onChange={(e) => setNewKey(e.target.value)} />
        </Label>
      </Dialog>
    </article>
  );
}

function AddCredential({ catalog, provider, setProvider, onCreated }: {
  catalog: ProviderCatalogEntry[]; provider: string; setProvider: (p: string) => void; onCreated: (c: ProviderCredential) => void;
}) {
  const [label, setLabel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [autoRoute, setAutoRoute] = useState(false);
  const [limit, setLimit] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const spec = catalog.find((c) => c.provider === provider);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const c = await createCredential({
        provider,
        label: label.trim() || spec?.name || provider,
        api_key: apiKey || undefined,
        base_url: spec?.custom_base_url ? baseUrl.trim() : undefined,
        auto_route: autoRoute,
        daily_spend_limit_usd: limit.trim() === "" ? null : Number(limit),
      });
      setApiKey(""); // the key leaves the browser's memory as soon as it is stored
      setLabel("");
      setBaseUrl("");
      onCreated(c);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save the key.");
    } finally {
      setBusy(false);
    }
  };

  if (catalog.length > 0 && !catalog.some((c) => c.available)) {
    return (
      <p className="text-sm text-muted-foreground">
        This deployment has not configured credential storage, so personal keys cannot be added here.
      </p>
    );
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3 text-sm" autoComplete="off">
      <div className="grid gap-3 sm:grid-cols-2">
        <Label className="flex flex-col gap-1">
          <span>Provider</span>
          <Select value={provider} onChange={(e) => setProvider(e.target.value)}>
            {catalog.map((c) => (
              <option key={c.provider} value={c.provider}>{c.name}</option>
            ))}
          </Select>
        </Label>
        <Label className="flex flex-col gap-1">
          <span>Name</span>
          <Input value={label} onChange={(e) => setLabel(e.target.value)} placeholder={spec?.name ?? "My key"} maxLength={60} />
        </Label>
        {spec?.custom_base_url && (
          <Label className="flex flex-col gap-1 sm:col-span-2">
            <span>Endpoint URL</span>
            <Input className="font-mono" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="https://my-endpoint.example/v1" required />
            <span className="text-2xs font-normal text-subtle">Addresses on the server itself or a private network are accepted only on self-hosted installs.</span>
          </Label>
        )}
        <Label className="flex flex-col gap-1 sm:col-span-2">
          <span>API key{spec && !spec.key_required ? " (optional)" : ""}</span>
          <Input type="password" autoComplete="off" spellCheck={false} value={apiKey} onChange={(e) => setApiKey(e.target.value)}
                 required={spec?.key_required} placeholder="pasted once; never shown again" />
        </Label>
        <Label className="flex flex-col gap-1">
          <span>Daily spend limit (USD, optional)</span>
          <Input type="number" min={0} step="0.01" value={limit} onChange={(e) => setLimit(e.target.value)} placeholder="no limit" />
        </Label>
        <label className="flex items-center gap-2 self-end pb-2 text-xs text-muted-foreground">
          <input type="checkbox" checked={autoRoute} onChange={(e) => setAutoRoute(e.target.checked)} />
          Allow auto mode to use this key when hosted quota runs out
        </label>
      </div>
      {spec && (
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-subtle">
          <span className="flex items-center gap-1.5"><Receipt className="size-3" aria-hidden="true" />{spec.billing}</span>
          <span>Saving a key sends nothing to the provider. Nothing is charged until a step you configure uses it.</span>
        </span>
      )}
      {error && <span role="alert" className="text-xs text-destructive">{error}</span>}
      <Button type="submit" className="w-fit" loading={busy}>Save key</Button>
    </form>
  );
}

function Lane({ icon, tag, tone, title, body, foot, href }: {
  icon: React.ReactNode; tag: string; tone: "success" | "violet" | "muted"; title: string; body: string; foot: React.ReactNode; href: string;
}) {
  return (
    <a href={href} className="group flex min-w-0 flex-col gap-2 px-5 py-4 transition-colors duration-fast hover:bg-surface-raised/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-violet/60">
      <span className="flex items-center justify-between gap-2">
        <span className="flex size-8 items-center justify-center rounded-lg border border-border bg-surface-raised text-accent-foreground shadow-e1 [&_svg]:size-4">{icon}</span>
        <Badge variant={tone}>{tag}</Badge>
      </span>
      <span className="text-sm font-medium text-foreground">{title}</span>
      <span className="text-xs leading-relaxed text-muted-foreground">{body}</span>
      <span className="mt-auto pt-1 font-mono text-2xs text-subtle">{foot}</span>
    </a>
  );
}

export function ProvidersPage() {
  const [catalog, setCatalog] = useState<ProviderCatalogEntry[]>([]);
  const [creds, setCreds] = useState<ProviderCredential[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [provider, setProvider] = useState("openai");
  const caps = useCapabilities();

  const load = useCallback(async () => {
    setError(null);
    try {
      const [cat, cs] = await Promise.all([getProviderCatalog(), listCredentials()]);
      setCatalog(cat);
      setCreds(cs);
      setProvider((p) => (cat.some((c) => c.provider === p) ? p : (cat[0]?.provider ?? p)));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load providers.");
      setCreds((c) => c ?? []);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const replace = (c: ProviderCredential) => setCreds((xs) => xs?.map((x) => (x.id === c.id ? c : x)) ?? [c]);
  const activeKeys = creds?.filter((c) => c.status === "active").length ?? 0;
  const hosted = caps?.models ?? [];
  const pick = (p: string) => {
    setProvider(p);
    document.getElementById("connect")?.scrollIntoView({ behavior: "smooth", block: "center" });
  };

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      <PageHeader
        section="Operate" label="Models and providers" title="Models and providers"
        description={<>
          Workflows run on Stagehand-hosted local models by default, within a free daily quota. You can also connect
          your own provider key: steps use it only when you choose it (a step's provider key, or auto mode on a key
          you allowed), and Stagehand never falls back to the platform's credentials when yours fails.
        </>}
      />

      {error && <ErrorState title="Could not load providers" message={error} onRetry={() => void load()} />}

      {/* Where a model call can run, and who pays for it. */}
      <nav aria-label="Where a model call can run" className="panel grid divide-border overflow-hidden sm:grid-cols-2 sm:max-lg:[&>*:nth-child(n+3)]:border-t sm:max-lg:[&>*:nth-child(even)]:border-l max-sm:divide-y lg:grid-cols-4 lg:divide-x">
        <Lane href="#hosted" icon={<Server />} tag="free" tone="success" title="Stagehand-hosted"
              body="Open models on Stagehand's own hardware. No per-call charge; a daily quota keeps the shared hardware available."
              foot={caps ? `${hosted.filter((m) => m.kind === "model" && m.available).length} models · ${hosted.filter((m) => m.kind === "processor" && m.available).length} processors available` : "checking…"} />
        <Lane href="#keys" icon={<KeyRound />} tag="you pay your provider" tone="violet" title="Your provider key"
              body="OpenAI, Anthropic or Gemini on your own account. Used only by steps you point at it; your provider bills you."
              foot={creds ? `${activeKeys} active ${activeKeys === 1 ? "key" : "keys"}` : "checking…"} />
        <Lane href="#connect" icon={<Cable />} tag="your endpoint" tone="muted" title="Your own endpoint"
              body="Any OpenAI-compatible server, such as vLLM or Ollama. Local addresses are accepted only on self-hosted installs."
              foot="OpenAI-compatible API" />
        <Lane href="#self-host" icon={<HardDrive />} tag="your hardware" tone="muted" title="Self-hosted Stagehand"
              body="The whole stack on your own machine with Docker Compose. You choose the models and the limits."
              foot="docs/deployment/self-hosting.md" />
      </nav>

      <HostedModels />

      <Card id="keys" className="scroll-mt-24">
        <CardHeader className="flex-row flex-wrap items-start justify-between gap-3">
          <div className="flex flex-col gap-1.5">
            <span className="index-label"><b>02</b><span aria-hidden="true">/</span>You pay your provider</span>
            <CardTitle className="text-base text-foreground">Your provider keys</CardTitle>
          </div>
          <Badge variant="violet">never used unless a step asks</Badge>
        </CardHeader>
        <CardContent className="flex flex-col gap-5">
          <p className="flex items-start gap-2 text-xs leading-relaxed text-muted-foreground">
            <ShieldCheck className="mt-0.5 size-4 shrink-0 text-success" aria-hidden="true" />
            Keys are sealed with a public key on receipt; only workers hold the private key, so the API that stored a key
            cannot read it back. No page, response, trace, queue message or log ever contains it, and it is never kept
            in this browser.
          </p>

          <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4" aria-label="Supported providers">
            {catalog.map((c) => {
              const n = creds?.filter((x) => x.provider === c.provider && x.status === "active").length ?? 0;
              const ev = EVIDENCE[c.provider];
              return (
                <li key={c.provider} className={cn("flex flex-col gap-2.5 rounded-xl border bg-surface-sunken/60 p-3.5 transition-colors duration-base", n > 0 ? "border-violet/35" : "border-border")}>
                  <span className="flex items-center gap-2.5">
                    <Monogram provider={c.provider} className="size-8" />
                    <span className="flex min-w-0 flex-col">
                      <span className="truncate text-sm font-medium text-foreground">{c.name}</span>
                      <span className="truncate font-mono text-2xs text-subtle">{c.base_url ? c.base_url.replace(/^https?:\/\//, "") : "your URL"}</span>
                    </span>
                  </span>
                  {ev && <Badge variant={ev.variant} className="w-fit" title={ev.detail}><FlaskConical className="size-3" aria-hidden="true" />{ev.label}</Badge>}
                  <span className="text-2xs leading-relaxed text-subtle">{c.billing}</span>
                  <span className="mt-auto flex items-center justify-between gap-2 pt-1">
                    <span className={cn("flex items-center gap-1.5 text-2xs", n > 0 ? "text-success" : "text-subtle")}>
                      <StatusDot state={n > 0 ? "completed" : "idle"} className="size-1.5" />{n > 0 ? `${n} connected` : "not connected"}
                    </span>
                    <Button size="xs" variant="outline" disabled={!c.available} onClick={() => pick(c.provider)}>Connect</Button>
                  </span>
                </li>
              );
            })}
          </ul>
          <p className="-mt-2 text-2xs leading-relaxed text-subtle">
            "Emulator-tested" means the adapter passed its tests against a local emulator of that provider's API. No paid provider was called
            while building Stagehand, so treat the first live connection test as the real check.
          </p>

          {creds === null ? (
            <LoadingBlock label="Loading your keys" rows={2} />
          ) : creds.length === 0 ? (
            <span className="rounded-xl border border-dashed border-border px-4 py-5 text-center text-sm text-muted-foreground">No keys connected.</span>
          ) : (
            <div className="flex flex-col gap-3">
              {creds.map((c) => (
                <ConnectionCard key={c.id} cred={c} onChange={replace} onRemoved={(id) => setCreds((xs) => xs?.filter((x) => x.id !== id) ?? null)} />
              ))}
            </div>
          )}

          <div id="connect" className="scroll-mt-24 rounded-xl border border-border bg-surface-sunken/60 p-4">
            <h3 className="mb-3 text-sm font-medium text-foreground">Connect a provider</h3>
            <AddCredential catalog={catalog} provider={provider} setProvider={setProvider} onCreated={(c) => setCreds((xs) => [c, ...(xs ?? [])])} />
          </div>
        </CardContent>
      </Card>

      <Card id="self-host" className="scroll-mt-24">
        <CardHeader>
          <span className="index-label"><b>03</b><span aria-hidden="true">/</span>Your hardware</span>
          <CardTitle className="text-base text-foreground">Run Stagehand yourself</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2 text-sm text-muted-foreground">
          <p className="max-w-3xl">
            The API, worker, Postgres, Redis and ClickHouse run on one machine with Docker Compose, and models run in
            Ollama on the same machine; you choose the limits. See{" "}
            <code className="text-foreground">docs/deployment/self-hosting.md</code>.
          </p>
          <pre tabIndex={0} role="region" aria-label="Self-hosting commands"
               className="overflow-x-auto rounded-lg border border-border bg-surface-sunken px-3 py-2 font-mono text-xs text-foreground">
{`git clone <your fork> && cd stagehand
cp .env.example .env        # set secrets; never commit .env
docker compose --profile app up -d`}
          </pre>
        </CardContent>
      </Card>
    </div>
  );
}
