import clsx from "clsx";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Card, Confirm, Empty, ErrorBox, Honest, ModeTag, Spinner, TitleBlock } from "../components/ui";
import { post } from "../lib/api";
import { useAuth } from "../lib/auth";
import { ago, ci, num, pct, usd } from "../lib/format";
import { useApi } from "../lib/hooks";

type TS = { n: number; wins: number; win_rate: number | null; win_ci: [number, number]; pnl: number; expectancy: number | null; profit_factor: number | null; max_drawdown: number; sharpe: number | null; fees: number; slippage: number; p_value: number };
type Strat = {
  id: string; name: string; description: string; stage: string; status_reason: string; research_only: boolean;
  bot?: string; live_blocked?: string | null;
  stats: Partial<TS>; paper: TS | null; live: TS | null;
  gate_report: { gate_paper?: { checks: Record<string, boolean>; deflated_sharpe_prob: number; passed: boolean }; gate_live?: { checks: Record<string, boolean>; days: number } };
  paper_since: string | null; live_since: string | null; updated_at: string;
};
type Run = { id: number; started_at: string; finished_at: string | null; status: string; report: Record<string, any> };
type Resp = { strategies: Strat[]; last_run: Run | null; running: boolean };

export const BOT_LABEL: Record<string, string> = { crackerbot: "CrackerBot", squawk: "SquawkBot" };
const BOT_NOTE: Record<string, string> = {
  crackerbot: "Trades CrackerBot's calls (the model and its algos).",
  squawk: "Enters on price and time left, exits with a stop-loss. Paper only until selling early is verified on the venue.",
};

const CHECK_LABEL: Record<string, string> = {
  positive_ev_after_costs: "Holdout EV > 0 after fees and slippage",
  min_trades_300: "≥ 300 holdout trades",
  fdr_pass: "Survives false-discovery control (BH, q = 10%)",
  deflated_sharpe_95: "Deflated Sharpe ≥ 95%",
  calibration_chart: "Calibration chart available",
  passed_backtest_gate: "Passed the backtest gate (a manual paper trial alone never qualifies)",
  days_14: "≥ 2 weeks of paper trading",
  paper_trades_200: "≥ 200 paper trades",
  inside_backtest_ci: "Paper win rate inside the backtest 95% CI, EV > 0",
  no_hard_rule_breaches: "No hard-rule breaches",
};

function StatsLine({ label, s, mode }: { label: string; s: Partial<TS> | null; mode: string }) {
  if (!s || !s.n) return <div className="text-xs text-muted">{label}: no trades yet.</div>;
  return (
    <div className="num text-xs">
      <span className="mr-1"><ModeTag mode={mode} /></span>
      <span className="text-muted">{label}:</span> n = {s.n} · win {pct(s.win_rate)} (95% CI {ci(s.win_ci)}) · EV/trade {usd(s.expectancy ?? null)} · P&amp;L {usd(s.pnl ?? null)} · fees {usd(s.fees ?? null)} · max DD {usd(s.max_drawdown ?? null)}
    </div>
  );
}

function Checks({ checks }: { checks?: Record<string, boolean> }) {
  if (!checks) return null;
  return (
    <ul className="space-y-0.5 text-xs">
      {Object.entries(checks).map(([k, ok]) => <li key={k} className={ok ? "text-up" : "text-muted"}>{ok ? "✓" : "○"} {CHECK_LABEL[k] ?? k}</li>)}
    </ul>
  );
}

export default function StrategiesPage() {
  const { can } = useAuth();
  const admin = can("admin");
  const { data, error, reload } = useApi<Resp>("/api/strategies");
  const [pending, setPending] = useState<{ id: string; name: string; to: string } | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (error) return <ErrorBox error={error} />;
  if (!data) return <div className="flex justify-center p-10"><Spinner /></div>;
  const run = data.last_run;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-2">
        <TitleBlock index="06" label="Strategies" title="Strategies" sub="Backtest → paper → live, each step through its gates." />
        {admin && <button className="btn-ghost" disabled={busy || data.running} onClick={async () => {
          setBusy(true);
          try { await post("/api/research/run", {}); setMsg("Research run queued. It backfills settled markets, re-tests every strategy and updates the gates (a few minutes)."); reload(); }
          catch (e) { setMsg((e as Error).message); } finally { setBusy(false); }
        }}>{data.running ? "Research running…" : "Run research now"}</button>}
      </div>
      {msg && <div className="rounded-lg border border-info/40 bg-info/10 p-2 text-sm text-info">{msg}</div>}
      <p className="text-sm text-muted">Every strategy goes <strong>research → paper → eligible → live</strong>. Gates use an untouched 20% holdout of history, purged walk-forward tests and false-discovery control, so a lucky backtest can't reach real money.</p>
      <Honest />
      {run && (
        <Card title="Latest research run">
          <div className="text-xs text-muted">
            #{run.id} · {run.status} · started {ago(run.started_at)}
            {run.report?.markets != null && <> · {run.report.markets} settled windows ({run.report.fidelity?.recorded ?? 0} recorded at 1 s, {run.report.fidelity?.backfill ?? 0} backfilled at 1 min)</>}
            {run.report?.calibration?.brier != null && <> · holdout Brier {num(run.report.calibration.brier, 3)} (uncalibrated {num(run.report.calibration.brier_uncalibrated, 3)}, n = {run.report.calibration.n})</>}
          </div>
          {run.report?.result && <p className="mt-1 text-xs text-warn">{run.report.result}</p>}
          {run.report?.error && <p className="mt-1 text-xs text-down">{run.report.error}</p>}
        </Card>
      )}
      {data.strategies.length === 0 && <Empty>No strategies registered yet — the first research run creates them.</Empty>}
      {Object.entries(BOT_LABEL).map(([bot, botName]) => {
        const group = data.strategies.filter((s) => (s.bot ?? "crackerbot") === bot);
        if (!group.length) return null;
        return (
          <section key={bot} className="space-y-3" data-bot={bot}>
            <div className="flex flex-wrap items-baseline gap-2 pt-2">
              <h2 className="text-lg font-light">{botName}</h2>
              <span className="text-xs text-muted">{BOT_NOTE[bot]}</span>
              {bot === "squawk" && <Link className="text-xs underline" to="/squawk">SquawkBot page →</Link>}
            </div>
            {group.map((s) => {
        const gp = s.gate_report?.gate_paper;
        const gl = s.gate_report?.gate_live;
        return (
          <Card key={s.id} title={<span className="flex flex-wrap items-center gap-2">{s.name} <span className={clsx("rounded px-1.5 py-0.5 text-[10px] font-bold uppercase", s.stage === "live" ? "bg-down/20 text-down" : s.stage === "eligible" ? "bg-up/20 text-up" : s.stage === "paper" ? "bg-info/15 text-info" : "bg-panel2 text-muted")}>{s.stage}</span>{s.research_only && <span className="text-[10px] text-muted">research only — never trades</span>}</span>}
            actions={admin && !s.research_only ? (
              <div className="flex flex-wrap gap-1">
                {s.stage === "research" && <button className="btn-ghost px-2 py-1 text-xs" onClick={() => setPending({ id: s.id, name: s.name, to: "paper" })}>Paper-trade it</button>}
                {s.stage === "eligible" && !s.live_blocked && <button className="btn-danger px-2 py-1 text-xs" onClick={() => setPending({ id: s.id, name: s.name, to: "live" })}>Promote to live…</button>}
                {(s.stage === "live" || s.stage === "eligible") && <button className="btn-ghost px-2 py-1 text-xs" onClick={() => setPending({ id: s.id, name: s.name, to: "paper" })}>Back to paper</button>}
                {s.stage !== "retired" && s.stage !== "research" && <button className="btn-ghost px-2 py-1 text-xs" onClick={() => setPending({ id: s.id, name: s.name, to: "research" })}>Stop paper trading</button>}
              </div>
            ) : null}>
            <p className="mb-2 text-sm text-muted">{s.description}</p>
            {s.status_reason && <p className="mb-2 text-xs">{s.status_reason}</p>}
            {s.live_blocked && <p className="mb-2 text-xs text-warn">Live is blocked by a hard rule: {s.live_blocked}.</p>}
            <div className="space-y-1">
              <StatsLine label="Backtest holdout" s={s.stats} mode="backtest" />
              <StatsLine label="Paper" s={s.paper} mode="paper" />
              <StatsLine label="Live" s={s.live} mode="live" />
            </div>
            <div className="mt-3 grid gap-3 sm:grid-cols-2">
              <div><div className="mb-1 text-xs font-semibold">Gate to paper {gp?.passed ? "✓ passed" : ""}</div><Checks checks={gp?.checks} />{gp && <div className="num mt-1 text-[11px] text-muted">deflated-Sharpe probability {pct(gp.deflated_sharpe_prob)}</div>}</div>
              <div><div className="mb-1 text-xs font-semibold">Gate to live</div>{gl ? <><Checks checks={gl.checks} /><div className="mt-1 text-[11px] text-muted">{gl.days} days on paper</div></> : <p className="text-xs text-muted">Starts once the strategy is paper trading.</p>}</div>
            </div>
          </Card>
        );
            })}
          </section>
        );
      })}
      <Confirm open={!!pending} needCode danger={pending?.to === "live"}
        title={pending ? `${pending.name}: move to ${pending.to}?` : ""}
        body={pending?.to === "live" ? "Real money, at 25% size for the first 2 weeks. The Live switch on the Bot page must also be on. If live results drift outside the backtest's confidence interval it drops back to paper automatically."
          : pending?.to === "paper" ? "Paper trading uses no real money. Paper results count toward the live gate only after the strategy also passes its backtest gate."
          : "The strategy stops trading and goes back to research."}
        onCancel={() => setPending(null)}
        onConfirm={async (code, reason) => {
          if (!pending) return;
          await post(`/api/strategies/${pending.id}/stage`, { stage: pending.to, code, reason });
          setPending(null); setMsg(`${pending.name} moved to ${pending.to}.`); reload();
        }} />
    </div>
  );
}
