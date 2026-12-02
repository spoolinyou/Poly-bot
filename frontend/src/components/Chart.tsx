import {
  ColorType,
  createChart,
  createSeriesMarkers,
  LineSeries,
  LineStyle,
  type IChartApi,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import clsx from "clsx";
import { clock } from "../lib/format";
import { useEffect, useMemo, useRef, useState } from "react";

export type Pt = [number, number]; // [ms, value]
export type Line = { id: string; label: string; color: string; data: Pt[]; dashed?: boolean; width?: 1 | 2 | 3 };
export type Mark = { t: number; text: string; color: string; position?: "aboveBar" | "belowBar" | "inBar"; shape?: "circle" | "arrowUp" | "arrowDown" | "square" };

function cssVar(name: string, fallback: string): string {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

export const color = {
  up: () => cssVar("--color-up", "#8fe34c"),
  down: () => cssVar("--color-down", "#ff4d6d"),
  info: () => cssVar("--color-info", "#984ef4"),
  lock: () => cssVar("--color-lock", "#f9cb59"),
  warn: () => cssVar("--color-warn", "#ff9f43"),
  muted: () => cssVar("--color-muted", "#8b8b96"),
  fg: () => cssVar("--color-fg", "#ededf0"),
  cyan: () => cssVar("--color-cyan", "#13eef6"),
  gold: () => cssVar("--color-gold", "#f4dc9a"),
};

/** Seconds-resolution data: one point per second (last wins), sorted. */
function toSeries(data: Pt[]) {
  const bySec = new Map<number, number>();
  for (const [ms, v] of data) if (Number.isFinite(v)) bySec.set(Math.floor(ms / 1000), v);
  return [...bySec.entries()].sort((a, b) => a[0] - b[0]).map(([t, value]) => ({ time: t as UTCTimestamp, value }));
}

/** Line chart (lightweight-charts) with optional horizontal reference lines and markers. */
export function LineChart({ lines, refs = [], marks = [], height = 260, percent = false, label, range, fixed, unit, titles = true }: {
  lines: Line[]; refs?: { price: number; label: string; color: string }[]; marks?: Mark[]; height?: number; percent?: boolean; label: string;
  /** Print each series' name on the price axis (off when a legend says it instead). */
  titles?: boolean;
  /** Show this whole span (ms) instead of only the newest points — e.g. a market's full window. */
  range?: [number, number];
  /** Keep the price axis on this fixed span (e.g. 0–100 for cents) instead of auto-fitting. */
  fixed?: [number, number];
  /** Unit shown after axis values, e.g. "¢". */
  unit?: string;
}) {
  const box = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const series = useRef(new Map<string, ISeriesApi<"Line">>());
  const markers = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const refLines = useRef<ReturnType<ISeriesApi<"Line">["createPriceLine"]>[]>([]);
  const owner = useRef<ISeriesApi<"Line"> | null>(null);       // the series markers and reference lines hang on

  useEffect(() => {
    if (!box.current) return;
    const c = createChart(box.current, {
      height,
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: cssVar("--color-faint", "#5c5c67"), fontSize: 10,
                fontFamily: cssVar("--font-mono", "ui-monospace, monospace") },
      grid: { vertLines: { visible: false }, horzLines: { color: cssVar("--color-line", "#222228") } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false, timeVisible: true, secondsVisible: true,
                   tickMarkFormatter: (t: Time) => clock((t as number) * 1000) },
      // 12-hour clock in the viewer's time zone (the library's default is 24-hour UTC)
      localization: { timeFormatter: (t: Time) => clock((t as number) * 1000),
                      ...(percent ? { priceFormatter: (p: number) => `${(p * 100).toFixed(1)}%` } : {}),
                      ...(unit ? { priceFormatter: (p: number) => `${p.toFixed(0)}${unit}` } : {}) },
      // the references' crosshair: a thin red line through time, a quiet one through price, mono labels
      crosshair: { mode: 0,
        vertLine: { color: cssVar("--color-down", "#ff4d6d"), width: 1, style: LineStyle.Solid, labelBackgroundColor: cssVar("--color-panel2", "#16161a") },
        horzLine: { color: cssVar("--color-line2", "#303038"), width: 1, style: LineStyle.Dashed, labelBackgroundColor: cssVar("--color-panel2", "#16161a") } },
    });
    chart.current = c;
    const s = series.current;
    return () => {
      c.remove();
      chart.current = null;
      s.clear();
      markers.current = null;
      refLines.current = [];
      owner.current = null;
    };
  }, [height, percent, unit]);

  useEffect(() => {
    const c = chart.current;
    if (!c) return;
    const seen = new Set<string>();
    for (const l of lines) {
      seen.add(l.id);
      let s = series.current.get(l.id);
      if (!s) {
        s = c.addSeries(LineSeries, { color: l.color, lineWidth: l.width ?? 1, crosshairMarkerRadius: 3, crosshairMarkerBorderWidth: 0, lineStyle: l.dashed ? LineStyle.Dashed : LineStyle.Solid, title: titles ? l.label : "", priceLineVisible: false, lastValueVisible: true,
                                        ...(fixed ? { autoscaleInfoProvider: () => ({ priceRange: { minValue: fixed[0], maxValue: fixed[1] } }) } : {}) });
        series.current.set(l.id, s);
      }
      s.setData(toSeries(l.data));
    }
    const first = lines.length ? series.current.get(lines[0].id) : undefined;
    if (owner.current && owner.current !== first) {
      // the series they hang on is going away or changing: take markers and reference lines off it first
      markers.current?.detach();
      markers.current = null;
      if ([...series.current.values()].includes(owner.current)) refLines.current.forEach((p) => owner.current?.removePriceLine(p));
      refLines.current = [];
      owner.current = null;
    }
    for (const [id, s] of series.current) if (!seen.has(id)) { c.removeSeries(s); series.current.delete(id); }
    if (first) {
      owner.current = first;
      refLines.current.forEach((p) => first.removePriceLine(p));
      refLines.current = refs.map((r) => first.createPriceLine({ price: r.price, color: r.color, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: r.label }));
      const ms: SeriesMarker<Time>[] = marks.map((m) => ({ time: Math.floor(m.t / 1000) as UTCTimestamp, position: m.position ?? "aboveBar", color: m.color, shape: m.shape ?? "circle", text: m.text }));
      if (!markers.current) markers.current = createSeriesMarkers(first, ms);
      else markers.current.setMarkers(ms);
    }
    if (range && lines.some((l) => l.data.length > 1)) {
      try {
        c.timeScale().setVisibleRange({ from: Math.floor(range[0] / 1000) as UTCTimestamp, to: Math.ceil(range[1] / 1000) as UTCTimestamp });
      } catch { c.timeScale().fitContent(); }
    }
  }, [lines, refs, marks, range?.[0], range?.[1]]);

  return (
    <figure className="w-full">
      <div ref={box} role="img" aria-label={label} style={{ height }} className="w-full" />
      <figcaption className="caption mt-2 truncate">Fig · {label}</figcaption>
    </figure>
  );
}

/** One thing a chart can show: a line, a horizontal reference, or a set of markers. */
export type ChartItem =
  | { id: string; label: string; color: string; kind: "line"; line: Line; on?: boolean }
  | { id: string; label: string; color: string; kind: "ref"; price: number; on?: boolean }
  | { id: string; label: string; color: string; kind: "marks"; marks: Mark[]; on?: boolean }
  | { id: string; label: string; color: string; kind: "labels"; on?: boolean };

function loadShown(key: string): Record<string, boolean> {
  try {
    return JSON.parse(localStorage.getItem(`chart:${key}`) ?? "{}") as Record<string, boolean>;
  } catch {
    return {};
  }
}

/** A chart with a chip per data type: tap to show or hide it. The chips are the legend; the choice is
 *  remembered on this device per chart. A "labels" item hides the text on markers (cleaner). */
export function ToggleChart({ items, storageKey, label, height = 260, percent, range, fixed, unit }: {
  items: ChartItem[]; storageKey: string; label: string; height?: number; percent?: boolean;
  range?: [number, number]; fixed?: [number, number]; unit?: string;
}) {
  const [shown, setShown] = useState<Record<string, boolean>>(() => loadShown(storageKey));
  const isOn = (it: ChartItem) => shown[it.id] ?? it.on ?? true;
  const toggle = (id: string, now: boolean) => {
    const next = { ...shown, [id]: !now };
    setShown(next);
    try { localStorage.setItem(`chart:${storageKey}`, JSON.stringify(next)); } catch { /* private mode: not remembered */ }
  };
  const { lines, refs, marks } = useMemo(() => {
    const labels = items.find((i) => i.kind === "labels");
    const withText = labels ? (shown[labels.id] ?? labels.on ?? true) : true;
    const on = (it: ChartItem) => shown[it.id] ?? it.on ?? true;
    return {
      lines: items.flatMap((i) => (i.kind === "line" && on(i) && i.line.data.length ? [i.line] : [])),
      refs: items.flatMap((i) => (i.kind === "ref" && on(i) ? [{ price: i.price, label: i.label, color: i.color }] : [])),
      marks: items.flatMap((i) => (i.kind === "marks" && on(i) ? i.marks.map((m) => (withText ? m : { ...m, text: "" })) : [])),
    };
  }, [items, shown]);
  return (
    <div>
      <div className="mb-3 flex flex-wrap gap-1.5" role="group" aria-label={`${label}: show or hide`}>
        {items.map((it) => {
          const on = isOn(it);
          const empty = it.kind === "line" && it.line.data.length === 0;
          return (
            <button key={it.id} type="button" aria-pressed={on} disabled={empty} onClick={() => toggle(it.id, on)}
                    title={empty ? "Nothing recorded for this market" : on ? "Hide" : "Show"}
                    className={clsx("flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[10px] uppercase tracking-[0.06em]",
                                    on ? "border-line2 text-fg" : "border-line text-faint line-through", empty && "opacity-30")}>
              <span aria-hidden className={clsx("inline-block", it.kind === "marks" ? "h-2 w-2 rounded-full" : it.kind === "labels" ? "text-[9px]" : "h-0.5 w-3",
                                                   (it.kind === "ref" || (it.kind === "line" && it.line.dashed)) && "border-t border-dashed bg-transparent")}
                    style={it.kind === "labels" ? undefined : it.kind === "ref" || (it.kind === "line" && it.line.dashed) ? { borderColor: it.color } : { background: it.color }}>
                {it.kind === "labels" ? "Aa" : null}
              </span>
              {it.label}
            </button>
          );
        })}
      </div>
      {lines.length === 0 ? <div style={{ height }} className="flex items-center justify-center rounded-md border border-dashed border-line2 text-xs text-muted">Everything is hidden: tap a chip above.</div>
        : <LineChart lines={lines} refs={refs} marks={marks} height={height} percent={percent} label={label} range={range} fixed={fixed} unit={unit} titles={false} />}
    </div>
  );
}
