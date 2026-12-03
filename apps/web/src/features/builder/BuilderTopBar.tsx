import { AlertCircle, AlertTriangle, ArrowLeft, Check, CircleCheck, Keyboard, Loader2, Play, Save, Square } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Kbd } from "@/components/ui/kbd";
import { Select } from "@/components/ui/select";
import { cn } from "@/lib/utils";
import { useBuilderStore } from "@/stores/builderStore";
import type { WorkflowVersion } from "@/types";

import { RunArtifacts, type ArtifactSlot } from "./RunArtifacts";

interface BuilderTopBarProps {
  onSave: () => void;
  onBack: () => void;
  onRun: () => void;
  onCancelRun: () => void;
  onShowShortcuts: () => void;
  onSelectVersion: (versionNumber: number) => void;
  canRun: boolean;
  /** A run started from this builder is still in flight. */
  runActive: boolean;
  cancelling: boolean;
  /** Live (as-you-edit) validation issues; the list opens on demand. */
  issues: string[];
  dirty: boolean;
  versions: WorkflowVersion[];
  /** Version whose graph is on the canvas (null for a new workflow). */
  loadedVersion: number | null;
  /** Artifact names the graph's media steps read (empty when there are none). */
  artifactSlots: ArtifactSlot[];
}

const mod = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl";

export function BuilderTopBar({
  onSave, onBack, onRun, onCancelRun, onShowShortcuts, onSelectVersion,
  canRun, runActive, cancelling, issues, dirty, versions, loadedVersion, artifactSlots,
}: BuilderTopBarProps) {
  const {
    workflowName, workflowDescription, saveStatus, validationErrors,
    setWorkflowName, setWorkflowDescription, runQuery, runMaxCostUsd, setRunQuery, setRunMaxCostUsd,
    runMaxTokens, setRunMaxTokens, runMaxSeconds, setRunMaxSeconds,
  } = useBuilderStore();
  const [issuesOpen, setIssuesOpen] = useState(false);
  const issuesRef = useRef<HTMLDivElement>(null);
  const latest = versions.length ? Math.max(...versions.map((v) => v.version_number)) : null;

  // A save attempt shows its own list below; close the popover so the two never duplicate.
  useEffect(() => { if (saveStatus === "saving" || validationErrors.length) setIssuesOpen(false); }, [saveStatus, validationErrors]);
  useEffect(() => {
    if (!issuesOpen) return;
    const close = (e: MouseEvent) => { if (!issuesRef.current?.contains(e.target as Node)) setIssuesOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [issuesOpen]);

  return (
    <div className="flex flex-col gap-2">
      <div className="panel flex flex-wrap items-center gap-2 p-1.5">
        <Button size="icon" variant="ghost" onClick={onBack} aria-label="Back to workflows" title="Back to workflows">
          <ArrowLeft className="size-4" />
        </Button>
        <Input
          className="h-9 w-56 border-transparent bg-transparent text-md font-semibold tracking-tight shadow-none hover:bg-surface-sunken"
          placeholder="Workflow name"
          aria-label="Workflow name"
          value={workflowName}
          onChange={(e) => setWorkflowName(e.target.value)}
        />
        <Input
          className="h-9 min-w-[160px] flex-1 border-transparent bg-transparent text-muted-foreground shadow-none hover:bg-surface-sunken"
          placeholder="Description (optional)"
          aria-label="Description"
          value={workflowDescription}
          onChange={(e) => setWorkflowDescription(e.target.value)}
        />
        {versions.length > 0 && (
          <Select
            aria-label="Version"
            title="Load an earlier version onto the canvas; saving it creates a new version"
            className="h-9 w-[132px] font-mono text-xs"
            value={loadedVersion ?? ""}
            onChange={(e) => onSelectVersion(Number(e.target.value))}
          >
            {[...versions].sort((a, b) => b.version_number - a.version_number).map((v) => (
              <option key={v.id} value={v.version_number}>
                v{v.version_number}{v.version_number === latest ? " · latest" : ""}
              </option>
            ))}
          </Select>
        )}

        {/* Live validation as you edit. */}
        <div ref={issuesRef} className="relative">
          {issues.length === 0 ? (
            <span className="inline-flex h-7 items-center gap-1.5 rounded-full bg-success/10 px-2.5 text-xs font-medium text-success ring-1 ring-inset ring-success/25" title="The graph passes client-side checks">
              <CircleCheck className="size-3.5" /> Valid
            </span>
          ) : (
            <button
              type="button"
              aria-expanded={issuesOpen}
              onClick={() => setIssuesOpen((o) => !o)}
              className="inline-flex h-9 items-center gap-1.5 rounded-md px-2 text-xs text-warning transition-colors hover:bg-warning/10"
            >
              <AlertTriangle className="size-3.5" /> {issues.length} {issues.length === 1 ? "issue" : "issues"}
            </button>
          )}
          {issuesOpen && issues.length > 0 && (
            <ul className="absolute right-0 top-full z-30 mt-1 w-80 animate-scale-in rounded-lg border border-border bg-surface-overlay p-2 text-xs shadow-e3">
              {issues.map((i) => (
                <li key={i} className="flex gap-2 rounded px-1.5 py-1 text-muted-foreground">
                  <AlertTriangle className="mt-0.5 size-3 shrink-0 text-warning" /> {i}
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="flex min-w-[76px] items-center justify-end text-xs text-muted-foreground" aria-live="polite">
          {saveStatus === "saving" && <span className="flex items-center gap-1"><Loader2 className="size-3.5 animate-spin" /> Saving…</span>}
          {saveStatus === "saved" && !dirty && <span className="flex items-center gap-1 text-success"><Check className="size-3.5" /> Saved</span>}
          {saveStatus === "error" && <span className="flex items-center gap-1 text-destructive"><AlertCircle className="size-3.5" /> Error</span>}
          {dirty && saveStatus !== "saving" && saveStatus !== "error" && (
            <span className="flex items-center gap-1.5" title="Changes since the last save"><span className="size-1.5 rounded-full bg-warning" /> Modified</span>
          )}
        </div>
        <Button size="sm" variant="secondary" onClick={onSave} disabled={saveStatus === "saving"} title={`Save (${mod}+S)`}>
          <Save className="size-3.5" /> Save
        </Button>
      </div>

      <div className="panel flex flex-wrap items-center gap-2 px-2 py-1.5">
        <span className="index-label hidden pl-1.5 pr-1 sm:inline-flex"><b>Run</b></span>
        <Input
          className="h-8 min-w-[180px] flex-1"
          aria-label="Run input"
          placeholder="Run input (query)"
          value={runQuery}
          onChange={(e) => setRunQuery(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && canRun && !runActive) onRun(); }}
        />
        {artifactSlots.length > 0 && <RunArtifacts slots={artifactSlots} />}
        <Input
          className="h-8 w-28"
          aria-label="Run cost limit (USD)"
          title="Stop the run before a step would exceed this cost (empty = server default)"
          type="number"
          step="0.0001"
          min="0"
          placeholder="max $"
          value={runMaxCostUsd}
          onChange={(e) => setRunMaxCostUsd(e.target.value)}
        />
        <Input
          className="h-8 w-28"
          aria-label="Run token limit"
          title="Stop the run before a model call would exceed this many tokens (empty = no limit)"
          type="number"
          step="1"
          min="1"
          placeholder="max tokens"
          value={runMaxTokens}
          onChange={(e) => setRunMaxTokens(e.target.value)}
        />
        <Input
          className="h-8 w-24"
          aria-label="Run time limit (seconds)"
          title="Stop the run after this many seconds (empty = server default)"
          type="number"
          step="1"
          min="1"
          placeholder="max s"
          value={runMaxSeconds}
          onChange={(e) => setRunMaxSeconds(e.target.value)}
        />
        {runActive ? (
          <Button size="sm" variant="outline" onClick={onCancelRun} loading={cancelling} className={cn("border-destructive/40 text-destructive hover:bg-destructive/10")} title="Stop the run (cooperative cancel)">
            <Square className="size-3 fill-current" /> Stop
          </Button>
        ) : null}
        <Button
          size="sm"
          onClick={onRun}
          disabled={!canRun}
          aria-label="Run"
          title={canRun ? `Run workflow (${mod}+Enter)` : "Save the workflow first"}
        >
          <Play className="size-3.5 fill-current" /> Run <Kbd className="ml-0.5 h-4 border-white/20 bg-white/10 text-white/80 shadow-none">{mod}↵</Kbd>
        </Button>
        <Button size="icon" variant="ghost" className="size-8" onClick={onShowShortcuts} aria-label="Keyboard shortcuts" title="Keyboard shortcuts (?)">
          <Keyboard className="size-4" />
        </Button>
      </div>

      {validationErrors.length > 0 && (
        <div role="alert">
        <ul className="flex animate-fade-up flex-col gap-1 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {validationErrors.map((err) => (
            <li key={err} className="flex items-center gap-2">
              <AlertCircle className="size-3.5 shrink-0" />
              {err}
            </li>
          ))}
        </ul>
        </div>
      )}
    </div>
  );
}
