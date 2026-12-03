import { AlertCircle, Loader2, RefreshCw, Trash2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ApiError, deleteArtifact, listArtifacts } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { Artifact, ArtifactKind } from "@/types";

import { ArtifactThumb, AudioPreview, artifactFacts } from "./ArtifactPreview";
import { UploadDropzone } from "./UploadDropzone";

const FILTERS: { id: ArtifactKind | "all"; label: string }[] = [
  { id: "all", label: "All" },
  { id: "image", label: "Images" },
  { id: "document", label: "Documents" },
  { id: "audio", label: "Audio" },
  { id: "text", label: "Text" },
];

const PAGE = 100;

/** Uploaded artifacts: upload, preview, inspect and delete. Workflows read them by name at run time. */
export function FilesPage() {
  const [items, setItems] = useState<Artifact[] | null>(null);
  const [filter, setFilter] = useState<ArtifactKind | "all">("all");
  const [error, setError] = useState<string | null>(null);
  const [more, setMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const kind = filter === "all" ? undefined : filter;

  const load = useCallback(async () => {
    setError(null);
    try {
      const page = await listArtifacts(kind, { limit: PAGE });
      setItems(page);
      setMore(page.length === PAGE);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load files.");
      setItems((xs) => xs ?? []); // stop the spinner; the error says why the list is empty
    }
  }, [kind]);

  useEffect(() => {
    void load();
  }, [load]);

  // Phase 64: the list used to stop silently at the API's default page (100).
  const loadMore = async () => {
    setLoadingMore(true);
    try {
      const page = await listArtifacts(kind, { limit: PAGE, offset: items?.length ?? 0 });
      setItems((xs) => {
        const seen = new Set((xs ?? []).map((x) => x.id));
        return [...(xs ?? []), ...page.filter((a) => !seen.has(a.id))];
      });
      setMore(page.length === PAGE);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load more files.");
    } finally {
      setLoadingMore(false);
    }
  };

  const remove = async (a: Artifact) => {
    if (!window.confirm(`Delete ${a.filename}? Workflows that reference it by name will no longer find it.`)) return;
    try {
      await deleteArtifact(a.id);
      setItems((xs) => xs?.filter((x) => x.id !== a.id) ?? null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not delete the file.");
    }
  };

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex flex-col gap-1.5">
          <span className="index-label"><b>Build</b><span aria-hidden="true">/</span>Files</span>
          <h1 className="text-[1.7rem] font-semibold leading-tight tracking-[-0.03em]">Files</h1>
          <p className="text-sm text-muted-foreground">
            Images, documents and audio your workflows read. Attach them to a run by name from the builder.
          </p>
        </div>
        <Button variant="outline" onClick={() => void load()}>
          <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" /> Refresh
        </Button>
      </div>

      <UploadDropzone onUploaded={(a) => setItems((xs) => [a, ...(xs ?? []).filter((x) => x.id !== a.id)])} />

      <div className="flex flex-wrap gap-1" role="group" aria-label="Filter files by kind">
        {FILTERS.map((f) => (
          <button
            key={f.id}
            type="button"
            aria-pressed={filter === f.id}
            onClick={() => setFilter(f.id)}
            className={cn(
              "h-8 rounded-md px-3 text-xs transition-colors",
              filter === f.id ? "bg-secondary text-foreground" : "text-muted-foreground hover:bg-secondary/60 hover:text-foreground",
            )}
          >
            {f.label}
          </button>
        ))}
      </div>

      {error && (
        <div role="alert" className="flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
          <AlertCircle className="h-4 w-4" aria-hidden="true" /> {error}
        </div>
      )}

      {items === null ? (
        <div role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> Loading files…
        </div>
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {filter === "all"
            ? "No files yet. Upload one above."
            : `No ${FILTERS.find((f) => f.id === filter)?.label.toLowerCase()} yet.`}
        </p>
      ) : (
        <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {items.map((a) => (
            <li key={a.id}>
              <Card className="flex h-full flex-col gap-2.5 p-3">
                <ArtifactThumb artifact={a} className="aspect-[4/3] w-full" />
                <div className="flex min-w-0 items-start justify-between gap-2">
                  <div className="flex min-w-0 flex-col">
                    <span className="truncate text-sm font-medium" title={a.filename}>{a.filename}</span>
                    <span className="text-2xs text-subtle">{artifactFacts(a)}</span>
                  </div>
                  <Badge variant="muted" className="shrink-0 capitalize">{a.kind}</Badge>
                </div>
                {a.kind === "audio" && <AudioPreview artifact={a} />}
                <div className="mt-auto flex items-center justify-between gap-2 border-t border-border pt-2">
                  <span className="truncate font-mono text-2xs text-subtle" title={`sha256 ${a.sha256}`}>
                    {a.expires_at ? `kept until ${new Date(a.expires_at).toLocaleDateString()}` : a.sha256.slice(0, 12)}
                  </span>
                  <Button size="icon" variant="ghost" className="size-7" aria-label={`Delete ${a.filename}`} onClick={() => void remove(a)}>
                    <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
                  </Button>
                </div>
              </Card>
            </li>
          ))}
        </ul>
      )}
      {items !== null && items.length > 0 && more && (
        <div className="flex justify-center">
          <Button variant="outline" onClick={() => void loadMore()} loading={loadingMore} disabled={loadingMore}>
            Load more files
          </Button>
        </div>
      )}
    </div>
  );
}
