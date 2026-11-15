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
import { clock } from "../lib/format";
import { useEffect, useRef } from "react";

export type Pt = [number, number]; // [ms, value]
export type Line = { id: string; label: string; color: string; data: Pt[]; dashed?: boolean; width?: 1 | 2 | 3 };
export type Mark = { t: number; text: string; color: string; position?: "aboveBar" | "belowBar" | "inBar"; shape?: "circle" | "arrowUp" | "arrowDown" | "square" };

function cssVar(name: string, fallback: string): string {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

export const color = {
  up: () => cssVar("--color-up", "#34d399"),
  down: () => cssVar("--color-down", "#f87171"),
  info: () => cssVar("--color-info", "#60a5fa"),
  lock: () => cssVar("--color-lock", "#a78bfa"),
  warn: () => cssVar("--color-warn", "#fbbf24"),
  muted: () => cssVar("--color-muted", "#8b98bd"),
};

/** Seconds-resolution data: one point per second (last wins), sorted. */
function toSeries(data: Pt[]) {
  const bySec = new Map<number, number>();
  for (const [ms, v] of data) if (Number.isFinite(v)) bySec.set(Math.floor(ms / 1000), v);
  return [...bySec.entries()].sort((a, b) => a[0] - b[0]).map(([t, value]) => ({ time: t as UTCTimestamp, value }));
}

/** Line chart (lightweight-charts) with optional horizontal reference lines and markers. */
export function LineChart({ lines, refs = [], marks = [], height = 260, percent = false, label, range, fixed, unit }: {
  lines: Line[]; refs?: { price: number; label: string; color: string }[]; marks?: Mark[]; height?: number; percent?: boolean; label: string;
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

  useEffect(() => {
    if (!box.current) return;
    const c = createChart(box.current, {
      height,
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: cssVar("--color-muted", "#8b98bd"), fontSize: 11 },
      grid: { vertLines: { color: cssVar("--color-line", "#263257") + "55" }, horzLines: { color: cssVar("--color-line", "#263257") + "55" } },
      rightPriceScale: { borderColor: cssVar("--color-line", "#263257") },
      timeScale: { borderColor: cssVar("--color-line", "#263257"), timeVisible: true, secondsVisible: true,
                   tickMarkFormatter: (t: Time) => clock((t as number) * 1000) },
      // 12-hour clock in the viewer's time zone (the library's default is 24-hour UTC)
      localization: { timeFormatter: (t: Time) => clock((t as number) * 1000),
                      ...(percent ? { priceFormatter: (p: number) => `${(p * 100).toFixed(1)}%` } : {}),
                      ...(unit ? { priceFormatter: (p: number) => `${p.toFixed(0)}${unit}` } : {}) },
      crosshair: { mode: 0 },
    });
    chart.current = c;
    const s = series.current;
    return () => {
      c.remove();
      chart.current = null;
      s.clear();
      markers.current = null;
      refLines.current = [];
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
        s = c.addSeries(LineSeries, { color: l.color, lineWidth: l.width ?? 2, lineStyle: l.dashed ? LineStyle.Dashed : LineStyle.Solid, title: l.label, priceLineVisible: false, lastValueVisible: true,
                                        ...(fixed ? { autoscaleInfoProvider: () => ({ priceRange: { minValue: fixed[0], maxValue: fixed[1] } }) } : {}) });
        series.current.set(l.id, s);
      }
      s.setData(toSeries(l.data));
    }
    for (const [id, s] of series.current) if (!seen.has(id)) { c.removeSeries(s); series.current.delete(id); }
    const first = series.current.values().next().value as ISeriesApi<"Line"> | undefined;
    if (first) {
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

  return <div ref={box} role="img" aria-label={label} style={{ height }} className="w-full" />;
}
