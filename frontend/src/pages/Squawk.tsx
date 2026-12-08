import clsx from "clsx";
import { Fragment, useMemo, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { color, LineChart, type Pt } from "../components/Chart";
import { Card, Empty, ErrorBox, Honest, Spinner, Stat, Tabs, Toggle, TitleBlock } from "../components/ui";
import { post } from "../lib/api";
import { useAuth } from "../lib/auth";
import { ago, ci, clock, pct, usd } from "../lib/format";
import { useApi } from "../lib/hooks";
import { BACKTEST_DRAFT_KEY } from "./Settings";

/** The honest P&L figure (backend research/pnl.py). */
type H = {
  n: number; net_pnl: number; wins: number; win_rate: number | null; win_ci: [number, number] | null;
  ev_trade: number | null; ev_trade_ci: [number | null, number | null] | null; ev_contract: number | null; ev_contract_ci: [number | null, number | null] | null;
  fees: number; slippage: number; max_drawdown: number; profit_factor: number | null; avg_price: number | null; break_even: number | null;
  stops: { n: number; net_vs_hold: number; saved: number; cost: number }; exit_types: Record<string, number>; clusters?: number;
};
type Trade = {
  id?: string; strategy: string; mode: string; slug: string; coin: string; window: string; side: string; at_s: number; closed_s: number | null;
  seconds_left: number | null; price: number; qty: number; fee: number; slippage: number; pnl: number | null; held_pnl: number | null;
  exit_type: string | null; exit_price: number | null; trigger: string | number | null; floor: string | number | null; phase?: string | null;
};
type Graded = { n: number; graded?: number; won: number; win_rate: number | null; win_ci: [number, number] | null; ev_contract: number | null; reasons?: Record<string, number> };
type BRow = { mode: string; window: string; coin: string; n: number; pnl: number; win_rate: number; win_ci: [number, number]; ev: number };
type PaperResp = {
  label: string; source: string; live_exits_enabled: boolean; combined: H; strategies: Record<string, H>; equity: Pt[]; breakdown: BRow[];
  trades: Trade[]; open: { positions: { strategy: string; slug: string; side: string; held: string; qty: string; avg: string; trigger: string; floor: string; phase: string; resting_sell: string | null; opened_ms: number }[]; armed: { strategy: string; slug: string; side: string; phase: string; armed_price: string; since_ms: number }[] };
  triggers: { blocked: Graded; armed_unfilled: Graded }; settings: { version: number; config_hash: string }; range: [string | null, string | null];
  latest_backtest: { id: number; finished_at: string | null; label: string } | null;
};
type Side = { headline_basis: string; headline: H; by_fee: { market: H; t095: H }; blocked?: Graded; armed_unfilled?: Graded };
type BtResult = {
  label: string; config_hash: string; range: [string, string]; data_source: string; markets: Record<string, number>; split: Record<string, any>;
  fee_note: string; not_simulated: string[]; elapsed_s: number; latency_ms: number;
  combined: { in_sample: Side; holdout: Side }; strategies: Record<string, { in_sample: Side; holdout: Side; all: Side }>;
  equity_holdout: Pt[]; breakdown_holdout: BRow[]; trades_holdout: Trade[];
  crackerbot_same_markets?: { note: string; markets?: number; strategies?: Record<string, { name: string; n: number; win_rate: number | null; win_ci: [number, number] | null; pnl: number; ev: number | null; ev_ci: [number, number] | null; fees: number }> };
};
type Job = { id: number; kind: string; label: string; status: string; created_at: string; finished_at: string | null; error: string; days: number | null };

const NAMES: Record<string, string> = { squawk_cross: "SquawkBot · threshold", squawk_dip: "SquawkBot · dip" };
const EXIT_LABEL: Record<string, string> = {
  RESOLVED_WIN: "held, won", RESOLVED_LOSS: "held, lost", STOP_FILLED: "stop sold", STOP_FLOOR_FILLED: "stop sold at the floor",
  STOP_FLOOR_UNFILLED: "stop unfilled, rode", TAKE_PROFIT: "take profit", RESOLVED: "resolved",
};
const ORDER = ["squawk_cross", "squawk_dip"];
/** Strategies in a fixed order (stored JSON may come back with its keys re-ordered). */
const ordered = <T,>(o: Record<string, T>): [string, T][] => ORDER.filter((k) => k in o).map((k) => [k, o[k]]);
const c100 = (x: number | null | undefined) => (x == null ? "—" : `${(x * 100).toFixed(1)}¢`);
const signedC = (x: number | null | undefined) => (x == null ? "—" : `${x >= 0 ? "+" : "−"}${Math.abs(x * 100).toFixed(2)}¢`);
const ciUsd = (c: [number | null, number | null] | null | undefined) => (c && c[0] != null && c[1] != null ? `${usd(c[0])} to ${usd(c[1])}` : "—");
const ciC = (c: [number | null, number | null] | null | undefined) => (c && c[0] != null && c[1] != null ? `${signedC(c[0])} to ${signedC(c[1])}` : "—");

/** Rule 8: the headline P&L with its sample, intervals, costs and what it is (source, slice). */
export function PnlCard({ title, label, slice, h, foot }: { title: string; label: string; slice?: string; h: H; foot?: ReactNode }) {
  return (
    <Card title={<span className="flex flex-wrap items-center gap-2">{title}
      <span className={clsx("rounded px-1.5 py-0.5 text-[10px] font-bold uppercase", label === "LIVE" ? "bg-down/20 text-down" : label === "BACKTEST" ? "bg-panel2 text-fg" : "bg-info/15 text-info")}>{label}</span>
      {slice && <span className="rounded bg-panel2 px-1.5 py-0.5 text-[10px] uppercase text-muted">{slice}</span>}</span>}>
      {h.n === 0 ? <Empty>No closed trades in this view yet.</Empty> : (
        <>
          <div className="grid grid-cols-2 gap-2 md:grid-cols-4" data-testid="pnl-card">
            <Stat label="Net P&L (after fees + slippage)" value={usd(h.net_pnl)} tone={h.net_pnl >= 0 ? "up" : "down"} sub={`n = ${h.n} trades`} />
            <Stat label="Win rate" value={pct(h.win_rate)} sub={`95% CI ${ci(h.win_ci)} · break-even ${pct(h.break_even)} at ${c100(h.avg_price)}`}
              tone={h.win_rate != null && h.break_even != null ? (h.win_rate >= h.break_even ? "up" : "down") : undefined} />
            <Stat label="EV per trade" value={usd(h.ev_trade)} sub={`95% CI ${ciUsd(h.ev_trade_ci)} (clustered by hour${h.clusters ? `, ${h.clusters} hours` : ""})`} />
            <Stat label="EV per $1 contract" value={signedC(h.ev_contract)} sub={`95% CI ${ciC(h.ev_contract_ci)}`} />
          </div>
          <div className="num mt-2 grid grid-cols-2 gap-x-4 gap-y-0.5 text-xs sm:grid-cols-4">
            <span className="text-muted">Fees <span className="text-fg">{usd(h.fees)}</span></span>
            <span className="text-muted">Slippage <span className="text-fg">{usd(h.slippage)}</span></span>
            <span className="text-muted">Max drawdown <span className="text-fg">{usd(h.max_drawdown)}</span></span>
            <span className="text-muted">Profit factor <span className="text-fg">{h.profit_factor == null ? "—" : h.profit_factor.toFixed(2)}</span></span>
            <span className="col-span-2 text-muted">Stops <span className="text-fg">{h.stops.n}</span> · net vs holding <span className={h.stops.net_vs_hold >= 0 ? "text-up" : "text-down"}>{usd(h.stops.net_vs_hold)}</span> (saved {usd(h.stops.saved)} on losers, cost {usd(h.stops.cost)} on winners)</span>
            <span className="col-span-2 text-muted">Exits: {Object.entries(h.exit_types).map(([k, v]) => `${EXIT_LABEL[k] ?? k} ${v}`).join(" · ")}</span>
          </div>
          {h.n < 100 && <p className="mt-2 text-xs text-warn">Only {h.n} trades: the intervals are wide — treat this as noise until n is in the hundreds.</p>}
        </>
      )}
      {foot && <div className="mt-2 text-[11px] text-muted">{foot}</div>}
    </Card>
  );
}

function BreakdownTable({ rows }: { rows: BRow[] }) {
  if (!rows.length) return <Empty>No trades.</Empty>;
  return (
    <div className="overflow-x-auto"><table className="rt w-full min-w-[520px]">
      <thead><tr>{["Mode", "Window", "Coin", "n", "Win rate (95% CI)", "EV/trade", "P&L"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
      <tbody>{rows.map((r) => (
        <tr key={`${r.mode}${r.window}${r.coin}`} className="border-t border-line">
          <td className="td text-xs">{r.mode}</td><td className="td text-xs">{r.window}</td><td className="td text-xs">{r.coin.toUpperCase()}</td>
          <td className="td num">{r.n}</td><td className="td num text-xs">{pct(r.win_rate)} <span className="text-muted">({ci(r.win_ci)})</span></td>
          <td className="td num">{usd(r.ev)}</td><td className={clsx("td num", r.pnl >= 0 ? "text-up" : "text-down")}>{usd(r.pnl)}</td>
        </tr>
      ))}</tbody>
    </table></div>
  );
}

type Series = { book: [number, number | null, number | null][] };

/** The side's buy and sell price through the window, with the entry, stop trigger and floor drawn on it. */
function TradeChart({ t }: { t: Trade }) {
  const s = useApi<Series>(`/api/markets/${encodeURIComponent(t.slug)}/series`, [t.slug]);
  if (s.error) return <ErrorBox error={s.error} />;
  if (!s.data) return <Spinner />;
  const up = t.side === "UP";
  const buy: Pt[] = [], sell: Pt[] = [];
  for (const [ms, bid, ask] of s.data.book) {
    const b = up ? ask : bid == null ? null : 1 - bid;
    const sl = up ? bid : ask == null ? null : 1 - ask;
    if (b != null) buy.push([ms, b * 100]);
    if (sl != null) sell.push([ms, sl * 100]);
  }
  const refs = [{ price: t.price * 100, label: "entry", color: color.info() }];
  if (t.trigger != null) refs.push({ price: Number(t.trigger) * 100, label: "stop below", color: color.warn() });
  if (t.floor != null) refs.push({ price: Number(t.floor) * 100, label: "floor", color: color.down() });
  const marks = [{ t: t.at_s * 1000, text: "in", color: color.info(), shape: "arrowUp" as const, position: "belowBar" as const }];
  if (t.closed_s && t.exit_price != null) marks.push({ t: t.closed_s * 1000, text: "out", color: color.warn(), shape: "arrowUp" as const, position: "belowBar" as const });
  return buy.length < 2 ? <Empty>No recorded book for this market.</Empty> : (
    <LineChart label={`${t.side} price path`} height={200} fixed={[0, 100]} unit="¢" refs={refs} marks={marks}
      lines={[{ id: "buy", label: `${t.side} buy`, color: color.fg(), data: buy }, { id: "sell", label: `${t.side} sell`, color: color.muted(), data: sell, dashed: true }]} />
  );
}

function TradeList({ trades }: { trades: Trade[] }) {
  const [open, setOpen] = useState<string | null>(null);
  if (!trades.length) return <Empty>No closed trades yet.</Empty>;
  return (
    <div className="overflow-x-auto"><table className="rt w-full min-w-[760px]">
      <thead><tr>{["Market", "Mode", "Side", "Left at entry", "Entry", "Qty", "Exit", "Exit price", "Net P&L", "If held", ""].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
      <tbody>{trades.map((t, i) => {
        const key = `${t.slug}-${t.strategy}-${i}`;
        return (
          <Fragment key={key}>
            <tr className="border-t border-line">
              <td className="td text-xs"><Link className="text-info" to={`/market/${t.slug}`}>{t.slug}</Link><span className="block text-muted">{clock(t.at_s * 1000, false)}</span></td>
              <td className="td text-xs">{t.mode}</td><td className={clsx("td", t.side === "UP" ? "text-up" : "text-down")}>{t.side}</td>
              <td className="td num text-xs">{t.seconds_left == null ? "—" : `${Math.floor(t.seconds_left / 60)}:${String(Math.round(t.seconds_left % 60)).padStart(2, "0")}`}</td>
              <td className="td num">{c100(t.price)}</td><td className="td num">{t.qty.toFixed(2)}</td>
              <td className="td text-xs">{t.exit_type ? EXIT_LABEL[t.exit_type] ?? t.exit_type : "open"}</td><td className="td num">{c100(t.exit_price)}</td>
              <td className={clsx("td num", (t.pnl ?? 0) >= 0 ? "text-up" : "text-down")}>{usd(t.pnl)}</td>
              <td className="td num text-muted">{usd(t.held_pnl)}</td>
              <td className="td"><button className="btn-ghost px-2 py-0.5 text-xs" onClick={() => setOpen(open === key ? null : key)}>{open === key ? "Hide" : "Chart"}</button></td>
            </tr>
            {open === key && <tr><td colSpan={11} className="td"><TradeChart t={t} /></td></tr>}
          </Fragment>
        );
      })}</tbody>
    </table></div>
  );
}

function GradedLine({ title, g, what }: { title: string; g?: Graded; what: string }) {
  if (!g || !g.n) return <p className="text-xs text-muted">{title}: none.</p>;
  return (
    <p className="num text-xs"><span className="font-semibold">{title}</span>: n = {g.n}{g.graded != null && g.graded !== g.n ? ` (${g.graded} graded)` : ""} · {what} {pct(g.win_rate)} (95% CI {ci(g.win_ci)}) · EV per contract at the trigger {signedC(g.ev_contract)}
      {g.reasons && Object.keys(g.reasons).length > 0 && <span className="text-muted"> · {Object.entries(g.reasons).map(([k, v]) => `${k} ${v}`).join(", ")}</span>}</p>
  );
}

function PaperView({ mode, strategy, days }: { mode: "paper" | "live"; strategy: string; days: string }) {
  const q = new URLSearchParams({ mode, days, ...(strategy ? { strategy } : {}) }).toString();
  const r = useApi<PaperResp>(`/api/squawk?${q}`, [q]);
  if (r.error) return <ErrorBox error={r.error} />;
  if (!r.data) return <div className="flex justify-center p-10"><Spinner /></div>;
  const d = r.data;
  const foot = <>settings v{d.settings.version} · {d.settings.config_hash} · {d.range[0] ? `${clock(d.range[0], false)} → ${clock(d.range[1] ?? d.range[0], false)}` : "no trades yet"} · {d.source}</>;
  return (
    <div className="space-y-4">
      <PnlCard title="SquawkBot total" label={d.label} h={d.combined} foot={foot} />
      <div className="grid gap-4 lg:grid-cols-2">
        {ordered(d.strategies).map(([sid, h]) => <PnlCard key={sid} title={NAMES[sid] ?? sid} label={d.label} h={h} foot={foot} />)}
      </div>
      <Card title="Equity curve (cumulative net P&L)">
        {d.equity.length < 2 ? <Empty>Not enough trades to draw a curve.</Empty> : <LineChart label="SquawkBot equity" height={220} lines={[{ id: "eq", label: "P&L", color: color.info(), data: d.equity }]} />}
      </Card>
      <Card title="By mode × window × coin"><BreakdownTable rows={d.breakdown} /></Card>
      <Card title="Open positions and resting floor sells">
        {d.open.positions.length === 0 ? <Empty>No open SquawkBot positions.</Empty> : (
          <div className="overflow-x-auto"><table className="rt w-full min-w-[620px]">
            <thead><tr>{["Market", "Strategy", "Side", "Held / bought", "Avg", "Stop below", "Floor", "State"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
            <tbody>{d.open.positions.map((p) => (
              <tr key={`${p.strategy}${p.slug}`} className="border-t border-line">
                <td className="td text-xs"><Link className="text-info" to={`/market/${p.slug}`}>{p.slug}</Link></td><td className="td text-xs">{NAMES[p.strategy] ?? p.strategy}</td>
                <td className={clsx("td", p.side === "UP" ? "text-up" : "text-down")}>{p.side}</td><td className="td num">{p.held} / {p.qty}</td>
                <td className="td num">{c100(Number(p.avg))}</td><td className="td num">{c100(Number(p.trigger))}</td><td className="td num">{c100(Number(p.floor))}</td>
                <td className="td text-xs">{p.phase === "RESTING_FLOOR" ? `floor sell resting (${p.resting_sell})` : p.phase.toLowerCase().replace("_", " ")}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
        {d.open.armed.length > 0 && <p className="mt-2 text-xs text-muted">Dip mode armed on: {d.open.armed.map((a) => `${a.slug} ${a.side} (touched ${c100(Number(a.armed_price))}, ${ago(a.since_ms)})`).join(" · ")}</p>}
      </Card>
      <Card title="Triggers that didn't trade (graded at settlement)">
        <GradedLine title="Blocked by a risk filter or halt" g={d.triggers.blocked} what="side won" />
        <GradedLine title="Dip armed, never filled" g={d.triggers.armed_unfilled} what="side won" />
        <p className="mt-1 text-[11px] text-muted">A risk filter blocks the entry but never the record (D29). Dip buys fill more often on calls going wrong, so the unfilled armings are shown beside the fills (D39/D46).</p>
      </Card>
      <Card title="Trades (newest first)"><TradeList trades={d.trades} /></Card>
    </div>
  );
}

function BacktestView() {
  const { can } = useAuth();
  const admin = can("admin");
  const jobs = useApi<{ jobs: Job[] }>(admin ? "/api/backtests" : null);
  const sq = (jobs.data?.jobs ?? []).filter((j) => j.kind === "squawk");
  const [sel, setSel] = useState<number | null>(null);
  const pick = sel ?? sq.find((j) => j.status === "done")?.id ?? null;
  const job = useApi<{ status: string; error: string; result: BtResult }>(pick != null ? `/api/backtests/${pick}` : null, [pick]);
  const [days, setDays] = useState(14);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [cons, setCons] = useState(true);
  const [useDraft, setUseDraft] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const draft = useMemo(() => { try { return JSON.parse(sessionStorage.getItem(BACKTEST_DRAFT_KEY) ?? "null"); } catch { return null; } }, []);
  if (!admin) return <Empty>Backtests are run by admins; the latest results appear on the Strategies page (BACKTEST holdout).</Empty>;
  const res = job.data?.status === "done" ? job.data.result : null;
  return (
    <div className="space-y-4">
      <Card title="Run a SquawkBot backtest">
        <div className="flex flex-wrap items-end gap-3 text-sm">
          <label className="flex flex-col text-xs">Days back<input type="number" min={1} max={30} className="input num w-20" value={days} onChange={(e) => setDays(Number(e.target.value))} /></label>
          <label className="flex flex-col text-xs">From (optional)<input type="date" className="input" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
          <label className="flex flex-col text-xs">To (optional)<input type="date" className="input" value={to} onChange={(e) => setTo(e.target.value)} /></label>
          <Toggle checked={cons} onChange={setCons} label="Conservative fees (higher of the market's Θ and 0.095)" />
          <Toggle checked={useDraft} onChange={setUseDraft} disabled={!draft} label={draft ? "Use the candidate from Settings" : "Live settings (no candidate drafted)"} />
          <button className="btn-primary" onClick={async () => {
            try {
              const r = await post<{ id: number }>("/api/backtests", { kind: "squawk", days, date_from: from || null, date_to: to || null, conservative: cons,
                settings: useDraft ? draft : null, label: useDraft ? "SquawkBot candidate" : "SquawkBot live settings" });
              setMsg(`Queued #${r.id}. The research container runs it (minutes for a few days of markets).`); setSel(r.id); jobs.reload();
            } catch (e) { setMsg((e as Error).message); }
          }}>Run backtest</button>
        </div>
        {msg && <p className="mt-2 text-xs text-info">{msg}</p>}
        <p className="mt-2 text-[11px] text-muted">Replays recorded books of trusted settled markets (from 2026-11-09) through the same rules the Engine runs. Headline = newest 30% (holdout). The full sweep runs from the server button (Edge research → squawk).</p>
      </Card>
      {sq.length > 0 && (
        <div className="flex flex-wrap gap-1 text-xs">{sq.map((j) => (
          <button key={j.id} className={clsx("rounded-full border px-2 py-0.5", j.id === pick ? "border-fg" : "border-line text-muted")} onClick={() => setSel(j.id)}>#{j.id} {j.status} · {j.label || "SquawkBot"} · {ago(j.created_at)}</button>
        ))}</div>
      )}
      {job.data && job.data.status !== "done" && <p className="text-xs text-muted">#{pick}: {job.data.status}{job.data.error ? ` — ${job.data.error}` : ""}</p>}
      {res && <BacktestResult r={res} />}
    </div>
  );
}

function BacktestResult({ r }: { r: BtResult }) {
  const foot = <>settings {r.config_hash} · {r.range[0].slice(0, 16)} → {r.range[1].slice(0, 16)} UTC · {r.data_source} · {r.fee_note} · latency {r.latency_ms} ms · markets {r.markets.listed} listed, {r.markets.trusted} trusted, {r.markets.excluded_degraded} excluded (degraded recording) · split {r.split.in_sample} in-sample / {r.split.holdout} holdout</>;
  const cb = r.crackerbot_same_markets;
  return (
    <div className="space-y-4">
      <PnlCard title="SquawkBot total" label="BACKTEST" slice="holdout" h={r.combined.holdout.headline} foot={foot} />
      {ordered(r.strategies).map(([sid, st]) => (
        <div key={sid} className="space-y-2">
          <PnlCard title={NAMES[sid] ?? sid} label="BACKTEST" slice="holdout" h={st.holdout.headline} foot={<>
            fees at each market's Θ: net {usd(st.holdout.by_fee.market.net_pnl)} · at Θ 0.095: net {usd(st.holdout.by_fee.t095.net_pnl)} · headline basis {st.holdout.headline_basis}
          </>} />
          <div className="card space-y-1">
            <GradedLine title="Blocked triggers (holdout)" g={st.holdout.blocked} what="side won" />
            {sid === "squawk_dip" && <GradedLine title="Armed, never filled (holdout)" g={st.holdout.armed_unfilled} what="side won" />}
            <details><summary className="cursor-pointer text-xs text-muted">In-sample (older 70%) — for reference, not a result</summary>
              <PnlCard title={NAMES[sid] ?? sid} label="BACKTEST" slice="in-sample" h={st.in_sample.headline} />
            </details>
          </div>
        </div>
      ))}
      <Card title="Equity curve (holdout)">{r.equity_holdout.length < 2 ? <Empty>Not enough trades.</Empty> : <LineChart label="Holdout equity" height={220} lines={[{ id: "eq", label: "P&L", color: color.info(), data: r.equity_holdout }]} />}</Card>
      <Card title="By mode × window × coin (holdout)"><BreakdownTable rows={r.breakdown_holdout} /></Card>
      {cb?.strategies && (
        <Card title="Side by side: CrackerBot on the same markets">
          <p className="mb-2 text-xs text-muted">{cb.note} ({cb.markets} markets). SquawkBot over all of them: {ordered(r.strategies).map(([sid, st]) => `${NAMES[sid]} n = ${st.all.headline.n}, net ${usd(st.all.headline.net_pnl)}, EV/trade ${usd(st.all.headline.ev_trade)}`).join(" · ")}</p>
          <div className="overflow-x-auto"><table className="rt w-full min-w-[520px]">
            <thead><tr>{["CrackerBot strategy", "n", "Win rate (95% CI)", "EV/trade (95% CI)", "Net P&L", "Fees"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
            <tbody>{Object.entries(cb.strategies).map(([sid, s]) => (
              <tr key={sid} className="border-t border-line"><td className="td text-xs">{s.name}</td><td className="td num">{s.n}</td>
                <td className="td num text-xs">{pct(s.win_rate)} <span className="text-muted">({ci(s.win_ci)})</span></td>
                <td className="td num text-xs">{usd(s.ev)} <span className="text-muted">({s.ev_ci ? `${usd(s.ev_ci[0])} to ${usd(s.ev_ci[1])}` : "—"})</span></td>
                <td className={clsx("td num", s.pnl >= 0 ? "text-up" : "text-down")}>{usd(s.pnl)}</td><td className="td num">{usd(s.fees)}</td></tr>
            ))}</tbody>
          </table></div>
        </Card>
      )}
      <Card title="Trades (holdout, newest)"><TradeList trades={[...r.trades_holdout].reverse().slice(0, 150)} /></Card>
      <p className="text-[11px] text-muted">Not simulated: {r.not_simulated.join("; ")}. Elapsed {r.elapsed_s} s.</p>
    </div>
  );
}

export default function SquawkPage() {
  const [params, setParams] = useSearchParams();
  const view = (params.get("view") ?? "paper") as "paper" | "live" | "backtest";
  const strategy = params.get("strategy") ?? "";
  const days = params.get("days") ?? "30";
  const setP = (k: string, v: string) => { const p = new URLSearchParams(params); if (v) p.set(k, v); else p.delete(k); setParams(p, { replace: true }); };
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-2">
        <TitleBlock index="07" label="SquawkBot" title="SquawkBot" sub="Buys a side once it is expensive late in the window, exits with a stop-loss." />
        <Tabs value={view} onChange={(v) => setP("view", v)} options={[{ value: "paper", label: "Paper" }, { value: "live", label: "Live" }, { value: "backtest", label: "Backtest" }]} />
        {view !== "backtest" && <>
          <select aria-label="Strategy" className="input select-pill" value={strategy} onChange={(e) => setP("strategy", e.target.value)}>
            <option value="">Both modes</option><option value="squawk_cross">Threshold</option><option value="squawk_dip">Dip</option>
          </select>
          <select aria-label="Period" className="input select-pill" value={days} onChange={(e) => setP("days", e.target.value)}>
            {["7", "30", "90", "365"].map((d) => <option key={d} value={d}>Last {d} days</option>)}
          </select>
        </>}
      </div>
      <Honest>
        Paper, live and backtest are never mixed; every rate carries its sample and a 95% interval; P&amp;L is after fees and slippage. Live SquawkBot trading is blocked by a hard rule until selling before resolution is verified on the venue.
        Prior evidence (D33): paper buys at 65–85¢ held to settlement won 219 of 298 at −2.4¢ per contract; at 80¢ break-even is ≈ 81–82% after the fee.
      </Honest>
      {view === "backtest" ? <BacktestView /> : <PaperView mode={view} strategy={strategy} days={days} />}
    </div>
  );
}
