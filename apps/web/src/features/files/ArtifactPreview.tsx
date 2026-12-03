import { ImageOff, Play } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { artifactDataKind, DATA_KIND, KindGlyph } from "@/features/media/modality";
import { fetchArtifactBlob } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { Artifact } from "@/types";

/**
 * Thumbnail of an image or a PDF's first page. The preview is fetched with the
 * access token and shown through an object URL (revoked on unmount): the
 * content endpoints are owner-scoped, so a plain <img src> cannot load them.
 */
export function ArtifactThumb({ artifact, className, children }: {
  artifact: Artifact; className?: string;
  /** Extra content for files without a visual preview (audio, text), e.g. a duration. */
  children?: React.ReactNode;
}) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const previewable = artifact.kind === "image" || artifact.media_type === "application/pdf";
  const boxRef = useRef<HTMLDivElement>(null);
  const near = useNearViewport(boxRef, previewable);

  useEffect(() => {
    if (!previewable || !near) return;
    let live = true;
    let made: string | null = null;
    fetchArtifactBlob(artifact.id, "preview")
      .then((b) => {
        made = URL.createObjectURL(b);
        if (live) setUrl(made);
        else URL.revokeObjectURL(made);
      })
      .catch(() => live && setFailed(true));
    return () => {
      live = false;
      if (made) URL.revokeObjectURL(made);
    };
  }, [artifact.id, previewable, near]);

  const box = cn("relative flex items-center justify-center overflow-hidden rounded-md border border-border bg-surface-sunken", className);
  if (previewable && url) {
    return (
      <div ref={boxRef} className={box}>
        <img src={url} alt={`Preview of ${artifact.filename}`} className="size-full animate-fade-in object-contain" />
      </div>
    );
  }
  const kind = artifactDataKind(artifact);
  // A preview that is still loading shimmers; a file with no preview shows its kind.
  const loading = previewable && !failed;
  return (
    <div ref={boxRef} className={cn(box, "kind-media text-kind", loading && "skeleton rounded-md")}>
      {!loading && <span aria-hidden="true" className="pointer-events-none absolute inset-0 bg-dots opacity-50" />}
      {failed
        ? <ImageOff className="relative size-6 opacity-80" aria-label="Preview unavailable" />
        : !loading && <KindGlyph kind={kind} className="relative size-6 opacity-85" />}
      {!loading && !failed && children}
      <span className="sr-only">{failed ? "" : DATA_KIND[kind].hint}</span>
    </div>
  );
}

/**
 * True once the element comes within 300 px of the viewport (Phase 64): a long
 * Files list fetches previews as they scroll into view, not all at once.
 * Without IntersectionObserver (old browsers, tests) it is true immediately.
 */
function useNearViewport(ref: React.RefObject<HTMLElement | null>, enabled: boolean): boolean {
  const [near, setNear] = useState(false);
  useEffect(() => {
    if (!enabled || near) return;
    const el = ref.current;
    if (!el || typeof IntersectionObserver === "undefined") {
      setNear(true);
      return;
    }
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        setNear(true);
        io.disconnect();
      }
    }, { rootMargin: "300px" });
    io.observe(el);
    return () => io.disconnect();
  }, [ref, enabled, near]);
  return near;
}

/** Audio is loaded only when asked for (one click), then played from an object URL. */
export function AudioPreview({ artifact }: { artifact: Artifact }) {
  const [url, setUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);
  if (url) return <audio controls autoPlay src={url} className="h-8 w-full animate-fade-in" aria-label={`Play ${artifact.filename}`} />;
  return (
    <button
      type="button"
      disabled={loading}
      aria-label={failed ? `Retry loading ${artifact.filename}` : `Play ${artifact.filename}`}
      onClick={() => {
        setLoading(true);
        setFailed(false);
        fetchArtifactBlob(artifact.id, "content")
          .then((b) => setUrl(URL.createObjectURL(b)))
          .catch(() => setFailed(true))
          .finally(() => setLoading(false));
      }}
      className="inline-flex h-8 w-full items-center gap-2 rounded-md border border-border bg-surface-sunken px-2.5 text-xs text-muted-foreground transition-colors duration-fast hover:border-border-strong hover:text-foreground"
    >
      <Play className="size-3 fill-current" aria-hidden="true" />{" "}
      {loading ? "Loading…" : failed ? "Could not load: retry" : "Play"}
    </button>
  );
}

/** One-line facts from ingestion metadata: pages, dimensions or duration. */
export function artifactFacts(a: Artifact): string {
  const m = a.metadata as Record<string, unknown>;
  const parts: string[] = [];
  if (typeof m.page_count === "number") parts.push(`${m.page_count} ${m.page_count === 1 ? "page" : "pages"}`);
  if (typeof m.width === "number" && typeof m.height === "number") parts.push(`${m.width}×${m.height}`);
  if (typeof m.duration_s === "number") parts.push(`${m.duration_s.toFixed(1)} s`);
  if (m.has_text_layer === false) parts.push("scanned");
  parts.push(formatBytes(a.size_bytes));
  return parts.join(" · ");
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}
