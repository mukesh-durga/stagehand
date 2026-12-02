import { Bell, Copy, MoreHorizontal, Play, Plus, Sparkles, Trash2, Workflow } from "lucide-react";
import { useState } from "react";

import { Logo, LogoMark } from "@/components/brand/Logo";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { BarList, ColumnChart, LineChart, SERIES, Sparkline, StackedBar } from "@/components/ui/charts";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Kbd } from "@/components/ui/kbd";
import { Field } from "@/components/ui/label";
import { LoadingBlock, Spinner } from "@/components/ui/loading";
import { Menu } from "@/components/ui/menu";
import { Select } from "@/components/ui/select";
import { EmptyState, ErrorState, Stat } from "@/components/ui/states";
import { STATE_TONES, StatusPill, type ExecState } from "@/components/ui/status";
import { TBody, TD, TH, THead, TR, Table } from "@/components/ui/table";
import { Tabs } from "@/components/ui/tabs";
import { Tooltip } from "@/components/ui/tooltip";

function Section({ id, title, children, note }: { id: string; title: string; children: React.ReactNode; note?: string }) {
  return (
    <section aria-labelledby={id} className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <h2 id={id} className="text-lg font-semibold">{title}</h2>
        {note && <p className="text-sm text-muted-foreground">{note}</p>}
      </div>
      {children}
    </section>
  );
}

const SWATCHES = [
  ["background", "Background"], ["surface", "Surface"], ["surface-raised", "Raised"], ["surface-overlay", "Overlay"],
  ["border", "Border"], ["border-strong", "Border strong"], ["violet", "Violet"], ["indigo", "Indigo"], ["cyan", "Cyan"],
  ["success", "Success"], ["warning", "Warning"], ["destructive", "Danger"], ["info", "Info"],
] as const;

/** Living reference of the Phase 29 design system (docs/design-system.md). */
export function DesignSystemPage() {
  const [tab, setTab] = useState("overview");
  const [dialog, setDialog] = useState(false);
  const demo = [12, 18, 15, 22, 30, 26, 34, 31, 40, 38, 45, 52];
  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-12 pb-16">
      <header className="flex flex-col gap-3">
        <span className="eyebrow">Design system</span>
        <h1 className="text-3xl font-semibold tracking-tight">Stagehand interface kit</h1>
        <p className="max-w-2xl text-md text-muted-foreground">
          Tokens and components every screen is built from. Dark-first, AA contrast on every surface, keyboard
          reachable, and motion that respects <code className="text-accent-foreground">prefers-reduced-motion</code>.
        </p>
        <div className="flex items-center gap-4 pt-2"><Logo /><LogoMark className="size-10" animated /></div>
      </header>

      <Section id="ds-color" title="Color" note="HSL tokens in src/index.css. Accents are used sparingly: state, focus and data.">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-7">
          {SWATCHES.map(([token, name]) => (
            <div key={token} className="flex flex-col gap-1.5">
              <div className="h-14 rounded-lg border border-border shadow-e1" style={{ background: `hsl(var(--${token}))` }} />
              <span className="text-xs text-foreground">{name}</span>
              <code className="text-2xs text-subtle">--{token}</code>
            </div>
          ))}
        </div>
      </Section>

      <Section id="ds-type" title="Typography" note="Inter Variable for UI, JetBrains Mono Variable for data, ids and code. Self-hosted.">
        <Card><CardContent className="flex flex-col gap-3 pt-5">
          <p className="text-5xl font-semibold tracking-tight text-gradient">The runtime for reliable AI agents.</p>
          <p className="text-3xl font-semibold">Display 3xl, semibold</p>
          <p className="text-xl font-medium">Heading xl, medium</p>
          <p className="text-base text-muted-foreground">Body base: readable at 14px with 22px line height for dense product surfaces.</p>
          <p className="font-mono text-sm text-accent-foreground">run_2f9c · node_started · 142 ms · $0.0004</p>
          <span className="eyebrow">Eyebrow label</span>
        </CardContent></Card>
      </Section>

      <Section id="ds-buttons" title="Buttons">
        <div className="flex flex-wrap items-center gap-3">
          <Button><Play /> Run workflow</Button>
          <Button variant="secondary"><Plus /> New</Button>
          <Button variant="outline">Outline</Button>
          <Button variant="ghost">Ghost</Button>
          <Button variant="danger"><Trash2 /> Delete</Button>
          <Button variant="link">Link</Button>
          <Button loading>Saving</Button>
          <Button disabled>Disabled</Button>
          <Button size="icon" variant="secondary" aria-label="Copy"><Copy /></Button>
          <Button size="lg"><Sparkles /> Large</Button>
        </div>
      </Section>

      <Section id="ds-inputs" title="Inputs">
        <div className="grid gap-4 sm:grid-cols-3">
          <Field id="ds-name" label="Workflow name" hint="Shown in lists and traces.">
            <Input id="ds-name" placeholder="Incident triage" aria-describedby="ds-name-hint" />
          </Field>
          <Field id="ds-model" label="Model policy">
            <Select id="ds-model" defaultValue="adaptive">
              <option value="cheap">Always lightweight</option>
              <option value="strong">Always strong</option>
              <option value="adaptive">Adaptive (UCB)</option>
            </Select>
          </Field>
          <Field id="ds-budget" label="Max cost (USD)" error="Must be greater than 0.">
            <Input id="ds-budget" defaultValue="0" aria-invalid="true" aria-describedby="ds-budget-error" />
          </Field>
        </div>
      </Section>

      <Section id="ds-status" title="Execution states" note="One vocabulary for the canvas, timelines, tables and the landing page. Running and retrying pulse.">
        <div className="flex flex-wrap gap-2">
          {(Object.keys(STATE_TONES) as ExecState[]).map((s) => <StatusPill key={s} state={s} />)}
        </div>
        <div className="flex flex-wrap gap-2">
          {(["default", "violet", "cyan", "success", "warning", "destructive", "info", "muted", "outline"] as const).map((v) => (
            <Badge key={v} variant={v}>{v}</Badge>
          ))}
        </div>
      </Section>

      <Section id="ds-surfaces" title="Cards, menus, tooltips, dialogs, tabs">
        <div className="grid gap-4 md:grid-cols-3">
          <Card><CardHeader><CardTitle>Default</CardTitle><CardDescription>Hairline border, e1 elevation.</CardDescription></CardHeader></Card>
          <Card variant="raised"><CardHeader><CardTitle>Raised</CardTitle><CardDescription>For floating or focused content.</CardDescription></CardHeader></Card>
          <Card variant="accent"><CardHeader><CardTitle>Accent</CardTitle><CardDescription>Gradient border, used once per view.</CardDescription></CardHeader></Card>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Menu
            label="Workflow actions"
            items={[
              { label: "Duplicate", icon: <Copy />, onSelect: () => undefined, shortcut: "⌘D" },
              { label: "Run now", icon: <Play />, onSelect: () => undefined },
              { label: "Delete", icon: <Trash2 />, onSelect: () => undefined, danger: true },
            ]}
            trigger={(p) => <Button variant="secondary" {...p}><MoreHorizontal /> Menu</Button>}
          />
          <Tooltip content="Tooltips appear on hover and keyboard focus.">
            <Button variant="outline"><Bell /> Tooltip</Button>
          </Tooltip>
          <Button variant="outline" onClick={() => setDialog(true)}>Open dialog</Button>
          <span className="text-sm text-muted-foreground">Shortcut <Kbd>⌘</Kbd> <Kbd>K</Kbd></span>
        </div>
        <Tabs label="Example tabs" value={tab} onChange={setTab}
              tabs={[{ id: "overview", label: "Overview" }, { id: "trace", label: "Trace", count: 128 }, { id: "evals", label: "Evals" }]} />
        <Dialog
          open={dialog}
          onClose={() => setDialog(false)}
          title="Cancel this run?"
          description="In-flight model calls are aborted; completed steps stay checkpointed."
          footer={<><Button variant="ghost" onClick={() => setDialog(false)}>Keep running</Button><Button variant="danger" onClick={() => setDialog(false)}>Cancel run</Button></>}
        />
      </Section>

      <Section id="ds-table" title="Table">
        <Card>
          <Table>
            <THead><TR><TH>Run</TH><TH>Status</TH><TH className="text-right">Latency</TH><TH className="text-right">Cost</TH></TR></THead>
            <TBody>
              {([["run_8f1a", "completed", "1.42 s", "$0.0031"], ["run_77c2", "running", "—", "—"], ["run_51de", "recovered", "6.10 s", "$0.0088"], ["run_09b4", "failed", "0.31 s", "$0.0002"]] as const).map(([id, st, lat, cost]) => (
                <TR key={id}><TD className="font-mono text-xs">{id}</TD><TD><StatusPill state={st as ExecState} /></TD><TD className="text-right font-mono tabular-nums">{lat}</TD><TD className="text-right font-mono tabular-nums">{cost}</TD></TR>
              ))}
            </TBody>
          </Table>
        </Card>
      </Section>

      <Section id="ds-charts" title="Charts" note="SVG, no chart library. Series colors validated for the dark surface (CVD and contrast). Every chart carries a hidden data table.">
        <div className="grid gap-4 md:grid-cols-2">
          <Card><CardHeader><CardTitle>Line with crosshair (sample data)</CardTitle></CardHeader><CardContent>
            <LineChart caption="Sample latency series" unit="ms" labels={demo.map((_, i) => `t${i}`)}
                       series={[{ name: "p50", values: demo }, { name: "p95", values: demo.map((v) => v * 1.8) }]} />
          </CardContent></Card>
          <Card><CardHeader><CardTitle>Columns, bars, parts of a whole (sample data)</CardTitle></CardHeader><CardContent className="flex flex-col gap-5">
            <ColumnChart caption="Sample runs per hour" labels={demo.map((_, i) => `${i}:00`)} values={demo} />
            <BarList caption="Sample tool calls" items={[{ label: "calculator", value: 42 }, { label: "mock_search", value: 27 }, { label: "document_search", value: 9 }]} />
            <StackedBar caption="Sample model share" parts={[{ name: "qwen2.5:3b", value: 61 }, { name: "qwen2.5:0.5b", value: 39 }]} />
            <div className="flex items-center gap-2">{SERIES.map((c) => <span key={c} className="h-3 w-8 rounded-sm" style={{ background: c }} />)}</div>
          </CardContent></Card>
        </div>
        <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
          {["Throughput", "p95 latency", "Recovered", "Budget used"].map((l, i) => (
            <Card key={l}><CardContent className="flex flex-col gap-2 pt-5">
              <Stat label={l} value={["128/s", "842 ms", "3", "41%"][i]} hint="sample" />
              <Sparkline label={`${l} trend (sample)`} values={demo.map((v, j) => v + ((j * (i + 3)) % 7))} color={SERIES[i]} />
            </CardContent></Card>
          ))}
        </div>
      </Section>

      <Section id="ds-feedback" title="Loading, empty and error states">
        <div className="grid gap-4 md:grid-cols-3">
          <Card><CardContent className="flex flex-col gap-3 pt-5"><Spinner label="Loading" /><LoadingBlock label="Loading runs" /></CardContent></Card>
          <EmptyState icon={<Workflow />} title="No workflows yet" description="Clone a template or start from an empty canvas." action={<Button size="sm"><Plus /> New workflow</Button>} />
          <ErrorState title="Could not load the trace" message="The API did not respond within 10 s." onRetry={() => undefined} />
        </div>
      </Section>

      <Section id="ds-motion" title="Motion" note="120 / 200 / 320 ms with an ease-out curve. Under reduced motion, transitions resolve instantly and pulses stop.">
        <div className="flex flex-wrap gap-3">
          {["animate-fade-up", "animate-scale-in", "animate-slide-in-right", "animate-pulse-ring"].map((a) => (
            <div key={a} className={`rounded-lg border border-border bg-surface-raised px-3 py-2 font-mono text-xs ${a}`}>{a}</div>
          ))}
        </div>
      </Section>
    </div>
  );
}
