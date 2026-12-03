import { Check, Copy } from "lucide-react";
import { memo, useMemo, useState } from "react";

import { cn } from "@/lib/utils";

/** Above this size the text is shown uncoloured (one text node instead of thousands of spans). */
const COLOUR_LIMIT = 60_000;

const TOKEN = /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g;

function colourize(text: string): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  let last = 0;
  let key = 0;
  for (const m of text.matchAll(TOKEN)) {
    const i = m.index ?? 0;
    if (i > last) out.push(text.slice(last, i));
    if (m[1] !== undefined) {
      out.push(m[2] !== undefined
        ? <span key={key++} className="text-info">{m[1]}</span>
        : <span key={key++} className="text-foreground/90">{m[1]}</span>);
      if (m[2] !== undefined) out.push(m[2]);
    } else if (m[3] !== undefined) {
      out.push(<span key={key++} className="text-accent-foreground">{m[3]}</span>);
    } else {
      out.push(<span key={key++} className="kind-tool text-kind">{m[4]}</span>);
    }
    last = i + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

/**
 * Structured data as readable JSON: keys, strings, numbers and literals are
 * coloured differently, long values scroll inside the box, and the whole
 * value can be copied. Colour is decoration only; the text is plain JSON.
 */
export const JsonView = memo(function JsonView({ data, className, maxHeight = "18rem" }: { data: unknown; className?: string; maxHeight?: string }) {
  const text = useMemo(() => JSON.stringify(data ?? {}, null, 2) ?? "", [data]);
  const body = useMemo(() => (text.length > COLOUR_LIMIT ? text : colourize(text)), [text]);
  const [copied, setCopied] = useState(false);
  const copy = () => {
    void navigator.clipboard?.writeText(text).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    });
  };
  return (
    <div className={cn("group relative", className)}>
      <pre tabIndex={0} style={{ maxHeight }}
           className="overflow-auto rounded-lg border border-border bg-surface-sunken p-3 pr-10 font-mono text-xs leading-relaxed text-muted-foreground">
        {body}
      </pre>
      <button type="button" onClick={copy} aria-label={copied ? "Copied" : "Copy JSON"} title="Copy"
              className="absolute right-2 top-2 flex size-6 items-center justify-center rounded-md border border-border bg-surface-raised text-subtle opacity-0 transition-opacity duration-fast hover:text-foreground focus-visible:opacity-100 group-hover:opacity-100">
        {copied ? <Check className="size-3 text-success" /> : <Copy className="size-3" />}
      </button>
    </div>
  );
});
