import { ArrowRight, Plus, Trash2, Workflow as WorkflowIcon } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/loading";
import { PageHeader } from "@/components/ui/page-header";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { ApiError, deleteWorkflow, listWorkflows } from "@/lib/api";
import type { Workflow } from "@/types";

import { describeGraph, WorkflowThumb } from "./WorkflowThumb";

export function WorkflowsPage() {
  const navigate = useNavigate();
  const [workflows, setWorkflows] = useState<Workflow[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setWorkflows(await listWorkflows());
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 0
          ? "Cannot reach the backend API. Is it running?"
          : "Failed to load workflows.",
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const handleDelete = useCallback(
    async (id: string) => {
      if (!window.confirm("Delete this workflow and all its versions?")) return;
      try {
        await deleteWorkflow(id);
        setWorkflows((wfs) => wfs.filter((w) => w.id !== id));
      } catch {
        setError("Failed to delete workflow.");
      }
    },
    [],
  );

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      <PageHeader
        section="Build" label="Workflows" title="Workflows"
        description="Design and manage your multi-agent workflows."
        actions={<>
          <Button variant="outline" onClick={() => navigate("/templates")}>
            Start from template
          </Button>
          <Button onClick={() => navigate("/workflows/new")}>
            <Plus className="h-4 w-4" /> New workflow
          </Button>
        </>}
      />

      {error && <ErrorState title="Workflows" message={error} />}

      {loading ? (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3" role="status" aria-label="Loading workflows">
          {[0, 1, 2].map((i) => <Skeleton key={i} className="h-56 rounded-xl" />)}
          <span className="sr-only">Loading workflows…</span>
        </div>
      ) : workflows.length === 0 && !error ? (
        <EmptyState
          icon={<WorkflowIcon />}
          title="No workflows yet"
          description="Create your first workflow to get started, or clone a template and shape it on the canvas."
          action={<div className="flex gap-2">
            <Button onClick={() => navigate("/workflows/new")}><Plus className="h-4 w-4" /> New workflow</Button>
            <Button variant="outline" onClick={() => navigate("/templates")}>Browse templates</Button>
          </div>}
        />
      ) : (
        <ul className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {workflows.map((wf) => (
            <li key={wf.id}>
              <Card className="group flex h-full flex-col overflow-hidden transition-[border-color,transform] duration-base hover:-translate-y-0.5 hover:border-border-strong">
                <div onClick={() => navigate(`/workflows/${wf.id}/builder`)} className="cursor-pointer border-b border-border">
                  <WorkflowThumb graph={wf.graph} className="h-32 w-full" />
                </div>
                <div className="flex flex-1 flex-col gap-2 p-4">
                  <div className="min-w-0">
                    <div className="truncate font-medium">{wf.name}</div>
                    <div className="mt-0.5 line-clamp-2 min-h-[2.5rem] text-sm text-muted-foreground">
                      {wf.description || "No description"}
                    </div>
                  </div>
                  <div className="font-mono text-2xs text-subtle">
                    {wf.graph.nodes.length} nodes · v{wf.current_version_number ?? 1}
                    <span className="mx-1.5" aria-hidden="true">·</span>{describeGraph(wf.graph)}
                  </div>
                  <div className="mt-auto flex items-center justify-between gap-2 pt-2">
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => navigate(`/workflows/${wf.id}/builder`)}
                    >
                      Open builder <ArrowRight className="h-3.5 w-3.5" />
                    </Button>
                    <Button
                      size="icon"
                      variant="ghost"
                      onClick={() => void handleDelete(wf.id)}
                      title="Delete workflow"
                      aria-label={`Delete workflow ${wf.name}`}
                      className="opacity-60 transition-opacity hover:opacity-100 focus-visible:opacity-100"
                    >
                      <Trash2 className="h-4 w-4 text-destructive" />
                    </Button>
                  </div>
                </div>
              </Card>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
