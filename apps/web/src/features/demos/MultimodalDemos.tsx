import { ArrowRight, Ear, Eye, KeyRound, Layers, PencilRuler, ScanText } from "lucide-react";
import { Fragment, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { KindChip, type DataKind } from "@/features/media/modality";

import { Command, DemoCard, demoWorkflow, Recorded, useAction } from "./parts";
import { RECORDED_MULTIMODAL as R } from "./recordedMultimodal";

const SOURCE_DOC = "docs/workflows/multimodal.md";
const seconds = (s: number) => `${s.toFixed(1)} s`;
const tokens = (r: { inputTokens: number; outputTokens: number }) => `${r.inputTokens.toLocaleString("en-US")} / ${r.outputTokens}`;

/** "PDF → document → router → fields": what goes in, the steps it passes, what comes out. */
function Path({ reads, steps, emits }: { reads: DataKind[]; steps: string[]; emits: DataKind }) {
  const arrow = <ArrowRight aria-hidden="true" className="size-3 shrink-0 text-subtle" />;
  return (
    <p className="flex flex-wrap items-center gap-x-1.5 gap-y-1 font-mono text-2xs text-muted-foreground" data-testid="demo-path">
      <span className="sr-only">Reads </span>
      {reads.map((k) => <KindChip key={k} kind={k} />)}
      <span className="sr-only">, then the steps </span>
      {steps.map((s) => <Fragment key={s}>{arrow}<span>{s}</span></Fragment>)}
      {arrow}
      <span className="sr-only">and produces </span>
      <KindChip kind={emits} />
    </p>
  );
}

/** Clone the template (once) and open it in the builder. The visitor attaches their own files there. */
function OpenInBuilder({ slug, name, attach }: { slug: string; name: string; attach: string }) {
  const navigate = useNavigate();
  const { busy, error, run } = useAction();
  const open = () => run(slug, async () => {
    const wf = await demoWorkflow(slug, name);
    navigate(`/workflows/${wf.id}/builder`);
  });
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        <Button size="sm" variant="secondary" onClick={open} loading={busy === slug}><PencilRuler className="size-3.5" /> Open in the builder</Button>
        <span className="min-w-0 flex-1 basis-56 text-xs text-subtle">{attach}</span>
      </div>
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
    </div>
  );
}

function Weak({ children }: { children: ReactNode }) {
  return (
    <p className="border-l-2 border-border-strong pl-3 text-xs leading-relaxed text-subtle">
      <span className="font-medium text-muted-foreground">Weaker than it looks: </span>{children}
    </p>
  );
}

interface RecordedRow { name: string; outcome: ReactNode; time: string; tokens: string }

const COLS = "sm:grid-cols-[minmax(0,10.5rem)_minmax(0,1fr)_3.75rem_7.5rem]";

/** Recorded runs: a four-column table on a wide card, one stacked block per run on a phone. */
function RunTable({ head, rows }: { head: string; rows: RecordedRow[] }) {
  return (
    <div role="table" aria-label="Recorded runs" className="mt-1 flex flex-col">
      <div role="row" className={`hidden gap-x-4 pb-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-subtle sm:grid ${COLS}`}>
        <span role="columnheader">{head}</span>
        <span role="columnheader">Outcome</span>
        <span role="columnheader" className="text-right">Time</span>
        <span role="columnheader" className="whitespace-nowrap text-right">Tokens in / out</span>
      </div>
      {rows.map((r) => (
        <div key={r.name} role="row" className={`grid grid-cols-2 gap-x-4 gap-y-1 border-t border-border py-2 ${COLS}`}>
          <span role="cell" className="col-span-2 break-all font-mono text-foreground/90 sm:col-span-1">{r.name}</span>
          <span role="cell" className="col-span-2 sm:col-span-1">{r.outcome}</span>
          <span role="cell" className="font-mono tabular-nums sm:text-right"><span className="text-subtle sm:hidden">time </span>{r.time}</span>
          <span role="cell" className="font-mono tabular-nums sm:text-right"><span className="text-subtle sm:hidden">tokens </span>{r.tokens}</span>
        </div>
      ))}
    </div>
  );
}

export function MultimodalDemos() {
  const date = R.recordedAt;
  const strong = R.models.strong;
  const b = R.incident;
  const d = R.briefing;
  const e = R.ownKey;
  const cited = Object.entries(d.citations).filter(([, n]) => n > 0).map(([tag]) => `[${tag}]`);

  return (
    <>
      <div className="mt-2 flex flex-col gap-1">
        <h2 className="index-label"><b>02</b><span aria-hidden="true">/</span>Images, documents and speech</h2>
        <p className="max-w-3xl text-sm text-muted-foreground">
          Four seeded workflows and one routing scenario. Each opens in the builder so you can attach your own file and run it. The recordings
          below are real runs on free local models ({strong}, qwen2.5vl:3b, whisper.cpp, Tesseract) on one laptop, with generated inputs: they
          show the mechanics end to end and are not an accuracy measurement.
        </p>
      </div>

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-2">
        <DemoCard
          eyebrow="Multimodal · documents" testId="demo-documents" title="Intelligent document processing" icon={<ScanText className="size-4" />}
          provenance={["recording", "synthetic"]}
          summary="Attach an invoice. The document step reads the PDF's text layer, or runs OCR when it is a scan, extracts four fields, and then finds every value on a page. A missing or unlocated value sends the invoice to a person; nothing is filled in to make it look complete."
          shows={["native PDF and scans", "OCR", "page evidence", "review branch", "no invented values"]}
        >
          <Path reads={["pdf"]} steps={["document", "router", "review ticket | approve"]} emits="fields" />
          <OpenInBuilder slug="document-review-evidence" name="Document review with evidence" attach="Attach your own PDF with the Files button in the builder, then Run." />
          <Recorded date={date} source={`${strong} and Tesseract, local`}>
            <RunTable
              head="Invoice"
              rows={R.documents.map((r) => ({
                name: r.input,
                outcome: (
                  <>
                    {r.fieldsFound}/{r.fields} fields, {r.fieldsWithPage} located on a page; went to <strong className="font-medium text-foreground">{r.branch}</strong>
                    {r.reviewReasons.length > 0 && <> ({r.reviewReasons.join("; ")})</>}
                  </>
                ),
                time: seconds(r.wallSeconds),
                tokens: tokens(r),
              }))}
            />
            <p className="mt-2">
              All {R.documents.length} runs took the branch the test expected. The measured extraction benchmark (6 invoices × 3 reading modes) is
              in <code className="font-mono">docs/multimodal/README.md</code>.
            </p>
          </Recorded>
        </DemoCard>

        <DemoCard
          eyebrow="Multimodal · vision" testId="demo-incident" title="Visual incident triage" icon={<Eye className="size-4" />}
          provenance={["recording", "synthetic"]}
          summary="Attach an alert screenshot and a runbook PDF. A vision model reads the service, error code and region off the image, retrieval finds the runbook page for that error, an agent plans from the cited excerpt, and one idempotent ticket is opened."
          shows={["vision with a JSON schema", "capability routing", "retrieval with citations", "idempotent ticket"]}
        >
          <Path reads={["image", "pdf"]} steps={["vision", "retrieve", "plan", "ticket"]} emits="json" />
          <OpenInBuilder slug="visual-incident-triage" name="Visual incident triage" attach="Needs a screenshot and a PDF runbook; the step checks that a vision model is available." />
          <Recorded date={date} source={`${b.models.join(" and ")}, nomic-embed-text, local`}>
            <ul className="flex flex-col gap-1">
              <li>
                The vision step read <code className="font-mono">{b.seen.service}</code>, error <code className="font-mono">{b.seen.error_code}</code>,
                region <code className="font-mono">{b.seen.region}</code> (image understanding: {b.capability}).
              </li>
              <li>
                Retrieval ranked runbook page {b.passages[0].page} first (score {b.passages[0].score.toFixed(3)}); the plan cited only that passage.
              </li>
              <li>One ticket: <code className="font-mono">{b.ticket}</code>. {seconds(b.wallSeconds)}, {tokens(b)} tokens, {b.traceEvents} trace events.</li>
            </ul>
          </Recorded>
          <Weak>
            the second passage returned (page {b.passages[1].page}, score {b.passages[1].score.toFixed(3)}) was about a different service and still
            passed the minimum score. The plan ignored it.
          </Weak>
        </DemoCard>

        <DemoCard
          eyebrow="Multimodal · speech" testId="demo-calls" title="Audio support intelligence" icon={<Ear className="size-4" />}
          provenance={["recording", "synthetic"]}
          summary="Attach a recorded support call. whisper.cpp turns the speech into a timestamped transcript, an agent classifies intent and urgency from the text, and a router either opens a ticket and pages on-call or drafts a reply."
          shows={["speech to text", "timestamps", "urgency routing", "skipped branch"]}
        >
          <Path reads={["audio"]} steps={["transcribe", "classify", "router", "ticket + page | reply"]} emits="transcript" />
          <OpenInBuilder slug="audio-support-intelligence" name="Audio support intelligence" attach="No sample call ships with the app: upload your own WAV, FLAC, OGG or MP3 recording." />
          <Recorded date={date} source={`${R.calls[0].engine} and ${strong}, local`}>
            <RunTable
              head="Call"
              rows={R.calls.map((r) => ({
                name: r.input,
                outcome: (
                  <>
                    urgency <strong className="font-medium text-foreground">{r.urgency}</strong>; took the {r.branch} branch
                    {r.tools.length > 0 ? `, ${r.tools.length} tool calls` : ", no ticket"}
                  </>
                ),
                time: seconds(r.wallSeconds),
                tokens: tokens(r),
              }))}
            />
            <p className="mt-2">
              Transcription is speech to text only. Tone, emotion, who is speaking and non-speech sound are not analysed. The calls were
              machine-generated test speech and are not distributed.
            </p>
          </Recorded>
          <Weak>
            the classifier labelled the urgent call&apos;s intent <code className="font-mono">{R.calls[0].intent}</code> although checkout was
            failing. Urgency, which drives the branch, was right. The transcript also wrote &ldquo;North Wind&rdquo; and &ldquo;check out&rdquo;.
          </Weak>
        </DemoCard>

        <DemoCard
          eyebrow="Multimodal · cross-modal" testId="demo-briefing" title="Cross-modal briefing" icon={<Layers className="size-4" />}
          provenance={["recording", "synthetic"]}
          summary="Attach a contract, a status screenshot and a call. Three branches read them at the same time, each checkpointed on its own, and one agent joins the results into a briefing that says which source each fact came from."
          shows={["parallel branches", "document + vision + speech", "source citations", "per-branch checkpoints"]}
        >
          <Path reads={["pdf", "image", "audio"]} steps={["document | vision | transcribe", "agent"]} emits="text" />
          <OpenInBuilder slug="cross-modal-briefing" name="Cross-modal briefing" attach="Needs three files, one per branch. The Files button shows which are still missing." />
          <Recorded date={date} source={`${d.models.join(", ")} and whisper.cpp, local`}>
            <ul className="flex flex-col gap-1">
              <li>{d.branches.length} branches ran in parallel and joined at one agent; {d.traceEvents} trace events.</li>
              <li>
                The contract commits to {d.contract.uptime_commitment}; the screenshot was read as &ldquo;{d.screenshot}&rdquo; The briefing
                flagged the gap and cited {cited.join(", ")}.
              </li>
              <li>{seconds(d.wallSeconds)}, {tokens(d)} tokens. Slowest of the set: three models take turns on one laptop.</li>
            </ul>
          </Recorded>
          <Weak>
            an earlier run cut the briefing off at its token limit. The template now allows 400 tokens; the recording is from after that fix.
          </Weak>
        </DemoCard>

        <DemoCard
          eyebrow="Multimodal · your own key" testId="demo-own-key" title="From hosted models to your own key" icon={<KeyRound className="size-4" />}
          provenance={["recording", "emulator"]}
          summary="When the daily quota for Stagehand-hosted models is used up, a step set to auto can move to a provider connection you have authorized for that. The trace records the switch and the reason. A step left on the default fails with the quota message instead: nothing moves to your key unless you allowed it."
          shows={["quota ledger", "auto mode", "resource_switched", "explicit authorization"]}
        >
          <Recorded date={date} source="a local OpenAI-compatible endpoint (Ollama /v1), not a paid provider">
            <ul className="flex flex-col gap-1">
              <li>Connection test: &ldquo;{e.connectionTest}&rdquo; ({e.connectionTestMs} ms).</li>
              <li>
                With the hosted model quota set to 0, the audio workflow completed in {seconds(e.wallSeconds)}: {e.switches} model calls
                moved from <code className="font-mono">{e.from}</code> to <code className="font-mono">{e.to}</code> ({e.model}).
              </li>
              <li>Reason recorded in the trace: <span className="font-mono text-2xs">{e.reason.split(" It resets")[0]}</span></li>
            </ul>
          </Recorded>
          <p className="text-xs leading-relaxed text-muted-foreground">
            Your key pays your provider for those calls. It does not lift platform limits on runs, pages, audio or uploads. Live connectivity has
            been verified only for an OpenAI-compatible local endpoint; the OpenAI, Anthropic and Gemini adapters are emulator-tested.
          </p>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs">
            <Link to="/settings/providers" className="text-muted-foreground underline hover:text-foreground">Models and providers</Link>
            <Link to="/usage" className="text-muted-foreground underline hover:text-foreground">Today&apos;s quota</Link>
          </div>
          <Command>{"cd apps/worker && .venv/bin/python demos/run_multimodal_workflows.py --only E"}</Command>
        </DemoCard>
      </div>

      <p className="text-xs text-subtle">
        Recorded figures are generated from <code className="font-mono">apps/worker/demos/results/multimodal_runs.json</code>; the full table and
        every known weakness are in <code className="font-mono">{SOURCE_DOC}</code>.
      </p>
    </>
  );
}
