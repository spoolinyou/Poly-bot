import clsx from "clsx";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { color, LineChart, type Mark, type Pt } from "../components/Chart";
import { SidePrices, type Quote } from "../components/SidePrices";
import { Card, Empty, ErrorBox, ModeTag, Spinner, StateBadge } from "../components/ui";
import { useAuth } from "../lib/auth";
import { cents, clock, countdown, num, pct, time, usd } from "../lib/format";
import { useApi, useLive, useNow } from "../lib/hooks";
import { STATE_STYLE } from "../lib/states";
import { HORIZON_LABEL, type Grid, type MarketLive } from "../lib/types";
import { AlgoTable, FlipWatchLine } from "./Grid";

type Meta = {
  market: {
    slug: string; asset: string; horizon: string; index_symbol: string; window_start: string; window_end: string;
    price_to_beat: string | null; settlement_price: string | null; outcome: string | null; status: string;
    rule_status: string; rule_reason: string; rules_text: string; fee_coefficient: string | null; tick_size: string; min_qty: string;
  };
  signals: { ts: string; state: string; prev_state: string | null; side: string | null; confidence: number | null; edge: number | null; fair_up: number | null; market_price: number | null; reason: string; call?: string | null }[];
  trades?: { id: string; mode: string; side: string; qty: string; avg_cost: string; fees: string; outcome: string | null; pnl: string | null; strategy_id: string; state_at_entry: string; opened_at: string }[];
};
type Series = { index: Pt[]; spot: Pt[]; fair: [number, number | null, number | null][]; book?: Quote[] };

function Ladder({ book }: { book: MarketLive | null }) {
  if (!book) return <Empty>No live order book (the market may have closed).</Empty>;
  const asks = [...book.asks].slice(0, 10).reverse();
  const bids = book.bids.slice(0, 10);
  const max = Math.max(1, ...[...asks, ...bids].map(([, q]) => Number(q)));
  const row = ([p, q]: [string, string], side: "ask" | "bid") => (
    <tr key={`${side}${p}`} className="relative">
      <td className={clsx("num px-2 py-0.5 text-xs", side === "ask" ? "text-down" : "text-up")}>{p}</td>
      <td className="num relative px-2 py-0.5 text-right text-xs">
        <span className={clsx("absolute inset-y-0 right-0", side === "ask" ? "bg-down/15" : "bg-up/15")} style={{ width: `${(Number(q) / max) * 100}%` }} />
        <span className="relative">{num(q, 0)}</span>
      </td>
      <td className="num px-2 py-0.5 text-right text-xs text-muted">{(1 - Number(p)).toFixed(2)}</td>
    </tr>
  );
  const spread = book.asks[0] && book.bids[0] ? (Number(book.asks[0][0]) - Number(book.bids[0][0])).toFixed(2) : "—";
  return (
    <table className="w-full">
      <thead><tr><th className="th">Up price</th><th className="th text-right">Contracts</th><th className="th text-right">Down ≈</th></tr></thead>
      <tbody>
        {asks.map((l) => row(l, "ask"))}
        <tr><td colSpan={3} className="py-1 text-center text-[11px] text-muted">spread {spread}</td></tr>
        {bids.map((l) => row(l, "bid"))}
      </tbody>
    </table>
  );
}

export default function MarketPage() {
  const { slug = "" } = useParams();
  const { can } = useAuth();
  const now = useNow(500);
  const meta = useApi<Meta>(`/api/markets/${slug}`, [slug]);
  const series = useApi<Series>(`/api/markets/${slug}/series`, [slug]);
  const book = useLive<MarketLive>(`market:${slug}`, "market", `/api/live/market/${slug}`, (d) => d?.slug === slug);
  const grid = useLive<Grid>("grid", "grid", "/api/live/grid");
  const row = grid?.markets.find((r) => r.slug === slug) ?? null;

  // Live points appended on top of the stored series.
  const [liveIdx, setLiveIdx] = useState<Pt[]>([]);
  const [liveFair, setLiveFair] = useState<[number, number | null, number | null][]>([]);
  const lastTs = useRef<number | null>(null);
  useEffect(() => { setLiveIdx([]); setLiveFair([]); lastTs.current = null; }, [slug]);
  useEffect(() => {
    if (!row || !grid?.ts || grid.ts === lastTs.current) return;
    lastTs.current = grid.ts;
    if (row.index_value != null) setLiveIdx((a) => [...a.slice(-3600), [grid.ts as number, Number(row.index_value)]]);
    const mid = row.bid != null && row.ask != null ? (Number(row.bid) + Number(row.ask)) / 2 : null;
    setLiveFair((a) => [...a.slice(-3600), [grid.ts as number, row.p_up, mid]]);
  }, [grid?.ts, row]);

  const m = meta.data?.market;
  const ptb = row?.price_to_beat ?? m?.price_to_beat ?? null;
  const priceLines = useMemo(() => {
    const idx = [...(series.data?.index ?? []), ...liveIdx];
    return [
      { id: "index", label: "Index (settles)", color: color.info(), data: idx },
      ...(series.data?.spot?.length ? [{ id: "spot", label: "Spot median", color: color.muted(), data: series.data.spot, dashed: true, width: 1 as const }] : []),
    ];
  }, [series.data, liveIdx]);
  const refs = useMemo(() => (ptb ? [{ price: Number(ptb), label: "Price to beat", color: color.warn() }] : []), [ptb]);
  const fairLines = useMemo(() => {
    const all = [...(series.data?.fair ?? []), ...liveFair];
    return [
      { id: "fair", label: "Model P(Up)", color: color.lock(), data: all.filter((p) => p[1] != null).map((p) => [p[0], p[1] as number] as Pt) },
      { id: "mid", label: "Market mid", color: color.info(), data: all.filter((p) => p[2] != null).map((p) => [p[0], p[2] as number] as Pt), width: 1 as const },
    ];
  }, [series.data, liveFair]);
  // Every call of the window, including calls made while trading was paused; a repeat of the same
  // call on the same side is drawn once.
  const calls = useMemo(() => {
    const out: { ts: string; call: string; side: string | null; confidence: number | null; paused: boolean }[] = [];
    for (const s of meta.data?.signals ?? []) {
      const paused = s.state === "NO_TRADE_RISK";
      const call = paused ? s.call ?? "" : s.state;
      if (!["LEAN", "CALLED", "NO_TRADE_NO_EDGE", "LOCKED", "FLIPPED", "LOCKED_AT_RISK"].includes(call)) continue;
      const last = out[out.length - 1];
      if (last && last.call === call && last.side === s.side) continue;
      out.push({ ts: s.ts, call, side: s.side, confidence: s.confidence, paused });
    }
    return out;
  }, [meta.data]);
  const marks: Mark[] = useMemo(() => calls.map((s) => ({
    t: Date.parse(s.ts),
    text: `${s.call === "NO_TRADE_NO_EDGE" ? "CALLED (no edge)" : STATE_STYLE[s.call]?.label ?? s.call}${s.confidence != null ? ` ${(s.confidence * 100).toFixed(0)}%` : ""}${s.paused ? " ⏸" : ""}`,
    color: s.call === "LOCKED" ? color.lock() : s.call === "FLIPPED" || s.call === "LOCKED_AT_RISK" ? color.warn() : s.call === "LEAN" ? color.muted() : color.info(),
    shape: s.call === "LEAN" ? "circle" : s.side === "UP" ? "arrowUp" : s.side === "DOWN" ? "arrowDown" : "circle", position: s.side === "DOWN" ? "aboveBar" : "belowBar",
  })), [calls]);
  const span = useMemo<[number, number] | undefined>(() => {
    const mk = meta.data?.market;
    return mk ? [Date.parse(mk.window_start) - 15_000, Date.parse(mk.window_end) + 5_000] : undefined;
  }, [meta.data]);

  if (meta.error) return <ErrorBox error={meta.error} />;
  if (!m) return <div className="flex justify-center p-10"><Spinner /></div>;
  const end = Date.parse(m.window_end);
  const left = Math.max(0, (end - now) / 1000);
  const settled = !!m.outcome;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <Link to="/grid" className="text-sm text-info">← Live</Link>
        <h1 className="text-lg font-semibold uppercase">{m.asset} <span className="font-normal normal-case text-muted">{HORIZON_LABEL[m.horizon] ?? m.horizon} · {clock(m.window_start, false)}–{clock(m.window_end, false)}</span></h1>
        {row ? <StateBadge state={row.blocked && row.call_state ? row.call_state : row.state} side={row.side} /> : settled ? <StateBadge state="RESOLVED" side={m.outcome === "UP" ? "UP" : "DOWN"} /> : null}
        {row?.blocked && <span title="The call still stands and is graded; only trading is paused." className="rounded border border-warn/40 bg-warn/10 px-1.5 py-0.5 text-[11px] font-semibold text-warn">TRADE PAUSED · {row.blocked}</span>}
        <span className="num ml-auto text-sm text-muted">{settled ? `settled ${m.outcome}` : left > 0 ? `${countdown(left)} left` : "settling…"}</span>
      </div>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-6">
        <div className="card"><div className="text-[11px] uppercase text-muted">Price to beat</div><div className="num text-lg font-semibold">{ptb ? num(ptb) : "waiting"}</div></div>
        {!settled && <div className="card" title="The live index price, estimated from the constituent exchanges"><div className="text-[11px] uppercase text-muted">Price now (live)</div><div className="num text-lg font-semibold">{num(row?.live_value)}</div>{row?.live_value != null && ptb != null && <div className="num text-xs text-muted">{Number(row.live_value) - Number(ptb) >= 0 ? "+" : "−"}{num(Math.abs(Number(row.live_value) - Number(ptb)))} vs price to beat</div>}</div>}
        <div className="card" title="What settles the market: the average of the last 60 one-second index prints; it trails the live price by about 30 s in a move"><div className="text-[11px] uppercase text-muted">{settled ? "Settled at" : "60 s average (settles)"}</div><div className="num text-lg font-semibold">{num(settled ? m.settlement_price : row?.index_value)}</div>{!settled && row?.index_value != null && ptb != null && <div className="num text-xs text-muted">{Number(row.index_value) - Number(ptb) >= 0 ? "+" : "−"}{num(Math.abs(Number(row.index_value) - Number(ptb)))} vs price to beat</div>}</div>
        <div className="card"><div className="text-[11px] uppercase text-muted">Model P(Up)</div><div className="num text-lg font-semibold">{pct(row?.p_up ?? book?.fair_up)}</div>{book?.sd_close != null && <div className="num text-xs text-muted">close ≈ {num(book.mean_close)} ± {num(book.sd_close)}</div>}</div>
        <div className="card"><div className="text-[11px] uppercase text-muted">Market bid / ask (Up)</div><div className="num text-lg font-semibold">{row?.bid ?? "—"} / {row?.ask ?? "—"}</div></div>
        <div className="card"><div className="text-[11px] uppercase text-muted">Edge after fees</div><div className={clsx("num text-lg font-semibold", (row?.edge ?? 0) > 0 && "text-up")}>{cents(row?.edge)}</div></div>
      </div>
      {row?.reason && <p className="text-sm text-muted">{row.reason}</p>}
      {row && !settled && <FlipWatchLine f={row.flip} />}
      {row?.ensemble && row.ensemble.usable !== false && !settled && <AlgoTable v={row.ensemble} />}
      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="The whole window: price vs price to beat, with every call" className="lg:col-span-2">
          {series.error ? <ErrorBox error={series.error} /> : <LineChart label="Index price chart" lines={priceLines} refs={refs} marks={marks} range={span} height={320} />}
          <p className="mt-2 text-xs text-muted">The chart spans the full window ({clock(m.window_start, false)}–{clock(m.window_end, false)}, your time). Blue: the venue's 1-second settlement statistic (rolling 60 s average of the {m.index_symbol} index). Orange dashed: the price to beat — above it at the end settles UP, below settles DOWN. Grey: median spot price across US exchanges. Dots: leans. Arrows: calls, with the confidence; ⏸ = made while trading was paused.</p>
          {calls.length > 0 && (
            <ol className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs" data-testid="call-strip">
              {calls.map((c, i) => (
                <li key={i} className="whitespace-nowrap">
                  <span className="num text-muted">{clock(c.ts)}</span>{" "}
                  <StateBadge state={c.call} side={c.side} />{" "}
                  <span className="num">{pct(c.confidence)}</span>{c.paused && <span className="text-warn" title="Trading was paused when this call was made"> ⏸</span>}
                </li>
              ))}
            </ol>
          )}
        </Card>
        <Card title="Order book (Up)"><Ladder book={book} /></Card>
        <Card title="What each side cost, start to finish (1¢–99¢)" className="lg:col-span-2">
          <SidePrices book={series.data?.book ?? []} calls={calls.map((c) => ({ ...c, price: null, why: "" }))} outcome={m.outcome} range={span} />
          <p className="mt-2 text-xs text-muted">Green: price to buy UP. Red: price to buy DOWN. Arrows: calls, with the price that side cost then{m.outcome ? " and ✓/✗ for the result" : ""}. Stored prices load with the page; reload to refresh a live market.</p>
        </Card>
        <Card title="Model probability vs market price" className="lg:col-span-2">
          <LineChart label="Fair value chart" lines={fairLines} percent height={220} />
        </Card>
        <Card title="Recent trades">
          {(book?.trades ?? []).length === 0 ? <p className="text-xs text-muted">No trades seen yet.</p> : (
            <ul className="num space-y-0.5 text-xs">
              {[...(book?.trades ?? [])].reverse().map((t, i) => (
                <li key={`${t.t}-${i}`} className="flex justify-between"><span className="text-muted">{clock(t.t)}</span><span>{t.p}</span><span>{num(t.q, 0)}</span><span className="text-muted">{t.s}</span></li>
              ))}
            </ul>
          )}
        </Card>
        <Card title="Signal timeline" className="lg:col-span-2">
          {(meta.data?.signals ?? []).length === 0 ? <p className="text-xs text-muted">No state changes recorded.</p> : (
            <ol className="space-y-2 text-xs">
              {meta.data!.signals.map((s, i) => (
                <li key={i} className="flex flex-wrap items-start gap-2 border-l border-line pl-3">
                  <span className="num text-muted">{clock(s.ts)}</span>
                  <StateBadge state={s.state} side={s.side} />
                  {s.state === "NO_TRADE_RISK" && s.call && s.call !== "NO_TRADE_RISK" && <StateBadge state={s.call} side={s.side} />}
                  <span className="num">{pct(s.confidence)} · edge {cents(s.edge)}</span>
                  <span className="w-full text-muted">{s.reason}</span>
                </li>
              ))}
            </ol>
          )}
        </Card>
        <Card title="Resolution rule">
          <p className={clsx("mb-2 text-xs font-medium", m.rule_status === "RECOGNIZED" ? "text-up" : "text-warn")}>
            {m.rule_status === "RECOGNIZED" ? "Recognized rule — tradeable" : `Rule ${m.rule_status.toLowerCase()}: NO-TRADE (${m.rule_reason})`}
          </p>
          <p className="whitespace-pre-wrap text-xs text-muted">{m.rules_text}</p>
          <p className="mt-2 text-[11px] text-muted">Fee coefficient {m.fee_coefficient ?? "—"} · tick {m.tick_size} · min size {m.min_qty}</p>
        </Card>
      </div>
      {can("admin") && meta.data?.trades && (
        <Card title="Bot positions in this market">
          {meta.data.trades.length === 0 ? <p className="text-xs text-muted">None.</p> : (
            <div className="overflow-x-auto"><table className="rt w-full min-w-[640px]">
              <thead><tr>{["Opened", "Mode", "Strategy", "Side", "Contracts", "Avg cost", "Fees", "Result", "P&L"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
              <tbody>{meta.data.trades.map((t) => (
                <tr key={t.id} className="border-t border-line">
                  <td className="td num text-xs">{time(t.opened_at)}</td><td className="td"><ModeTag mode={t.mode} /></td><td className="td text-xs">{t.strategy_id}</td>
                  <td className={clsx("td", t.side === "UP" ? "text-up" : "text-down")}>{t.side}</td><td className="td num">{num(t.qty, 0)}</td><td className="td num">{t.avg_cost}</td>
                  <td className="td num">{usd(t.fees)}</td><td className="td">{t.outcome ?? "open"}</td><td className={clsx("td num", Number(t.pnl) >= 0 ? "text-up" : "text-down")}>{usd(t.pnl)}</td>
                </tr>
              ))}</tbody>
            </table></div>
          )}
        </Card>
      )}
    </div>
  );
}
