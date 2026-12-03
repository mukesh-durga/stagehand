/**
 * Lightweight SVG charts (Phase 29). No chart library: small bundle, no
 * inline <style> injection, so they run under the strict CSP.
 *
 * Specs (docs/design-system.md, "Charts"):
 * - categorical series colors in fixed order (SERIES), validated for the dark
 *   surface: lightness band, chroma, CVD and normal-vision separation, 3:1 contrast;
 * - 2px lines, area wash at 10%, bars at most 24px thick with 4px rounded
 *   data-ends, 2px surface gaps between stacked segments;
 * - one y-axis, hairline recessive grid; text uses text tokens, never series colors;
 * - a legend for >= 2 series; a hover/focus tooltip; every chart also renders
 *   a visually hidden table with the same numbers.
 */
import { useId, useMemo, useRef, useState } from "react";

import { cn } from "@/lib/utils";

/** Fixed categorical order. Never cycled: a 6th series folds into "Other". */
export const SERIES = ["#8b5cf6", "#0ea5c6", "#ea6c1e", "#ec4899", "#3b82f6"] as const;

export interface Series { name: string; values: (number | null)[]; color?: string }

const fmt = (v: number) =>
  Math.abs(v) >= 10_000 ? `${(v / 1000).toFixed(0)}K` : Math.abs(v) >= 100 ? v.toFixed(0) : Number(v.toFixed(2)).toString();

function niceMax(v: number): number {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  const n = v / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
}

function ChartTable({ caption, labels, series, unit }: { caption: string; labels: string[]; series: Series[]; unit?: string }) {
  // sr-only on the wrapper: a <table> ignores width: 1px and grows to its
  // content, which made the hidden tables widen the page on phones.
  return (
    <div className="sr-only">
    <table>
      <caption>{caption}</caption>
      <thead><tr><th>Point</th>{series.map((s) => <th key={s.name}>{s.name}</th>)}</tr></thead>
      <tbody>
        {labels.map((l, i) => (
          <tr key={`${l}-${i}`}><th>{l}</th>{series.map((s) => <td key={s.name}>{s.values[i] ?? "—"}{unit ? ` ${unit}` : ""}</td>)}</tr>
        ))}
      </tbody>
    </table>
    </div>
  );
}

export function Legend({ series, className }: { series: { name: string; color?: string }[]; className?: string }) {
  return (
    <ul className={cn("flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground", className)}>
      {series.map((s, i) => (
        <li key={s.name} className="inline-flex items-center gap-1.5">
          <span aria-hidden="true" className="inline-block h-2 w-2 rounded-sm" style={{ background: s.color ?? SERIES[i] }} />
          {s.name}
        </li>
      ))}
    </ul>
  );
}

/** Single-series trend inside a stat tile (no axes, no legend: the tile names it). */
export function Sparkline({ values, color = SERIES[0], className, label }: {
  values: number[]; color?: string; className?: string; label: string;
}) {
  const id = useId();
  const w = 120, h = 32;
  if (values.length < 2) return <div className={cn("h-8", className)} aria-hidden="true" />;
  const max = Math.max(...values), min = Math.min(...values);
  const span = max - min || 1;
  const pts = values.map((v, i) => [(i / (values.length - 1)) * w, h - 3 - ((v - min) / span) * (h - 6)] as const);
  const line = pts.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join("");
  return (
    <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" className={cn("h-8 w-full", className)} role="img" aria-label={label}>
      <defs>
        <linearGradient id={id} x1="0" x2="0" y1="0" y2="1">
          <stop offset="0" stopColor={color} stopOpacity="0.22" />
          <stop offset="1" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={`${line}L${w},${h}L0,${h}Z`} fill={`url(#${id})`} />
      <path d={line} fill="none" stroke={color} strokeWidth="1.75" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

/** Time series: lines (+ optional 10% area wash), crosshair tooltip, one axis. */
export function LineChart({ labels, series, height = 200, unit, area = true, caption, className }: {
  labels: string[]; series: Series[]; height?: number; unit?: string; area?: boolean; caption: string; className?: string;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const ref = useRef<SVGSVGElement>(null);
  const w = 640, h = height, padL = 36, padR = 12, padT = 10, padB = 22;
  const max = useMemo(() => niceMax(Math.max(0, ...series.flatMap((s) => s.values.filter((v): v is number => v != null)))), [series]);
  const n = Math.max(1, labels.length - 1);
  const x = (i: number) => padL + (i / n) * (w - padL - padR);
  const y = (v: number) => padT + (1 - v / max) * (h - padT - padB);
  const ticks = [0, max / 2, max];
  const pathOf = (vals: (number | null)[]) => {
    let d = "", pen = false;
    vals.forEach((v, i) => {
      if (v == null) { pen = false; return; }
      d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
      pen = true;
    });
    return d;
  };
  const onMove = (e: React.MouseEvent) => {
    const r = ref.current?.getBoundingClientRect();
    if (!r) return;
    const px = ((e.clientX - r.left) / r.width) * w;
    setHover(Math.max(0, Math.min(labels.length - 1, Math.round(((px - padL) / (w - padL - padR)) * n))));
  };
  return (
    <figure className={cn("flex flex-col gap-2", className)}>
      {series.length > 1 && <Legend series={series.map((s, i) => ({ name: s.name, color: s.color ?? SERIES[i] }))} />}
      <div className="relative">
        <svg
          ref={ref}
          viewBox={`0 0 ${w} ${h}`}
          className="w-full overflow-visible"
          role="img"
          aria-label={caption}
          onMouseMove={onMove}
          onMouseLeave={() => setHover(null)}
        >
          {ticks.map((t) => (
            <g key={t}>
              <line x1={padL} x2={w - padR} y1={y(t)} y2={y(t)} stroke="hsl(var(--border))" strokeWidth="1" />
              <text x={padL - 6} y={y(t) + 3} textAnchor="end" className="fill-subtle font-mono text-[10px]">{fmt(t)}</text>
            </g>
          ))}
          {labels.map((l, i) =>
            i === 0 || i === labels.length - 1 || (labels.length > 6 && i === Math.floor(labels.length / 2)) ? (
              <text key={i} x={x(i)} y={h - 6} textAnchor={i === 0 ? "start" : i === labels.length - 1 ? "end" : "middle"} className="fill-subtle font-mono text-[10px]">{l}</text>
            ) : null,
          )}
          {series.map((s, si) => {
            const color = s.color ?? SERIES[si];
            const d = pathOf(s.values);
            const last = s.values.reduce<number>((acc, v, i) => (v != null ? i : acc), -1);
            return (
              <g key={s.name}>
                {area && series.length === 1 && d && (
                  <path d={`${d}L${x(last)},${y(0)}L${x(s.values.findIndex((v) => v != null))},${y(0)}Z`} fill={color} fillOpacity="0.1" />
                )}
                {/* pathLength normalises the dash so the line draws in once, whatever its length */}
                <path d={d} pathLength={1} strokeDasharray={1} style={{ "--len": 1 } as React.CSSProperties} fill="none" stroke={color} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" className="animate-draw-line" />
                {last >= 0 && <circle cx={x(last)} cy={y(s.values[last] as number)} r="4" fill={color} stroke="hsl(var(--surface))" strokeWidth="2" />}
              </g>
            );
          })}
          {hover !== null && (
            <g>
              <line x1={x(hover)} x2={x(hover)} y1={padT} y2={h - padB} stroke="hsl(var(--border-strong))" strokeWidth="1" />
              {series.map((s, si) => s.values[hover] != null && (
                <circle key={s.name} cx={x(hover)} cy={y(s.values[hover] as number)} r="4" fill={s.color ?? SERIES[si]} stroke="hsl(var(--surface))" strokeWidth="2" />
              ))}
            </g>
          )}
        </svg>
        {hover !== null && (
          <div
            className="pointer-events-none absolute top-0 z-10 -translate-x-1/2 rounded-md border border-border bg-surface-overlay px-2.5 py-1.5 text-xs shadow-e2"
            style={{ left: `${(x(hover) / w) * 100}%` }}
          >
            <div className="mb-1 font-mono text-2xs text-subtle">{labels[hover]}</div>
            {series.map((s, si) => (
              <div key={s.name} className="flex items-center gap-2 whitespace-nowrap">
                <span className="h-2 w-2 rounded-sm" style={{ background: s.color ?? SERIES[si] }} />
                <span className="text-muted-foreground">{s.name}</span>
                <span className="ml-auto font-mono tabular-nums text-foreground">{s.values[hover] ?? "—"}{unit ? ` ${unit}` : ""}</span>
              </div>
            ))}
          </div>
        )}
      </div>
      <ChartTable caption={caption} labels={labels} series={series} unit={unit} />
    </figure>
  );
}

/** Ranked horizontal bars with the value at the tip (magnitude by category). */
export function BarList({ items, unit, caption, color = SERIES[0], className, max: maxIn }: {
  items: { label: string; value: number; hint?: string }[]; unit?: string; caption: string; color?: string; className?: string; max?: number;
}) {
  const max = maxIn ?? Math.max(1e-9, ...items.map((i) => i.value));
  return (
    <figure className={cn("flex flex-col gap-2.5", className)} aria-label={caption}>
      {items.map((it, i) => (
        <div key={`${it.label}-${i}`} className="group flex flex-col gap-1" title={`${it.label}: ${it.value}${unit ? ` ${unit}` : ""}`}>
          <div className="flex items-baseline justify-between gap-3 text-xs">
            <span className="truncate text-muted-foreground group-hover:text-foreground">{it.label}</span>
            <span className="font-mono tabular-nums text-foreground">{fmt(it.value)}{unit ? ` ${unit}` : ""}</span>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-overlay">
            <div
              className="h-full origin-left animate-bar-grow rounded-full transition-[width] duration-slower ease-out"
              style={{ width: `${Math.max(0, Math.min(100, (it.value / max) * 100))}%`, background: color }}
            />
          </div>
          {it.hint && <span className="text-2xs text-subtle">{it.hint}</span>}
        </div>
      ))}
      <ChartTable caption={caption} labels={items.map((i) => i.label)} series={[{ name: caption, values: items.map((i) => i.value) }]} unit={unit} />
    </figure>
  );
}

/** Parts of a whole in one bar, 2px surface gaps between segments, legend below. */
export function StackedBar({ parts, caption, className, height = 10 }: {
  parts: { name: string; value: number; color?: string }[]; caption: string; className?: string; height?: number;
}) {
  const total = parts.reduce((a, p) => a + p.value, 0) || 1;
  return (
    <figure className={cn("flex flex-col gap-2", className)}>
      <div className="flex w-full gap-[2px] overflow-hidden rounded-[4px]" style={{ height }} role="img" aria-label={caption}>
        {parts.filter((p) => p.value > 0).map((p) => (
          <div
            key={p.name}
            title={`${p.name}: ${p.value} (${((p.value / total) * 100).toFixed(0)}%)`}
            className="h-full transition-[flex-grow] duration-slower ease-out first:rounded-l-[4px] last:rounded-r-[4px]"
            style={{ flexGrow: p.value, flexBasis: 0, background: p.color ?? SERIES[parts.indexOf(p)] }}
          />
        ))}
      </div>
      <Legend series={parts.map((p, i) => ({ name: `${p.name} ${((p.value / total) * 100).toFixed(0)}%`, color: p.color ?? SERIES[i] }))} />
      <ChartTable caption={caption} labels={parts.map((p) => p.name)} series={[{ name: "count", values: parts.map((p) => p.value) }]} />
    </figure>
  );
}

/** Vertical columns (counts per bucket), value via tooltip, <= 24px thick. */
export function ColumnChart({ labels, values, caption, color = SERIES[0], height = 120, unit, className }: {
  labels: string[]; values: number[]; caption: string; color?: string; height?: number; unit?: string; className?: string;
}) {
  const max = niceMax(Math.max(0, ...values));
  const [hover, setHover] = useState<number | null>(null);
  return (
    <figure className={cn("flex flex-col gap-1", className)}>
      <div className="relative flex items-end gap-[2px]" style={{ height }} role="img" aria-label={caption} onMouseLeave={() => setHover(null)}>
        {values.map((v, i) => (
          <div key={i} className="flex h-full flex-1 items-end justify-center" onMouseEnter={() => setHover(i)}>
            <div
              className="w-full max-w-[24px] rounded-t-[4px] transition-[height,opacity] duration-slow ease-out"
              style={{ height: `${(v / max) * 100}%`, background: color, opacity: hover === null || hover === i ? 1 : 0.45, minHeight: v > 0 ? 2 : 0 }}
            />
          </div>
        ))}
        {hover !== null && (
          <div className="pointer-events-none absolute -top-1 z-10 -translate-x-1/2 -translate-y-full rounded-md border border-border bg-surface-overlay px-2 py-1 font-mono text-2xs shadow-e2"
               style={{ left: `${((hover + 0.5) / values.length) * 100}%` }}>
            <span className="text-subtle">{labels[hover]}</span> <span className="text-foreground">{values[hover]}{unit ? ` ${unit}` : ""}</span>
          </div>
        )}
      </div>
      <div className="flex justify-between font-mono text-[10px] text-subtle">
        <span>{labels[0]}</span><span>{labels[labels.length - 1]}</span>
      </div>
      <ChartTable caption={caption} labels={labels} series={[{ name: caption, values }]} unit={unit} />
    </figure>
  );
}

/**
 * Parts of a whole around one headline number (for example the success rate
 * with the outcome mix around it). 2px surface gaps between segments; the
 * legend carries names and counts, so identity is never colour alone.
 */
export function Ring({ parts, caption, value, label, size = 132, className }: {
  parts: { name: string; value: number; color: string }[]; caption: string; value: string; label: string; size?: number; className?: string;
}) {
  const total = parts.reduce((a, p) => a + p.value, 0);
  const r = 46, c = 2 * Math.PI * r, gap = total > 0 && parts.filter((p) => p.value > 0).length > 1 ? 3 : 0;
  let offset = 0;
  return (
    <figure className={cn("flex items-center gap-5", className)}>
      <div className="relative shrink-0" style={{ width: size, height: size }}>
        <svg viewBox="0 0 110 110" className="size-full -rotate-90" role="img" aria-label={caption}>
          <circle cx="55" cy="55" r={r} fill="none" stroke="hsl(var(--surface-overlay))" strokeWidth="9" />
          {total > 0 && parts.filter((p) => p.value > 0).map((p) => {
            const len = (p.value / total) * c;
            const el = (
              <circle key={p.name} cx="55" cy="55" r={r} fill="none" stroke={p.color} strokeWidth="9" strokeLinecap="butt"
                      strokeDasharray={`${Math.max(0, len - gap)} ${c - Math.max(0, len - gap)}`} strokeDashoffset={-offset}
                      className="transition-[stroke-dasharray,stroke-dashoffset] duration-slower ease-out">
                <title>{`${p.name}: ${p.value}`}</title>
              </circle>
            );
            offset += len;
            return el;
          })}
        </svg>
        <div className="absolute inset-0 flex flex-col items-center justify-center">
          <span className="font-mono text-xl font-medium tabular-nums tracking-tight text-foreground">{value}</span>
          <span className="text-2xs text-subtle">{label}</span>
        </div>
      </div>
      <ul className="flex min-w-0 flex-1 flex-col gap-1.5 text-xs">
        {parts.map((p) => (
          <li key={p.name} className="flex items-center gap-2">
            <span aria-hidden="true" className="size-2 shrink-0 rounded-sm" style={{ background: p.color }} />
            <span className="min-w-0 flex-1 truncate text-muted-foreground">{p.name}</span>
            <span className="font-mono tabular-nums text-foreground">{p.value.toLocaleString()}</span>
          </li>
        ))}
      </ul>
      <ChartTable caption={caption} labels={parts.map((p) => p.name)} series={[{ name: "count", values: parts.map((p) => p.value) }]} />
    </figure>
  );
}

export interface ScatterPoint { label: string; x: number; y: number; group: string; note?: string; pinned?: boolean }

/**
 * Two measures per item (for example latency against quality per policy).
 * Groups differ by colour and by marker shape; pinned points are labelled
 * in place, the rest on hover or focus. One x-axis, one y-axis.
 */
export function ScatterChart({ points, groups, xLabel, yLabel, xUnit, caption, height = 240, className, better }: {
  points: ScatterPoint[];
  /** Group name -> colour and marker, in legend order. */
  groups: { name: string; color: string; shape: "circle" | "diamond" }[];
  xLabel: string; yLabel: string; xUnit?: string; caption: string; height?: number; className?: string;
  /** Which corner is better, drawn as a quiet hint. */
  better?: "top-left" | "top-right";
}) {
  const [hover, setHover] = useState<number | null>(null);
  const w = 640, h = height, padL = 44, padR = 16, padT = 14, padB = 34;
  // A tighter ceiling than niceMax: 1, 1.25, 1.5, 2, 2.5, 4, 5, 7.5, 10 x a power of ten.
  const rawX = Math.max(...points.map((p) => p.x), 1e-9);
  const pow = 10 ** Math.floor(Math.log10(rawX));
  const xMax = ([1, 1.25, 1.5, 2, 2.5, 4, 5, 7.5, 10].find((m) => m * pow >= rawX) ?? 10) * pow;
  const ys = points.map((p) => p.y);
  const yMin = Math.max(0, Math.floor((Math.min(...ys) - 0.05) * 10) / 10);
  const yMax = Math.min(1, Math.ceil((Math.max(...ys) + 0.02) * 10) / 10) || 1;
  const x = (v: number) => padL + (v / xMax) * (w - padL - padR);
  const y = (v: number) => padT + (1 - (v - yMin) / (yMax - yMin || 1)) * (h - padT - padB);
  const group = (name: string) => groups.find((g) => g.name === name) ?? groups[0];
  const active = hover !== null ? points[hover] : null;
  return (
    <figure className={cn("flex flex-col gap-2", className)}>
      <Legend series={groups.map((g) => ({ name: g.name, color: g.color }))} />
      <div className="relative">
        <svg viewBox={`0 0 ${w} ${h}`} className="w-full overflow-visible" role="img" aria-label={caption} onMouseLeave={() => setHover(null)}>
          {[yMin, (yMin + yMax) / 2, yMax].map((t) => (
            <g key={t}>
              <line x1={padL} x2={w - padR} y1={y(t)} y2={y(t)} stroke="hsl(var(--border))" />
              <text x={padL - 6} y={y(t) + 3} textAnchor="end" className="fill-subtle font-mono text-[10px]">{t.toFixed(2)}</text>
            </g>
          ))}
          {[0, xMax / 2, xMax].map((t) => (
            <text key={t} x={x(t)} y={h - padB + 14} textAnchor={t === 0 ? "start" : t === xMax ? "end" : "middle"} className="fill-subtle font-mono text-[10px]">
              {fmt(t)}{xUnit ? ` ${xUnit}` : ""}
            </text>
          ))}
          <text x={(padL + w - padR) / 2} y={h - 4} textAnchor="middle" className="fill-subtle text-[10px]">{xLabel}</text>
          <text x={12} y={(padT + h - padB) / 2} textAnchor="middle" transform={`rotate(-90 12 ${(padT + h - padB) / 2})`} className="fill-subtle text-[10px]">{yLabel}</text>
          {better && (
            <text x={better === "top-left" ? padL + 8 : w - padR - 8} y={padT + 12} textAnchor={better === "top-left" ? "start" : "end"} className="fill-subtle text-[10px] italic">
              {better === "top-left" ? "↖ better" : "better ↗"}
            </text>
          )}
          {points.map((p, i) => {
            const g = group(p.group);
            const cx = x(p.x), cy = y(p.y);
            const on = hover === i;
            const r = on ? 7.5 : 6;
            return (
              <g key={p.label} tabIndex={0} role="img" aria-label={`${p.label}: ${yLabel} ${p.y.toFixed(3)}, ${xLabel} ${fmt(p.x)}${xUnit ? ` ${xUnit}` : ""}`}
                 onMouseEnter={() => setHover(i)} onFocus={() => setHover(i)} onBlur={() => setHover(null)} className="cursor-default outline-none">
                <circle cx={cx} cy={cy} r="16" fill="transparent" />
                {g.shape === "diamond"
                  ? <rect x={cx - r} y={cy - r} width={r * 2} height={r * 2} rx="2" transform={`rotate(45 ${cx} ${cy})`} fill={g.color} stroke="hsl(var(--surface))" strokeWidth="2" className="transition-all duration-fast" />
                  : <circle cx={cx} cy={cy} r={r} fill={g.color} stroke="hsl(var(--surface))" strokeWidth="2" className="transition-all duration-fast" />}
                {p.pinned && (() => {
                  // Put the label on the side with no neighbouring point in its way.
                  const crowdedRight = cx > w * 0.72 || points.some((q, j) => j !== i && x(q.x) > cx && x(q.x) - cx < 150 && Math.abs(y(q.y) - cy) < 16);
                  return <text x={cx + (crowdedRight ? -12 : 12)} y={cy + 3.5} textAnchor={crowdedRight ? "end" : "start"} className="fill-foreground text-[11px]">{p.label}</text>;
                })()}
              </g>
            );
          })}
        </svg>
        {active && (
          <div className="pointer-events-none absolute z-10 -translate-x-1/2 -translate-y-full rounded-md border border-border bg-surface-overlay px-2.5 py-1.5 text-xs shadow-e2"
               style={{ left: `${(x(active.x) / w) * 100}%`, top: `${(y(active.y) / h) * 100}%`, marginTop: -12 }}>
            <div className="whitespace-nowrap font-medium text-foreground">{active.label}</div>
            <div className="whitespace-nowrap font-mono text-2xs text-muted-foreground">{yLabel} {active.y.toFixed(3)} · {fmt(active.x)}{xUnit ? ` ${xUnit}` : ""}</div>
            {active.note && <div className="whitespace-nowrap text-2xs text-subtle">{active.note}</div>}
          </div>
        )}
      </div>
      <ChartTable caption={caption} labels={points.map((p) => p.label)}
                  series={[{ name: yLabel, values: points.map((p) => p.y) }, { name: `${xLabel}${xUnit ? ` (${xUnit})` : ""}`, values: points.map((p) => p.x) }]} />
    </figure>
  );
}
