import {
  AlertCircle,
  Check,
  CircleDashed,
  KeyRound,
  Loader2,
  PlugZap,
  RefreshCw,
  RotateCw,
  ShieldCheck,
  Trash2,
  X,
} from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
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
  ModelRole,
  ProviderCatalogEntry,
  ProviderCredential,
} from "@/types";

const CAPS: { id: string; label: string }[] = [
  { id: "text_generation", label: "Text" },
  { id: "structured_output", label: "JSON" },
  { id: "tool_calling", label: "Tools" },
  { id: "image_understanding", label: "Images" },
  { id: "embedding", label: "Embed" },
  { id: "audio_transcription", label: "Speech" },
  { id: "ocr", label: "OCR" },
  { id: "text_extraction", label: "PDF text" },
];

const ROLES: { id: ModelRole; label: string }[] = [
  { id: "light", label: "Light (cheap)" },
  { id: "strong", label: "Strong" },
  { id: "vision", label: "Vision" },
];

/** A capability state, shown with an icon and a word (never colour alone). */
function CapState({ state, label }: { state: CapabilityState | undefined; label: string }) {
  if (!state) return null;
  const style: Record<CapabilityState, { cls: string; Icon: typeof Check; word: string }> = {
    verified: { cls: "text-success ring-success/30 bg-success/10", Icon: Check, word: "verified" },
    declared: { cls: "text-muted-foreground ring-border bg-surface-raised", Icon: CircleDashed, word: "declared" },
    simulated: { cls: "text-info ring-info/30 bg-info/10", Icon: CircleDashed, word: "simulated" },
    failed: { cls: "text-destructive ring-destructive/30 bg-destructive/10", Icon: X, word: "failed" },
  };
  const s = style[state];
  return (
    <span title={`${label}: ${s.word}`} className={cn("inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 text-2xs ring-1 ring-inset", s.cls)}>
      <s.Icon className="size-3" aria-hidden="true" />
      {label}
      <span className="sr-only">: {s.word}</span>
    </span>
  );
}

function HostedModels() {
  const [caps, setCaps] = useState<ModelCapabilities | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    getModelCapabilities().then(setCaps).catch(() => setError(true));
  }, []);
  return (
    <Card>
      <CardHeader className="flex-row items-center justify-between gap-3">
        <CardTitle>Stagehand-hosted models</CardTitle>
        <Badge variant="success">Free · daily quota</Badge>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        <p className="text-muted-foreground">
          Local models on Stagehand's own hardware. A capability is <b className="font-medium text-foreground">verified</b> only
          after a recorded probe of a real call passed; <b className="font-medium text-foreground">declared</b> means the
          runtime reports it but it was not probed, so steps that need it will not use that model.
        </p>
        {error && <span role="alert" className="text-destructive">Could not load model capabilities.</span>}
        {caps && caps.workers_reporting === 0 && (
          <span className="text-warning">No worker is reporting capabilities right now; runs will queue until one starts.</span>
        )}
        {caps && caps.models.length > 0 && (
          <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Model capabilities">
            <table className="w-full text-left text-xs">
              <thead className="text-muted-foreground">
                <tr className="border-b border-border">
                  <th className="py-1.5 pr-3 font-medium">Model or processor</th>
                  <th className="py-1.5 pr-3 font-medium">Status</th>
                  <th className="py-1.5 font-medium">Capabilities</th>
                </tr>
              </thead>
              <tbody>
                {caps.models.map((m) => (
                  <tr key={m.model} className="border-b border-border/50 align-top">
                    <td className="py-2 pr-3">
                      <span className="font-mono text-foreground">{m.model}</span>
                      <span className="block text-2xs text-subtle">{m.provider}{m.kind === "processor" ? " · processor" : ""}</span>
                    </td>
                    <td className="py-2 pr-3">
                      {m.available ? <Badge variant="success">available</Badge> : <Badge variant="muted">not loaded</Badge>}
                    </td>
                    <td className="py-2">
                      <span className="flex flex-wrap gap-1">
                        {CAPS.map((c) => (
                          <CapState key={c.id} state={m.capabilities[c.id]} label={c.label} />
                        ))}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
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

function ConnectionCard({ cred, onChange, onRemoved }: {
  cred: ProviderCredential;
  onChange: (c: ProviderCredential) => void;
  onRemoved: (id: string) => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [rotateOpen, setRotateOpen] = useState(false);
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

  return (
    <Card className={cn(!active && "opacity-75")}>
      <CardContent className="flex flex-col gap-3 pt-5 text-sm">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="flex min-w-0 flex-col">
            <span className="flex items-center gap-2 font-medium">
              <KeyRound className="size-4 text-subtle" aria-hidden="true" /> {cred.label}
            </span>
            <span className="text-xs text-muted-foreground">
              {cred.provider_name}
              {cred.base_url ? <> · <span className="font-mono">{cred.base_url}</span></> : null}
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant="outline">yours · {keyHint(cred.secret_hint)}</Badge>
            {active ? <Badge variant="success">active</Badge> : <Badge variant="destructive">{cred.status}</Badge>}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="text-muted-foreground">Connection:</span>
          {cred.last_test.status === "ok" && <Badge variant="success"><Check className="size-3" /> connected · {cred.last_test.latency_ms} ms</Badge>}
          {cred.last_test.status === "failed" && <Badge variant="destructive"><X className="size-3" /> failed</Badge>}
          {!cred.last_test.status && <Badge variant="muted">not tested</Badge>}
          {cred.last_test.detail && <span className="text-muted-foreground">{cred.last_test.detail}</span>}
          {cred.last_test.at && <span className="text-subtle">{new Date(cred.last_test.at).toLocaleString()}</span>}
        </div>

        {active && (
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" onClick={() => void test()} loading={busy === "test"} disabled={busy !== null}>
              <PlugZap className="size-3.5" /> Test connection
            </Button>
            <Button size="sm" variant="outline" onClick={() => void discover()} loading={busy === "discover"} disabled={busy !== null}>
              <RefreshCw className="size-3.5" /> Discover models
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setRotateOpen(true)} disabled={busy !== null}>
              <RotateCw className="size-3.5" aria-hidden="true" /> Rotate key
            </Button>
            <Button size="sm" variant="ghost" className="text-destructive" disabled={busy !== null}
                    onClick={() => {
                      if (!window.confirm(`Revoke "${cred.label}"? Steps using it stop working until you add a key again.`)) return;
                      void act("revoke", () => revokeCredential(cred.id));
                    }}>
              Revoke
            </Button>
          </div>
        )}
        {error && <span role="alert" className="text-xs text-destructive">{error}</span>}

        {active && (
          <details className="rounded-md border border-border px-3 py-2 text-xs">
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
        )}

        {Object.keys(probes).length > 0 && (
          <div className="flex flex-col gap-1.5 text-xs">
            <span className="text-muted-foreground">Probed models</span>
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

        {active && (
          <div className="grid gap-2 border-t border-border pt-3 sm:grid-cols-3">
            {ROLES.map((r) => (
              <Label key={r.id} className="flex flex-col gap-1 text-xs">
                <span>{r.label} model</span>
                <Input
                  list={`models-${cred.id}`}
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
        )}

        {active && (
          <div className="flex flex-wrap items-end gap-3 text-xs">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={cred.auto_route}
                     onChange={(e) => void act("auto", () => updateCredential(cred.id, { auto_route: e.target.checked }))} />
              Allow steps in <b className="font-medium">auto</b> mode to use this key when hosted quota runs out
            </label>
            <Label className="flex flex-col gap-1">
              <span>Daily spend limit (USD)</span>
              <Input className="h-8 w-32" type="number" min={0} step="0.01" value={limit} placeholder="no limit"
                     onChange={(e) => setLimit(e.target.value)}
                     onBlur={() => {
                       const v = limit.trim() === "" ? null : Number(limit);
                       if (v !== cred.daily_spend_limit_usd) void act("limit", () => updateCredential(cred.id, { daily_spend_limit_usd: v }));
                     }} />
            </Label>
            <span className="max-w-xs text-subtle">{cred.spend_limit_note}</span>
          </div>
        )}

        <div className="flex items-center justify-between gap-2 border-t border-border pt-2 text-2xs text-subtle">
          <span>{cred.billing}</span>
          <Button size="sm" variant="ghost" className="text-destructive" disabled={busy !== null}
                  onClick={() => {
                    if (!window.confirm(`Remove "${cred.label}"? The stored key is deleted and cannot be recovered.`)) return;
                    void act("delete", async () => { await deleteCredential(cred.id); onRemoved(cred.id); });
                  }}>
            <Trash2 className="size-3.5" aria-hidden="true" /> Remove
          </Button>
        </div>
      </CardContent>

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
    </Card>
  );
}

function AddCredential({ catalog, onCreated }: { catalog: ProviderCatalogEntry[]; onCreated: (c: ProviderCredential) => void }) {
  const [provider, setProvider] = useState(catalog[0]?.provider ?? "openai");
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
            <Input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="https://my-endpoint.example/v1" required />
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
      {spec && <span className="text-xs text-subtle">{spec.billing}</span>}
      {error && <span role="alert" className="text-xs text-destructive">{error}</span>}
      <Button type="submit" className="w-fit" loading={busy}>Save key</Button>
    </form>
  );
}

export function ProvidersPage() {
  const [catalog, setCatalog] = useState<ProviderCatalogEntry[]>([]);
  const [creds, setCreds] = useState<ProviderCredential[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [cat, cs] = await Promise.all([getProviderCatalog(), listCredentials()]);
      setCatalog(cat);
      setCreds(cs);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load providers.");
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const replace = (c: ProviderCredential) => setCreds((xs) => xs?.map((x) => (x.id === c.id ? c : x)) ?? [c]);

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-6">
      <div className="flex flex-col gap-1.5">
        <span className="index-label"><b>Operate</b><span aria-hidden="true">/</span>Models and providers</span>
        <h1 className="text-[1.7rem] font-semibold leading-tight tracking-[-0.03em]">Models and providers</h1>
        <p className="max-w-3xl text-sm text-muted-foreground">
          Workflows run on Stagehand-hosted local models by default, within a free daily quota. You can also connect
          your own provider key: steps use it only when you choose it (a step's provider key, or auto mode on a key
          you allowed), and Stagehand never falls back to the platform's credentials when yours fails.
        </p>
      </div>

      {error && (
        <div className="flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
          <AlertCircle className="h-4 w-4" /> {error}
        </div>
      )}

      <HostedModels />

      <Card>
        <CardHeader>
          <CardTitle>Your provider keys</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <p className="flex items-start gap-2 text-xs leading-relaxed text-muted-foreground">
            <ShieldCheck className="mt-0.5 size-4 shrink-0 text-success" aria-hidden="true" />
            Keys are sealed with a public key on receipt; only workers hold the private key, so the API that stored a key
            cannot read it back. No page, response, trace, queue message or log ever contains it, and it is never kept
            in this browser.
          </p>
          {creds === null ? (
            <span className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" /> Loading…</span>
          ) : creds.length === 0 ? (
            <span className="text-sm text-muted-foreground">No keys connected.</span>
          ) : (
            creds.map((c) => (
              <ConnectionCard key={c.id} cred={c} onChange={replace} onRemoved={(id) => setCreds((xs) => xs?.filter((x) => x.id !== id) ?? null)} />
            ))
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Connect a provider</CardTitle>
        </CardHeader>
        <CardContent>
          <AddCredential catalog={catalog} onCreated={(c) => setCreds((xs) => [c, ...(xs ?? [])])} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Run Stagehand yourself</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2 text-sm text-muted-foreground">
          <p>
            The API, worker, Postgres, Redis and ClickHouse run on one machine with Docker Compose, and models run in
            Ollama on the same machine; you choose the limits. See{" "}
            <code className="text-foreground">docs/deployment/self-hosting.md</code>.
          </p>
          <pre tabIndex={0} role="region" aria-label="Self-hosting commands"
               className="overflow-x-auto rounded-md border border-border bg-surface-raised px-3 py-2 font-mono text-xs text-foreground">
{`git clone <your fork> && cd stagehand
cp .env.example .env        # set secrets; never commit .env
docker compose --profile app up -d`}
          </pre>
        </CardContent>
      </Card>
    </div>
  );
}
