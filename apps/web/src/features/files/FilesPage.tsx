import { Clock, FolderOpen, Info, Lock, RefreshCw, Search, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/loading";
import { PageHeader } from "@/components/ui/page-header";
import { Select } from "@/components/ui/select";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { artifactDataKind, DATA_KIND, KindChip, KindGlyph, type DataKind } from "@/features/media/modality";
import { ApiError, deleteArtifact, getQuotaStatus, listArtifacts } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { Artifact, ArtifactKind, QuotaMetric } from "@/types";

import { ArtifactThumb, AudioPreview, artifactFacts, formatBytes } from "./ArtifactPreview";
import { UploadDropzone } from "./UploadDropzone";

const FILTERS: { id: ArtifactKind | "all"; label: string }[] = [
  { id: "all", label: "All" },
  { id: "image", label: "Images" },
  { id: "document", label: "Documents" },
  { id: "audio", label: "Audio" },
  { id: "text", label: "Text" },
];

type Sort = "newest" | "name" | "largest";
const PAGE = 100;
const DAY = 86_400_000;

/** Where a file is in its retention: none set, time left, or past its date (runs can no longer read it). */
export function retention(a: Pick<Artifact, "expires_at">, now = Date.now()): { state: "none" | "kept" | "soon" | "expired"; text: string } {
  if (!a.expires_at) return { state: "none", text: "kept until you delete it" };
  const at = new Date(a.expires_at).getTime();
  const days = Math.ceil((at - now) / DAY);
  if (at <= now) return { state: "expired", text: "expired; removal pending" };
  if (days <= 7) return { state: "soon", text: days <= 1 ? "deleted within a day" : `deleted in ${days} days` };
  return { state: "kept", text: `kept until ${new Date(at).toLocaleDateString()}` };
}

/** Files whose name contains every word of the query, in the chosen order. */
export function selectFiles(items: readonly Artifact[], query: string, sort: Sort): Artifact[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const out = items.filter((a) => words.every((w) => a.filename.toLowerCase().includes(w)));
  if (sort === "name") out.sort((a, b) => a.filename.localeCompare(b.filename));
  if (sort === "largest") out.sort((a, b) => b.size_bytes - a.size_bytes);
  return out; // "newest" is the API's order
}

function Cell({ label, children, hint }: { label: string; children: React.ReactNode; hint?: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-1 px-5 py-4">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="font-mono text-xl font-medium tabular-nums tracking-tight text-foreground">{children}</dd>
      {hint && <dd className="text-2xs leading-snug text-subtle">{hint}</dd>}
    </div>
  );
}

/** What is stored, what was uploaded today against the daily allowance, and how long files are kept. */
function LibrarySummary({ items, more, uploads }: { items: Artifact[]; more: boolean; uploads: QuotaMetric | null }) {
  const bytes = items.reduce((n, a) => n + a.size_bytes, 0);
  const kinds = (["image", "pdf", "audio", "text"] as DataKind[])
    .map((k) => [k, items.filter((a) => artifactDataKind(a) === k).length] as const)
    .filter(([, n]) => n > 0);
  const withExpiry = items.find((a) => a.expires_at && a.created_at);
  const keptDays = withExpiry ? Math.round((new Date(withExpiry.expires_at!).getTime() - new Date(withExpiry.created_at!).getTime()) / DAY) : null;
  const used = uploads && uploads.limit ? Math.min(1, uploads.used / uploads.limit) : 0;
  return (
    <dl className="panel grid grid-cols-2 divide-border max-lg:[&>*:nth-child(n+3)]:border-t max-lg:[&>*:nth-child(even)]:border-l lg:grid-cols-4 lg:divide-x" data-testid="files-summary">
      <Cell label="In your library" hint={more ? "counted from the files loaded so far" : "private to your account"}>
        {items.length}{more ? "+" : ""} <span className="text-sm font-normal text-muted-foreground">{items.length === 1 && !more ? "file" : "files"}</span>
      </Cell>
      <Cell label="Stored" hint={
        kinds.length > 0 && (
          <span className="kind-media flex flex-wrap items-center gap-x-2.5 gap-y-1">
            {kinds.map(([k, n]) => (
              <span key={k} className="inline-flex items-center gap-1 font-mono"><KindGlyph kind={k} className="size-3 text-kind" />{n} {DATA_KIND[k].label}</span>
            ))}
          </span>
        )}>
        {formatBytes(bytes)}{more ? "+" : ""}
      </Cell>
      <Cell label="Uploaded today" hint={uploads?.limit != null ? "counts against today's free upload allowance" : "no daily upload limit on this deployment"}>
        {uploads ? (
          <span className="flex flex-col gap-1.5">
            <span>{formatBytes(uploads.used)}{uploads.limit != null && <span className="text-sm font-normal text-muted-foreground"> / {formatBytes(uploads.limit)}</span>}</span>
            {uploads.limit != null && (
              <span role="meter" aria-label="Uploaded today" aria-valuemin={0} aria-valuemax={uploads.limit} aria-valuenow={Math.min(uploads.used, uploads.limit)}
                    aria-valuetext={`${formatBytes(uploads.used)} of ${formatBytes(uploads.limit)}`}
                    className="block h-1 w-full overflow-hidden rounded-full bg-secondary">
                <span className={cn("block h-full origin-left animate-bar-grow rounded-full", used >= 1 ? "bg-destructive" : used >= 0.8 ? "bg-warning" : "bg-violet")} style={{ width: `${Math.max(used * 100, used > 0 ? 2 : 0)}%` }} />
              </span>
            )}
          </span>
        ) : "—"}
      </Cell>
      <Cell label="Retention" hint={keptDays ? "then deleted automatically; each file shows its date" : "nothing is deleted automatically"}>
        {keptDays ? <>{keptDays} <span className="text-sm font-normal text-muted-foreground">days</span></> : <span className="text-base">Until you delete</span>}
      </Cell>
    </dl>
  );
}

function FileCard({ a, fresh, onOpen, onDelete }: { a: Artifact; fresh: boolean; onOpen: () => void; onDelete: () => void }) {
  const kind = artifactDataKind(a);
  const keep = retention(a);
  const m = a.metadata as Record<string, unknown>;
  return (
    <li data-testid="file-card" data-kind={a.kind}
        className={cn("panel group flex h-full flex-col overflow-hidden transition-[border-color,box-shadow] duration-base hover:border-border-strong",
          fresh && "animate-fade-up ring-1 ring-kind/40", keep.state === "expired" && "opacity-60")}>
      <div className="kind-media relative">
        <ArtifactThumb artifact={a} className="aspect-[16/10] w-full rounded-none border-0 border-b">
          {typeof m.duration_s === "number" && <span className="absolute bottom-2 font-mono text-2xs text-muted-foreground">{m.duration_s.toFixed(1)} s</span>}
        </ArtifactThumb>
        <KindChip kind={kind} tone="kind" className="absolute left-2 top-2 bg-surface-overlay/90 backdrop-blur" />
        {(keep.state === "expired" || keep.state === "soon") && (
          <span className={cn("absolute right-2 top-2 inline-flex items-center gap-1 rounded-md border px-1.5 py-px font-mono text-[10px] leading-4 backdrop-blur",
            keep.state === "expired" ? "border-destructive/40 bg-destructive/15 text-destructive" : "border-warning/40 bg-warning/15 text-warning")}>
            <Clock className="size-3" aria-hidden="true" /> {keep.state === "expired" ? "expired" : "expiring"}
          </span>
        )}
      </div>
      <div className="flex flex-1 flex-col gap-2 p-3">
        <div className="flex min-w-0 flex-col gap-0.5">
          <span className="truncate text-sm font-medium" title={a.filename}>{a.filename}</span>
          <span className="truncate font-mono text-2xs text-subtle">{artifactFacts(a)}</span>
        </div>
        {a.kind === "audio" && keep.state !== "expired" && <AudioPreview artifact={a} />}
        <div className="mt-auto flex items-center justify-between gap-2 border-t border-border pt-2">
          <span className={cn("truncate text-2xs", keep.state === "expired" ? "text-destructive" : keep.state === "soon" ? "text-warning" : "text-subtle")}
                title={keep.state === "expired" ? "Runs can no longer read this file" : `sha256 ${a.sha256}`}>
            {keep.text}
          </span>
          <span className="flex shrink-0 items-center">
            <Button size="icon" variant="ghost" className="size-7" aria-label={`Details of ${a.filename}`} onClick={onOpen}>
              <Info className="size-3.5" aria-hidden="true" />
            </Button>
            <Button size="icon" variant="ghost" className="size-7" aria-label={`Delete ${a.filename}`} onClick={onDelete}>
              <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
            </Button>
          </span>
        </div>
      </div>
    </li>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4 py-1.5 text-xs">
      <dt className="shrink-0 text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-all text-right font-mono text-foreground">{children}</dd>
    </div>
  );
}

/** Everything ingestion recorded about a file. Storage locations are internal and never shown. */
function FileDetails({ a, onClose }: { a: Artifact; onClose: () => void }) {
  const kind = artifactDataKind(a);
  const keep = retention(a);
  const m = a.metadata as Record<string, unknown>;
  return (
    <Dialog open onClose={onClose} title={a.filename} description={DATA_KIND[kind].hint} className="max-w-2xl">
      <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
        <div className="kind-media flex flex-col gap-2">
          <ArtifactThumb artifact={a} className="aspect-[4/3] w-full" />
          {a.kind === "audio" && <AudioPreview artifact={a} />}
          {a.media_type === "application/pdf" && typeof m.page_count === "number" && m.page_count > 1 && (
            <span className="text-2xs text-subtle">Preview shows page 1 of {m.page_count}.</span>
          )}
        </div>
        <dl className="flex flex-col divide-y divide-border">
          <Fact label="Kind"><KindChip kind={kind} /></Fact>
          <Fact label="Type">{a.media_type}</Fact>
          <Fact label="Size">{formatBytes(a.size_bytes)} ({a.size_bytes.toLocaleString()} bytes)</Fact>
          {typeof m.page_count === "number" && <Fact label="Pages">{m.page_count}{m.has_text_layer === false ? " · scanned (no text layer)" : m.has_text_layer === true ? " · text layer" : ""}</Fact>}
          {typeof m.width === "number" && typeof m.height === "number" && <Fact label="Dimensions">{m.width} × {m.height} px</Fact>}
          {typeof m.duration_s === "number" && <Fact label="Duration">{m.duration_s.toFixed(1)} s{typeof m.sample_rate === "number" ? ` · ${(m.sample_rate / 1000).toFixed(m.sample_rate % 1000 ? 1 : 0)} kHz` : ""}</Fact>}
          <Fact label="Status">{keep.state === "expired" ? "expired" : a.status}</Fact>
          <Fact label="Uploaded">{a.created_at ? new Date(a.created_at).toLocaleString() : "—"}</Fact>
          <Fact label="Retention">{keep.text}</Fact>
          <Fact label="Owner"><span className="inline-flex items-center gap-1 font-sans"><Lock className="size-3" aria-hidden="true" /> you only</span></Fact>
          <Fact label="SHA-256"><span title={a.sha256}>{a.sha256.slice(0, 16)}…</span></Fact>
          <Fact label="Artifact id">{a.id}</Fact>
        </dl>
      </div>
      <p className="mt-4 text-2xs leading-relaxed text-subtle">
        Workflows read this file by the name you give it in a run (<span className="font-mono">input.artifacts</span>). Steps receive it
        by id and checksum; its content is passed to models as data and never enters the trace.
      </p>
    </Dialog>
  );
}

/** Uploaded artifacts: upload, find, preview, inspect and delete. Workflows read them by name at run time. */
export function FilesPage() {
  const [items, setItems] = useState<Artifact[] | null>(null);
  const [filter, setFilter] = useState<ArtifactKind | "all">("all");
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<Sort>("newest");
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [more, setMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [uploads, setUploads] = useState<QuotaMetric | null>(null);
  const [fresh, setFresh] = useState<Set<string>>(new Set());
  const [details, setDetails] = useState<Artifact | null>(null);
  const [pendingDelete, setPendingDelete] = useState<Artifact | null>(null);
  const [deleting, setDeleting] = useState(false);
  const kind = filter === "all" ? undefined : filter;

  // Quotas are optional (a deployment may not enforce them): never fail the page on them.
  const loadQuota = useCallback(() => {
    getQuotaStatus().then((q) => setUploads(q.metrics.find((x) => x.metric === "upload_bytes") ?? null)).catch(() => setUploads(null));
  }, []);

  const load = useCallback(async () => {
    setError(null);
    try {
      const page = await listArtifacts(kind, { limit: PAGE });
      setItems(page);
      setMore(page.length === PAGE);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load files.");
      setItems((xs) => xs ?? []); // stop the loading state; the error says why the list is empty
    }
  }, [kind]);

  useEffect(() => {
    void load();
  }, [load]);
  useEffect(loadQuota, [loadQuota]);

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
      setActionError(err instanceof ApiError ? err.message : "Could not load more files.");
    } finally {
      setLoadingMore(false);
    }
  };

  const remove = async () => {
    const a = pendingDelete;
    if (!a) return;
    setDeleting(true);
    setActionError(null);
    try {
      await deleteArtifact(a.id);
      setItems((xs) => xs?.filter((x) => x.id !== a.id) ?? null);
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Could not delete the file.");
    } finally {
      setDeleting(false);
      setPendingDelete(null);
    }
  };

  const onUploaded = (a: Artifact) => {
    setItems((xs) => [a, ...(xs ?? []).filter((x) => x.id !== a.id)]);
    setFresh((s) => new Set(s).add(a.id));
    loadQuota();
  };

  const shown = useMemo(() => selectFiles(items ?? [], query, sort), [items, query, sort]);
  const filterLabel = FILTERS.find((f) => f.id === filter)?.label.toLowerCase();

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      <PageHeader
        section="Build" label="Files" title="Files"
        description={<>Images, documents and audio your workflows read. Attach them to a run by name from the builder; a media step turns them into text, fields or passages that agents can reason over.</>}
        actions={<Button variant="outline" onClick={() => { void load(); loadQuota(); }}><RefreshCw className="h-3.5 w-3.5" aria-hidden="true" /> Refresh</Button>}
      />

      {items !== null && <LibrarySummary items={items} more={more} uploads={uploads} />}

      <UploadDropzone onUploaded={onUploaded} />

      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="segmented self-start" role="group" aria-label="Filter files by kind">
          {FILTERS.map((f) => (
            <button key={f.id} type="button" aria-pressed={filter === f.id} onClick={() => setFilter(f.id)}>{f.label}</button>
          ))}
        </div>
        <div className="flex items-center gap-2">
          <div className="relative min-w-0 flex-1 sm:w-64 sm:flex-none">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-subtle" aria-hidden="true" />
            <Input type="search" aria-label="Search files by name" placeholder="Search by name" value={query}
                   onChange={(e) => setQuery(e.target.value)} className="pl-8 pr-8 [&::-webkit-search-cancel-button]:hidden" />
            {query && (
              <button type="button" aria-label="Clear search" onClick={() => setQuery("")}
                      className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded p-1 text-subtle hover:bg-surface-raised hover:text-foreground">
                <X className="size-3.5" aria-hidden="true" />
              </button>
            )}
          </div>
          <Select aria-label="Sort files" value={sort} onChange={(e) => setSort(e.target.value as Sort)} className="w-36 shrink-0">
            <option value="newest">Newest first</option>
            <option value="name">Name A–Z</option>
            <option value="largest">Largest first</option>
          </Select>
        </div>
      </div>

      {error && <ErrorState title="Could not load your uploads" message={error} onRetry={() => void load()} />}
      {actionError && (
        <div role="alert" className="flex items-center justify-between gap-3 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
          {actionError}
          <button type="button" aria-label="Dismiss" onClick={() => setActionError(null)} className="rounded p-0.5 hover:bg-destructive/15"><X className="size-3.5" aria-hidden="true" /></button>
        </div>
      )}

      {items === null ? (
        <div role="status" aria-label="Loading files" className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          {Array.from({ length: 4 }, (_, i) => (
            <div key={i} className="panel flex flex-col gap-3 overflow-hidden p-3">
              <Skeleton className="aspect-[16/10] h-auto" /><Skeleton className="w-2/3" /><Skeleton className="h-3 w-1/3" />
            </div>
          ))}
          <span className="sr-only">Loading files…</span>
        </div>
      ) : items.length === 0 && !error ? (
        <EmptyState
          icon={<FolderOpen />}
          title={filter === "all" ? "Nothing uploaded yet" : `No ${filterLabel} yet.`}
          description={filter === "all"
            ? "Upload an image, a PDF or a recording above. Then open a template such as Document Review with Evidence and attach it to a run."
            : "Files of other kinds are under All."}
          action={filter === "all"
            ? <Link to="/templates" className="text-sm text-accent-foreground underline underline-offset-4 hover:text-foreground">Browse multimodal templates</Link>
            : <Button size="sm" variant="secondary" onClick={() => setFilter("all")}>Show all files</Button>}
        />
      ) : shown.length === 0 && items.length > 0 ? (
        <EmptyState
          icon={<Search />}
          title={`No file name contains “${query}”`}
          description={more ? `Searched the ${items.length} files loaded so far. Load more to search older files.` : "Search looks at file names only."}
          action={<Button size="sm" variant="secondary" onClick={() => setQuery("")}>Clear search</Button>}
        />
      ) : (
        <>
          {query && (
            <p role="status" className="text-xs text-muted-foreground">
              {shown.length} of {items.length}{more ? "+" : ""} files match{more ? "; older files are not searched until loaded" : ""}.
            </p>
          )}
          <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
            {shown.map((a) => (
              <FileCard key={a.id} a={a} fresh={fresh.has(a.id)} onOpen={() => setDetails(a)} onDelete={() => setPendingDelete(a)} />
            ))}
          </ul>
        </>
      )}

      {items !== null && items.length > 0 && more && (
        <div className="flex flex-col items-center gap-1.5">
          <Button variant="outline" onClick={() => void loadMore()} loading={loadingMore} disabled={loadingMore}>
            Load more files
          </Button>
          <span className="text-2xs text-subtle">{items.length} loaded, {PAGE} per page</span>
        </div>
      )}

      {details && <FileDetails a={details} onClose={() => setDetails(null)} />}
      <ConfirmDialog
        open={pendingDelete !== null}
        onClose={() => setPendingDelete(null)}
        onConfirm={() => void remove()}
        busy={deleting}
        title={pendingDelete ? `Delete ${pendingDelete.filename}?` : "Delete file?"}
        description="Workflows that reference it by name will no longer find it. This cannot be undone."
        confirmLabel="Delete file"
      >
        {pendingDelete && (
          <div className="kind-media flex items-center gap-3 rounded-lg border border-border bg-surface-raised p-2">
            <ArtifactThumb artifact={pendingDelete} className="size-12 shrink-0" />
            <div className="flex min-w-0 flex-col">
              <span className="truncate text-sm font-medium">{pendingDelete.filename}</span>
              <span className="font-mono text-2xs text-subtle">{artifactFacts(pendingDelete)}</span>
            </div>
          </div>
        )}
      </ConfirmDialog>
    </div>
  );
}
