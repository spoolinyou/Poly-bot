import clsx from "clsx";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { color, ToggleChart, type ChartItem, type Pt } from "../components/Chart";
import { buyPrice, SidePrices, type Quote } from "../components/SidePrices";
import { Card, Empty, ErrorBox, Spinner, StateBadge, TitleBlock } from "../components/ui";
import { callLabel, callMarks, callsOf, type SignalEvent } from "../lib/calls";
import { clock, num, pct } from "../lib/format";
import { useApi } from "../lib/hooks";
import { HORIZON_LABEL } from "../lib/types";

type Row = { slug: string; asset: string; horizon: string; window_end: string; outcome: string | null; result: string; final_side: string | null; flips: number };
type Meta = {
  market: { slug: string; asset: string; horizon: string; index_symbol: string; window_start: string; window_end: string;
    price_to_beat: string | null; settlement_price: string | null; outcome: string | null };
  signals: SignalEvent[];
};
type Series = { index: Pt[]; spot: Pt[]; fair: [number, number | null, number | null][]; book?: Quote[] };

const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });
const verdict = (r: string) => (r === "WIN" ? "right" : r === "LOSS" ? "wrong" : "no call");

/** One settled market: the whole window on a chart, and each call with whether it was right. */
function Snapshot({ slug }: { slug: string }) {
  const meta = useApi<Meta>(`/api/markets/${slug}`, [slug]);
  const series = useApi<Series>(`/api/markets/${slug}/series`, [slug]);
  const m = meta.data?.market;
  const calls = useMemo(() => callsOf(meta.data?.signals ?? []), [meta.data]);
  const leanMarks = useMemo(() => callMarks(calls.filter((c) => c.call === "LEAN")), [calls]);
  const callMks = useMemo(() => callMarks(calls.filter((c) => c.call !== "LEAN")), [calls]);
  const lines = useMemo(() => [
    { id: "index", label: "Index (settles)", color: color.info(), data: series.data?.index ?? [] },
    ...(series.data?.spot?.length ? [{ id: "spot", label: "Spot median", color: color.muted(), data: series.data.spot, dashed: true, width: 1 as const }] : []),
  ], [series.data]);
  const fair = useMemo(() => {
    const all = series.data?.fair ?? [];
    return [
      { id: "fair", label: "Model P(Up)", color: color.lock(), data: all.filter((p) => p[1] != null).map((p) => [p[0], p[1] as number] as Pt) },
      { id: "mid", label: "Market price (Up)", color: color.info(), data: all.filter((p) => p[2] != null).map((p) => [p[0], p[2] as number] as Pt), width: 1 as const },
    ];
  }, [series.data]);
  const priceItems = useMemo<ChartItem[]>(() => [
    { id: "index", label: "Index (settles)", color: color.info(), kind: "line", line: lines[0] },
    { id: "spot", label: "Spot median", color: color.muted(), kind: "line", line: lines[1] ?? { id: "spot", label: "Spot median", color: color.muted(), data: [], dashed: true } },
    ...(m?.price_to_beat ? [{ id: "ptb", label: "Price to beat", color: color.warn(), kind: "ref" as const, price: Number(m.price_to_beat) }] : []),
    { id: "calls", label: "Calls", color: color.info(), kind: "marks", marks: callMks },
    { id: "leans", label: "Leans", color: color.muted(), kind: "marks", marks: leanMarks, on: false },
    { id: "labels", label: "Labels", color: color.muted(), kind: "labels" },
  ], [lines, m?.price_to_beat, callMks, leanMarks]);
  const fairItems = useMemo<ChartItem[]>(() => [
    { id: "fair", label: "Model P(Up)", color: color.lock(), kind: "line", line: fair[0] },
    { id: "mid", label: "Market price (Up)", color: color.info(), kind: "line", line: fair[1] },
    { id: "even", label: "50%", color: color.muted(), kind: "ref", price: 0.5, on: false },
  ], [fair]);
  const span = useMemo<[number, number] | undefined>(() => (m ? [Date.parse(m.window_start) - 15_000, Date.parse(m.window_end) + 5_000] : undefined), [m]);

  if (meta.error) return <ErrorBox error={meta.error} />;
  if (!m) return <div className="flex justify-center p-10"><Spinner /></div>;
  const moved = m.price_to_beat && m.settlement_price ? Number(m.settlement_price) - Number(m.price_to_beat) : null;
  return (
    <div className="space-y-3" data-testid="review-snapshot">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h2 className="text-base font-semibold uppercase">{m.asset} <span className="font-normal normal-case text-muted">{HORIZON_LABEL[m.horizon] ?? m.horizon} · {day(m.window_start)} {clock(m.window_start, false)}–{clock(m.window_end, false)}</span></h2>
        <Link className="text-xs text-info" to={`/market/${m.slug}`}>full market page →</Link>
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <div className="rounded-lg border border-line bg-panel2 px-3 py-2"><div className="text-[11px] uppercase text-muted">Price to beat</div><div className="num font-semibold">{m.price_to_beat ? num(m.price_to_beat) : "—"}</div></div>
        <div className="rounded-lg border border-line bg-panel2 px-3 py-2"><div className="text-[11px] uppercase text-muted">Settled at</div><div className="num font-semibold">{m.settlement_price ? num(m.settlement_price) : "—"}</div></div>
        <div className="rounded-lg border border-line bg-panel2 px-3 py-2"><div className="text-[11px] uppercase text-muted">Move</div><div className={clsx("num font-semibold", moved != null && (moved >= 0 ? "text-up" : "text-down"))}>{moved == null ? "—" : `${moved >= 0 ? "+" : "−"}${num(Math.abs(moved))}`}</div></div>
        <div className="rounded-lg border border-line bg-panel2 px-3 py-2"><div className="text-[11px] uppercase text-muted">Result</div><div className={clsx("font-semibold", m.outcome === "UP" ? "text-up" : m.outcome === "DOWN" ? "text-down" : "text-muted")}>{m.outcome ? (m.outcome === "UP" ? "▲ UP" : "▼ DOWN") : "not settled"}</div></div>
      </div>
      {series.error ? <ErrorBox error={series.error} /> : <ToggleChart storageKey="review-price" label="Whole-window price chart" items={priceItems} range={span} height={280} />}
      <p className="text-xs text-muted">Whole window. Tap a chip to show or hide that line or marker (remembered on this device). Above the price to beat at the end = UP. Arrows: calls with confidence; ⏸ = trading was paused. Drag to move in time, pinch or scroll to zoom.</p>
      <div>
        <h3 className="mb-1 text-sm font-semibold">What each side cost, start to finish (1¢–99¢)</h3>
        <SidePrices book={series.data?.book ?? []} calls={calls} outcome={m.outcome} range={span} storageKey="review-sides" />
        <p className="mt-1 text-xs text-muted">Green: the price to buy UP. Red: the price to buy DOWN. The side that wins ends near 99¢, the other near 1¢. Each arrow is a call with the price you could have bought that side for at that moment, and ✓ or ✗ for whether it was right.</p>
      </div>
      <div>
        <h3 className="mb-1 text-sm font-semibold">The model's P(Up) against the market's</h3>
        <ToggleChart storageKey="review-fair" label="Model confidence and market price" items={fairItems} percent height={170} range={span} />
      </div>
      <div>
        <h3 className="mb-1 text-sm font-semibold">Every call in this market</h3>
        {calls.length === 0 ? <p className="text-xs text-muted">No lean or call was recorded in this window.</p> : (
          <div className="overflow-x-auto">
            <table className="rt w-full min-w-[520px] text-xs">
              <thead><tr><th className="th">Time</th><th className="th">Into window</th><th className="th">Call</th><th className="th text-right">Confidence</th><th className="th text-right">Could buy at</th><th className="th">Was it right?</th><th className="th text-right">Per $1 contract</th></tr></thead>
              <tbody>
                {calls.map((c, i) => {
                  const frac = (Date.parse(c.ts) - Date.parse(m.window_start)) / Math.max(1, Date.parse(m.window_end) - Date.parse(m.window_start));
                  const right = m.outcome && c.side ? c.side === m.outcome : null;
                  const paid = buyPrice(series.data?.book ?? [], Date.parse(c.ts), c.side) ?? c.price;
                  return (
                    <tr key={i} className="border-t border-line">
                      <td className="td num text-muted">{clock(c.ts)}</td>
                      <td className="td num">{frac < 0 ? "before open" : `${(Math.min(1, frac) * 100).toFixed(0)}%`}</td>
                      <td className="td"><StateBadge state={c.call} side={c.side} />{c.call === "NO_TRADE_NO_EDGE" && c.side && <span className={c.side === "UP" ? "text-up" : "text-down"}> {c.side}</span>}{c.paused && <span className="text-warn" title={`Trading was paused: ${c.why}`}> ⏸</span>}</td>
                      <td className="td num text-right">{pct(c.confidence)}</td>
                      <td className="td num text-right">{paid == null ? "—" : `${(paid * 100).toFixed(0)}¢`}</td>
                      <td className={clsx("td font-semibold", right == null ? "text-muted" : right ? "text-up" : "text-down")}>{right == null ? "—" : right ? "✓ right" : "✗ wrong"}{c.call === "LEAN" && <span className="font-normal text-muted"> (lean, not a call)</span>}</td>
                      <td className={clsx("td num text-right", right == null || paid == null ? "text-muted" : right ? "text-up" : "text-down")}>{right == null || paid == null ? "—" : right ? `+${((1 - paid) * 100).toFixed(0)}¢` : `−${(paid * 100).toFixed(0)}¢`}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        <p className="mt-1 text-[11px] text-muted">{callLabel("LOCKED")} is the final call; otherwise the last CALLED side is graded. A call that reversed and never came back counts as wrong for the market, even when the side it ended on won. "Per $1 contract" is what one contract bought at that price would have made or lost at settlement, before the fee (about 1–2¢) and slippage. A right call is not a profitable one: compare the price paid with how often that kind of call is right on the Calls page.</p>
      </div>
    </div>
  );
}

export default function ReviewPage() {
  const [horizon, setHorizon] = useState("5m");
  const [asset, setAsset] = useState("");
  const [days, setDays] = useState("2");
  const qs = `limit=500&days=${days}&source=live${horizon ? `&horizon=${horizon}` : ""}${asset ? `&asset=${asset}` : ""}`;
  const list = useApi<{ calls: Row[] }>(`/api/calls/recent?${qs}`, [qs]);
  const rows = list.data?.calls ?? [];
  const [slug, setSlug] = useState<string | null>(null);
  const idx = rows.findIndex((r) => r.slug === slug);
  useEffect(() => { if (rows.length && idx < 0) setSlug(rows[0].slug); }, [rows, idx]);
  const go = (d: number) => { const j = Math.min(rows.length - 1, Math.max(0, (idx < 0 ? 0 : idx) + d)); if (rows[j]) setSlug(rows[j].slug); };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement | null)?.tagName === "SELECT") return;
      if (e.key === "ArrowLeft") go(1);
      if (e.key === "ArrowRight") go(-1);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-2">
        <TitleBlock index="03" label="Review" title="Every market, one at a time" sub="Replay a window: the price, the calls, the book." />
        <select aria-label="Window" className="input select-pill" value={horizon} onChange={(e) => setHorizon(e.target.value)}>
          <option value="">All windows</option>{["5m", "15m", "1h", "4h", "1d"].map((h) => <option key={h} value={h}>{h}</option>)}
        </select>
        <select aria-label="Coin" className="input select-pill" value={asset} onChange={(e) => setAsset(e.target.value)}>
          <option value="">All coins</option>{["btc", "eth", "sol", "xrp"].map((a) => <option key={a} value={a}>{a.toUpperCase()}</option>)}
        </select>
        <select aria-label="Period" className="input select-pill" value={days} onChange={(e) => setDays(e.target.value)}>
          <option value="1">Last 24 h</option><option value="2">Last 2 days</option><option value="7">Last 7 days</option>
        </select>
      </div>
      <ErrorBox error={list.error} />
      {!list.data ? <div className="flex justify-center p-10"><Spinner /></div> : rows.length === 0 ? <Empty>No settled markets for these filters yet.</Empty> : (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_300px]">
          <Card>
            <div className="mb-3 flex items-center gap-2">
              <button className="btn-ghost text-xs" onClick={() => go(1)} disabled={idx >= rows.length - 1} aria-label="Earlier market">← Earlier</button>
              <span className="num text-xs text-muted">{idx < 0 ? "" : `${rows.length - idx} of ${rows.length}`}</span>
              <button className="btn-ghost text-xs" onClick={() => go(-1)} disabled={idx <= 0} aria-label="Later market">Later →</button>
              <span className="ml-auto hidden text-[11px] text-muted sm:inline">← → keys also step through time</span>
            </div>
            {slug && <Snapshot key={slug} slug={slug} />}
          </Card>
          <Card title="Settled markets (newest first)">
            <ul className="max-h-[70vh] space-y-0.5 overflow-y-auto text-xs" data-testid="review-list">
              {rows.map((r) => (
                <li key={r.slug}>
                  <button onClick={() => setSlug(r.slug)} className={clsx("flex w-full items-center justify-between gap-2 rounded px-2 py-1 text-left hover:bg-panel2", r.slug === slug && "bg-panel2 ring-1 ring-info/50")}>
                    <span className="num text-muted">{day(r.window_end)} {clock(r.window_end, false)}</span>
                    <span className="uppercase">{r.asset} <span className="normal-case text-muted">{r.horizon}</span></span>
                    <span className={r.outcome === "UP" ? "text-up" : r.outcome === "DOWN" ? "text-down" : "text-muted"}>{r.outcome ?? "—"}</span>
                    <span className={clsx("w-12 text-right font-semibold", r.result === "WIN" ? "text-up" : r.result === "LOSS" ? "text-down" : "text-muted")}>{verdict(r.result)}</span>
                  </button>
                </li>
              ))}
            </ul>
          </Card>
        </div>
      )}
    </div>
  );
}
