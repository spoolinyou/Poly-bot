import clsx from "clsx";
import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { color, LineChart, type Pt } from "../components/Chart";
import { Card, Empty, ErrorBox, Honest, Spinner, Stat, Tabs, TitleBlock } from "../components/ui";
import { ci, num, pct, usd } from "../lib/format";
import { useApi } from "../lib/hooks";
import { STATE_STYLE } from "../lib/states";
import { HORIZON_LABEL } from "../lib/types";

type Row = { key: string; n: number; wins: number; win_rate: number | null; win_ci: [number, number] | null; pnl: number; ev: number | null };
type Perf = {
  mode: string; source: string;
  stats: { n: number; wins: number; win_rate: number | null; win_ci: [number, number] | null; pnl: number; fees: number; slippage: number; expectancy: number | null; ev_ci: [number, number] | null; max_drawdown: number; profit_factor: number | null };
  equity: Pt[];
  breakdowns: Record<string, Row[]>;
  strategies: string[];
  note?: string;
};
type Bin = { lo: number; hi: number; predicted: number | null; observed: number | null; n: number };
type Sig = { states: { state: string; n: number; correct: number; rate: number | null; ci: [number, number] | null }[]; calibration: { bins: Bin[]; brier: number | null; n: number }; days: number };

function Reliability({ bins }: { bins: Bin[] }) {
  const W = 260, P = 28;
  const sx = (x: number) => P + x * (W - 2 * P);
  const sy = (y: number) => W - P - y * (W - 2 * P);
  const maxN = Math.max(1, ...bins.map((b) => b.n));
  const pts = bins.filter((b) => b.n > 0 && b.predicted != null && b.observed != null);
  return (
    <svg viewBox={`0 0 ${W} ${W}`} className="w-full max-w-xs" role="img" aria-label="Reliability chart: predicted probability against observed frequency">
      <rect x={P} y={P} width={W - 2 * P} height={W - 2 * P} fill="none" stroke="var(--color-line)" />
      <line x1={sx(0)} y1={sy(0)} x2={sx(1)} y2={sy(1)} stroke="var(--color-muted)" strokeDasharray="4 4" />
      {[0, 0.25, 0.5, 0.75, 1].map((t) => (
        <g key={t} fontSize="9" fill="var(--color-muted)">
          <text x={sx(t)} y={W - 10} textAnchor="middle">{Math.round(t * 100)}%</text>
          <text x={8} y={sy(t) + 3}>{Math.round(t * 100)}%</text>
        </g>
      ))}
      <polyline fill="none" stroke="var(--color-lock)" strokeWidth="1.5" points={pts.map((b) => `${sx(b.predicted!)},${sy(b.observed!)}`).join(" ")} />
      {pts.map((b, i) => <circle key={i} cx={sx(b.predicted!)} cy={sy(b.observed!)} r={2.5 + 5 * Math.sqrt(b.n / maxN)} fill="var(--color-lock)" fillOpacity="0.6"><title>{`predicted ${pct(b.predicted)} · observed ${pct(b.observed)} · n = ${b.n}`}</title></circle>)}
      <text x={W / 2} y={14} textAnchor="middle" fontSize="10" fill="var(--color-muted)">observed vs predicted</text>
    </svg>
  );
}

function Breakdown({ rows, label, fmt }: { rows: Row[]; label: string; fmt?: (k: string) => string }) {
  if (!rows?.length) return <p className="text-xs text-muted">No trades.</p>;
  return (
    <div className="overflow-x-auto"><table className="rt w-full min-w-[420px]">
      <thead><tr><th className="th">{label}</th><th className="th text-right">n</th><th className="th text-right">Win rate (95% CI)</th><th className="th text-right">EV/trade</th><th className="th text-right">P&amp;L</th></tr></thead>
      <tbody>{rows.map((r) => (
        <tr key={r.key} className="border-t border-line">
          <td className="td text-xs">{fmt ? fmt(r.key) : r.key}</td><td className="td num text-right">{r.n}</td>
          <td className="td num text-right text-xs">{pct(r.win_rate)} <span className="text-muted">({ci(r.win_ci)})</span></td>
          <td className="td num text-right">{usd(r.ev)}</td><td className={clsx("td num text-right", r.pnl >= 0 ? "text-up" : "text-down")}>{usd(r.pnl)}</td>
        </tr>
      ))}</tbody>
    </table></div>
  );
}

export default function PerformancePage() {
  const [params, setParams] = useSearchParams();
  const mode = (params.get("mode") ?? "paper") as "paper" | "live" | "backtest";
  const strategy = params.get("strategy") ?? "";
  const days = params.get("days") ?? "30";
  const bot = params.get("bot") ?? "";
  const [bd, setBd] = useState<"state" | "asset" | "horizon" | "strategy" | "hour">("state");
  const q = useMemo(() => new URLSearchParams({ mode, days, ...(strategy ? { strategy } : {}), ...(bot ? { bot } : {}) }).toString(), [mode, days, strategy, bot]);
  const perf = useApi<Perf>(`/api/performance?${q}`, [q]);
  const sig = useApi<Sig>(`/api/performance/signals?days=${days}`, [days]);
  const setP = (k: string, v: string) => { const p = new URLSearchParams(params); if (v) p.set(k, v); else p.delete(k); setParams(p, { replace: true }); };
  const st = perf.data?.stats;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-2">
        <TitleBlock index="05" label="Performance" title="Performance" sub="Paper and live never mixed · every rate with its sample and 95% CI." />
        <Tabs value={mode} onChange={(v) => setP("mode", v)} options={[{ value: "paper", label: "Paper" }, { value: "live", label: "Live" }, { value: "backtest", label: "Backtest" }]} />
        <select aria-label="Bot" className="input select-pill" value={bot} onChange={(e) => { const p = new URLSearchParams(params); if (e.target.value) p.set("bot", e.target.value); else p.delete("bot"); p.delete("strategy"); setParams(p, { replace: true }); }}>
          <option value="">All bots</option><option value="crackerbot">CrackerBot</option><option value="squawk">SquawkBot</option>
        </select>
        <select aria-label="Strategy" className="input select-pill" value={strategy} onChange={(e) => setP("strategy", e.target.value)}>
          <option value="">All strategies</option>
          {(perf.data?.strategies ?? []).map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <select aria-label="Period" className="input select-pill" value={days} onChange={(e) => setP("days", e.target.value)}>
          {["7", "30", "90", "365"].map((d) => <option key={d} value={d}>Last {d} days</option>)}
        </select>
      </div>
      <Honest>
        Showing <strong>{mode}</strong> results only — paper, live and backtest are never mixed. Win rates show their sample size and a 95% Wilson interval; P&amp;L and EV include fees and estimated slippage. {mode === "backtest" && "Backtest numbers come from the untouched 20% holdout of the latest research run."}
      </Honest>
      {perf.error && <ErrorBox error={perf.error} />}
      {!perf.data ? <div className="flex justify-center p-10"><Spinner /></div> : (
        <>
          {perf.data.note && <p className="text-xs text-warn">{perf.data.note}</p>}
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="Trades (n)" value={st!.n} sub={`${st!.wins} wins`} />
            <Stat label="Win rate" value={pct(st!.win_rate)} sub={st!.win_ci ? `95% CI ${ci(st!.win_ci)}` : "needs trades"} />
            <Stat label="EV per trade" value={usd(st!.expectancy)} sub={st!.ev_ci ? `95% CI ${usd(st!.ev_ci[0])} to ${usd(st!.ev_ci[1])}` : "after fees and slippage"} tone={st!.expectancy != null ? (st!.expectancy > 0 ? "up" : "down") : undefined} />
            <Stat label="Net P&L" value={usd(st!.pnl)} sub={`fees ${usd(st!.fees)} · slippage ${usd(st!.slippage)} · max DD ${usd(st!.max_drawdown)}`} tone={st!.pnl >= 0 ? "up" : "down"} />
          </div>
          {st!.n > 0 && st!.n < 100 && <p className="text-xs text-warn">Only {st!.n} trades: the interval is wide, so treat these numbers as noise until n reaches a few hundred.</p>}
          <Card title="Equity curve (cumulative P&L)">
            {perf.data.equity.length < 2 ? <Empty>Not enough trades to draw a curve.</Empty> : <LineChart label="Equity curve" height={220} lines={[{ id: "eq", label: "P&L", color: color.info(), data: perf.data.equity }]} />}
          </Card>
          <Card title="Breakdown" actions={<Tabs value={bd} onChange={setBd} options={[{ value: "state", label: "Entry state" }, { value: "asset", label: "Coin" }, { value: "horizon", label: "Window" }, { value: "strategy", label: "Strategy" }, { value: "hour", label: "Hour (UTC)" }]} />}>
            <Breakdown rows={perf.data.breakdowns[bd] ?? []} label={bd === "hour" ? "Hour (UTC)" : bd}
              fmt={bd === "state" ? (k) => STATE_STYLE[k]?.label ?? k : bd === "horizon" ? (k) => HORIZON_LABEL[k] ?? k : bd === "asset" ? (k) => k.toUpperCase() : undefined} />
          </Card>
        </>
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="How often each call was right (all markets, traded or not)">
          {!sig.data ? <Spinner /> : sig.data.states.length === 0 ? <Empty>No settled calls yet.</Empty> : (
            <table className="w-full">
              <thead><tr><th className="th">Call (last state before close)</th><th className="th text-right">n</th><th className="th text-right">Right</th><th className="th text-right">95% CI</th></tr></thead>
              <tbody>{sig.data.states.map((s) => (
                <tr key={s.state} className="border-t border-line"><td className="td text-xs">{STATE_STYLE[s.state]?.label ?? s.state}</td><td className="td num text-right">{s.n}</td><td className="td num text-right">{pct(s.rate)}</td><td className="td num text-right text-xs text-muted">{ci(s.ci)}</td></tr>
              ))}</tbody>
            </table>
          )}
          <p className="mt-2 text-[11px] text-muted">Graded against the official settlement. A call is "right" when its side matched the result. This is signal accuracy, not trading profit — prices already reflect much of what the model knows.</p>
        </Card>
        <Card title="Calibration (reliability)">
          {!sig.data ? <Spinner /> : sig.data.calibration.n === 0 ? <Empty>No graded predictions yet.</Empty> : (
            <div className="flex flex-wrap items-center gap-4">
              <Reliability bins={sig.data.calibration.bins} />
              <div className="text-xs text-muted">
                <p>Brier score <span className="num text-fg">{num(sig.data.calibration.brier, 3)}</span> (n = {sig.data.calibration.n}; lower is better, 0.25 = coin flip).</p>
                <p className="mt-1">Points on the dashed line mean "70% calls win 70% of the time". Dot size shows how many predictions fall in each bin.</p>
              </div>
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
