import { get } from "../lib/api";
import { num, pct } from "../lib/format";
import type { GridRow } from "../lib/types";
import { color } from "./Chart";

/** Graph types a board tile can carry (D47). The member picks how many (0–4) and which. */
export const GRAPH_KINDS = {
  price: "Price vs price to beat",
  pup: "Model vs market P(Up)",
  sides: "Cost of each side",
  algos: "Algos' P(Up)",
} as const;
export type GraphKind = keyof typeof GRAPH_KINDS;
export const MAX_GRAPHS = 4;

type Sample = { idx?: number; live?: number; pup?: number; mid?: number; bid?: number; ask?: number; algo?: number };
type Hist = { points: Map<number, Sample>; loading: boolean };

/** One history per window, shared by every tile and graph showing it: what the server has recorded
 *  since the open (fetched once), then the live feed's values second by second. */
const store = new Map<string, Hist>();
type Series = { index: [number, number][]; spot: [number, number][]; fair: [number, number | null, number | null][]; book?: [number, number | null, number | null][] };

function put(h: Hist, ms: number, s: Sample) {
  const k = Math.floor(ms / 1000);
  h.points.set(k, { ...h.points.get(k), ...s });
}

export function windowHistory(r: GridRow): Hist {
  let h = store.get(r.slug);
  if (!h) {
    h = { points: new Map(), loading: true };
    store.set(r.slug, h);
    const hh = h;
    get<Series>(`/api/markets/${r.slug}/series`).then((d) => {
      for (const [t, v] of d.index ?? []) put(hh, t, { idx: v });
      for (const [t, v] of d.spot ?? []) put(hh, t, { live: v });
      for (const [t, p, m] of d.fair ?? []) put(hh, t, { ...(p != null ? { pup: p } : {}), ...(m != null ? { mid: m } : {}) });
      for (const [t, b, a] of d.book ?? []) put(hh, t, { ...(b != null ? { bid: b } : {}), ...(a != null ? { ask: a } : {}) });
    }).catch(() => undefined).finally(() => { hh.loading = false; });
    // forget windows that ended long ago
    for (const [slug] of store) if (store.size > 60) store.delete(slug);
  }
  const s: Sample = {};
  if (r.index_value != null) s.idx = Number(r.index_value);
  if (r.live_value != null) s.live = Number(r.live_value);
  if (r.p_up != null) s.pup = r.p_up;
  if (r.bid != null) s.bid = Number(r.bid);
  if (r.ask != null) s.ask = Number(r.ask);
  if (r.bid != null && r.ask != null) s.mid = (Number(r.bid) + Number(r.ask)) / 2;
  if (r.ensemble?.usable !== false && r.ensemble?.p_up != null) s.algo = r.ensemble.p_up;
  put(h, Date.now(), s);
  return h;
}

type Line = { pts: [number, number][]; color: string; dashed?: boolean; label: string };

/** A small, clean line chart: no axes, a dashed reference line, the last value of each line. */
export function Spark({ lines, refY, refLabel, domain, height = 64, fmt }: {
  lines: Line[]; refY?: number | null; refLabel?: string; domain?: [number, number]; height?: number; fmt: (v: number) => string;
}) {
  const all = lines.flatMap((l) => l.pts);
  if (all.length < 2) return <div style={{ height }} className="flex items-center justify-center text-[10px] text-muted">collecting…</div>;
  const xs = all.map((p) => p[0]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs);
  const ys = [...all.map((p) => p[1]), ...(refY != null ? [refY] : [])];
  let [y0, y1] = domain ?? [Math.min(...ys), Math.max(...ys)];
  if (y1 - y0 < 1e-9) { y0 -= 1; y1 += 1; }
  const pad = (y1 - y0) * 0.08;
  if (!domain) { y0 -= pad; y1 += pad; }
  const W = 300, H = 100;
  const X = (x: number) => ((x - x0) / Math.max(1, x1 - x0)) * W;
  const Y = (y: number) => H - ((y - y0) / (y1 - y0)) * H;
  return (
    <div className="relative" style={{ height }}>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="h-full w-full overflow-visible" aria-hidden>
        {refY != null && <line x1={0} x2={W} y1={Y(refY)} y2={Y(refY)} stroke={color.warn()} strokeDasharray="4 4" strokeWidth={1} vectorEffect="non-scaling-stroke" />}
        {lines.map((l) => l.pts.length > 1 && (
          <polyline key={l.label} fill="none" stroke={l.color} strokeWidth={1.6} strokeDasharray={l.dashed ? "3 3" : undefined}
                    vectorEffect="non-scaling-stroke" points={l.pts.map(([x, y]) => `${X(x).toFixed(1)},${Y(y).toFixed(1)}`).join(" ")} />
        ))}
      </svg>
      <div className="num pointer-events-none absolute right-0 top-0 flex flex-col items-end text-[10px] leading-3">
        {lines.map((l) => l.pts.length > 0 && <span key={l.label} style={{ color: l.color }}>{fmt(l.pts[l.pts.length - 1][1])}</span>)}
      </div>
      {refY != null && refLabel && <span className="num pointer-events-none absolute left-0 text-[9px] text-warn" style={{ top: `calc(${(Y(refY) / H) * 100}% - 10px)` }}>{refLabel}</span>}
    </div>
  );
}

function series(h: Hist, from: number, pick: (s: Sample) => number | undefined): [number, number][] {
  const out: [number, number][] = [];
  for (const [k, s] of [...h.points.entries()].sort((a, b) => a[0] - b[0])) {
    if (k * 1000 < from) continue;
    const v = pick(s);
    if (v != null && Number.isFinite(v)) out.push([k, v]);
  }
  return out;
}

/** One graph on a tile, from the window's open to now. */
export function TileGraph({ r, kind, height = 64 }: { r: GridRow; kind: GraphKind; height?: number }) {
  const h = windowHistory(r);
  const from = r.window_start_ms - 30_000;
  const legend = (items: [string, string, boolean?][]) => (
    <div className="flex flex-wrap gap-x-2 text-[10px] text-muted">
      <span className="text-fg/80">{GRAPH_KINDS[kind]}</span>
      {items.map(([l, c, d]) => <span key={l} className="flex items-center gap-1"><span className="inline-block h-0.5 w-2.5" style={d ? { borderTop: `1px dashed ${c}` } : { background: c }} />{l}</span>)}
    </div>
  );
  if (kind === "price") {
    const ptb = r.price_to_beat != null ? Number(r.price_to_beat) : null;
    return <div>{legend([["60 s avg", color.info()], ["live", color.muted(), true]])}
      <Spark height={height} fmt={(v) => num(v)} refY={ptb} refLabel="to beat"
             lines={[{ label: "avg", color: color.info(), pts: series(h, from, (s) => s.idx) },
                     { label: "live", color: color.muted(), dashed: true, pts: series(h, from, (s) => s.live) }]} /></div>;
  }
  if (kind === "pup") {
    return <div>{legend([["model", color.lock()], ["market", color.info()]])}
      <Spark height={height} fmt={(v) => pct(v, 0)} domain={[0, 1]} refY={0.5}
             lines={[{ label: "model", color: color.lock(), pts: series(h, from, (s) => s.pup) },
                      { label: "market", color: color.info(), pts: series(h, from, (s) => s.mid) }]} /></div>;
  }
  if (kind === "sides") {
    return <div>{legend([["buy UP", color.up()], ["buy DOWN", color.down()]])}
      <Spark height={height} fmt={(v) => `${(v * 100).toFixed(0)}¢`} domain={[0, 1]} refY={0.5}
             lines={[{ label: "up", color: color.up(), pts: series(h, from, (s) => s.ask) },
                      { label: "down", color: color.down(), pts: series(h, from, (s) => (s.bid != null ? 1 - s.bid : undefined)) }]} /></div>;
  }
  return <div>{legend([["algos", color.lock()], ["market", color.info()]])}
    <Spark height={height} fmt={(v) => pct(v, 0)} domain={[0, 1]} refY={0.5}
           lines={[{ label: "algos", color: color.lock(), pts: series(h, from, (s) => s.algo) },
                    { label: "market", color: color.info(), pts: series(h, from, (s) => s.mid) }]} /></div>;
}
