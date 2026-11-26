import clsx from "clsx";
import { useEffect, useMemo, useState } from "react";
import { Card, Empty, ErrorBox, Honest, Spinner } from "../components/ui";
import { post } from "../lib/api";
import { ago, pct, usd } from "../lib/format";
import { useApi } from "../lib/hooks";
import { changedPaths, fmtSetting, getPath, type S } from "../lib/settings";
import { TallyCells, TallyHead, type TypeRow } from "./Calls";
import { BACKTEST_DRAFT_KEY, Field, type Resp } from "./Settings";

type StratStats = { name: string; params: Record<string, unknown>; n: number; wins: number; win_rate: number | null;
  win_ci: [number, number] | null; pnl: number; fees: number; slippage: number; ev: number | null; ev_ci: [number, number] | null;
  max_drawdown: number; avg_price: number | null; avg_confidence: number | null; avg_entry_frac: number | null };
type Side = { strategies: Record<string, StratStats>; calls: { n_markets: number; types: TypeRow[] }; markets: number };
type SweepRow = { id: string; params: Record<string, number>; dev: StratStats; holdout: StratStats; p_value: number;
  fdr_pass: boolean; deflated_sharpe_prob: number; passes: boolean };
type Result = {
  kind?: string; n_markets?: number; fidelity?: { recorded: number; backfill: number }; span?: [number, number] | null;
  changed?: string[]; not_simulated?: string[]; elapsed_s?: number; label?: string; caveats?: string[];
  current?: Side; candidate?: Side;
  rows?: SweepRow[]; recommended?: SweepRow | null; picked_on_dev?: string | null; n_dev?: number; n_holdout?: number; verdict?: string;
};
type Job = { id: number; kind: string; label: string; status: string; created_at: string; finished_at: string | null;
  error: string; n_markets: number | null; elapsed_s: number | null; days: number | null; result?: Result; params?: S };

// The settings a backtest actually simulates (others are listed as "not simulated").
const SIMULATED_FIELDS = ["thresholds.called", "thresholds.called_exit", "thresholds.lean", "thresholds.locked_confidence",
  "thresholds.locked_sigma", "thresholds.min_edge", "thresholds.max_spread", "thresholds.called_size_fraction",
  "strategy_params.early_edge_max_frac_elapsed", "strategy_params.early_edge_min_confidence", "strategy_params.early_edge_min_edge",
  "strategy_params.late_window_max_frac_left", "strategy_params.cross_window_min_gap"];

const evText = (x: number | null | undefined) => (x == null ? "—" : `${x >= 0 ? "+" : "−"}$${Math.abs(x).toFixed(3)}`);

function StratTable({ cur, cand }: { cur: Side; cand: Side }) {
  const ids = Object.keys(cur.strategies);
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[860px] text-xs">
        <thead>
          <tr><th className="th">Strategy</th><th className="th" /><th className="th text-right">Trades</th><th className="th text-right">Win rate (95%)</th>
            <th className="th text-right">EV per $5 trade (95%)</th><th className="th text-right">Total P&L</th><th className="th text-right">Max drawdown</th>
            <th className="th text-right">Avg entry</th><th className="th text-right">Avg price</th></tr>
        </thead>
        <tbody>
          {ids.map((id) => [["Live settings", cur.strategies[id]], ["Candidate", cand.strategies[id]]].map(([lab, st], i) => {
            const s = st as StratStats;
            const evTone = s.ev_ci ? (s.ev_ci[0] > 0 ? "text-up" : s.ev_ci[1] < 0 ? "text-down" : "") : "";
            return (
              <tr key={`${id}-${i}`} className={clsx(i === 0 ? "border-t border-line" : "", i === 1 && "bg-panel2/60")}>
                <td className="td font-medium">{i === 0 ? s.name : ""}</td>
                <td className="td text-muted">{lab as string}</td>
                <td className="td num text-right">{s.n}</td>
                <td className="td num text-right">{pct(s.win_rate)} <span className="text-muted">{s.win_ci ? `${pct(s.win_ci[0], 0)}–${pct(s.win_ci[1], 0)}` : ""}</span></td>
                <td className={clsx("td num text-right", evTone)}>{evText(s.ev)} <span className="text-muted">{s.ev_ci ? `${evText(s.ev_ci[0])}…${evText(s.ev_ci[1])}` : ""}</span></td>
                <td className={clsx("td num text-right", s.pnl > 0 ? "text-up" : s.pnl < 0 ? "text-down" : "")}>{usd(s.pnl)}</td>
                <td className="td num text-right">{usd(s.max_drawdown)}</td>
                <td className="td num text-right">{s.avg_entry_frac == null ? "—" : `${(s.avg_entry_frac * 100).toFixed(0)}% in`}</td>
                <td className="td num text-right">{s.avg_price == null ? "—" : `${(s.avg_price * 100).toFixed(0)}¢`}</td>
              </tr>
            );
          }))}
        </tbody>
      </table>
    </div>
  );
}

function CompareResult({ r }: { r: Result }) {
  const [type, setType] = useState("called");
  if (!r.current || !r.candidate) return null;
  const ct = r.current.calls.types.find((t) => t.type === type);
  const dt = r.candidate.calls.types.find((t) => t.type === type);
  return (
    <div className="space-y-4">
      <Card title="Strategies — live settings vs candidate (same markets)">
        <StratTable cur={r.current} cand={r.candidate} />
        <p className="mt-2 text-[11px] text-muted">Green EV = even the low end of the 95% range is positive. A candidate is only better if its range clears the live one — overlapping ranges are noise.</p>
      </Card>
      <Card title="Call accuracy in the simulation" actions={
        <select aria-label="Call type" className="input w-auto text-xs" value={type} onChange={(e) => setType(e.target.value)}>
          {r.current.calls.types.map((t) => <option key={t.type} value={t.type}>{t.label}</option>)}
        </select>}>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px]"><thead><TallyHead first="Settings" /></thead>
            <tbody>
              {ct && <tr className="border-t border-line"><td className="td">Live settings</td><TallyCells t={ct} /></tr>}
              {dt && <tr className="border-t border-line bg-panel2/60"><td className="td">Candidate</td><TallyCells t={dt} /></tr>}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}

function SweepResult({ r }: { r: Result }) {
  const rows = [...(r.rows ?? [])].sort((a, b) => (b.holdout.ev ?? -1) - (a.holdout.ev ?? -1));
  return (
    <Card title="Early-value settings sweep">
      <p className={clsx("mb-2 text-sm font-medium", r.recommended ? "text-up" : "text-warn")}>{r.verdict}</p>
      <p className="mb-2 text-xs text-muted">Chosen on the older {r.n_dev} markets, judged on the newer {r.n_holdout} it never saw. {r.picked_on_dev && `Best on the older markets: ${r.picked_on_dev}.`}</p>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[820px] text-xs">
          <thead><tr><th className="th">Latest entry</th><th className="th">Min confidence</th><th className="th">Min edge</th>
            <th className="th text-right">Older: trades / EV</th><th className="th text-right">Newer: trades</th><th className="th text-right">Newer: win rate</th>
            <th className="th text-right">Newer: EV per trade (95%)</th><th className="th text-right">Passes checks</th></tr></thead>
          <tbody>
            {rows.map((x) => (
              <tr key={x.id} className={clsx("border-t border-line", x.passes && "bg-up/10")}>
                <td className="td num">{(x.params.max_frac_elapsed * 100).toFixed(0)}%</td>
                <td className="td num">{(x.params.min_confidence * 100).toFixed(0)}%</td>
                <td className="td num">{(x.params.min_edge * 100).toFixed(0)}¢</td>
                <td className="td num text-right">{x.dev.n} / {evText(x.dev.ev)}</td>
                <td className="td num text-right">{x.holdout.n}</td>
                <td className="td num text-right">{pct(x.holdout.win_rate)}</td>
                <td className="td num text-right">{evText(x.holdout.ev)} <span className="text-muted">{x.holdout.ev_ci ? `${evText(x.holdout.ev_ci[0])}…${evText(x.holdout.ev_ci[1])}` : ""}</span></td>
                <td className="td text-right">{x.passes ? "✓" : <span className="text-muted" title={`FDR ${x.fdr_pass ? "pass" : "fail"} · deflated Sharpe ${(x.deflated_sharpe_prob * 100).toFixed(0)}%`}>no</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

export default function BacktestPage() {
  const cfg = useApi<Resp>("/api/settings");
  const jobs = useApi<{ jobs: Job[] }>("/api/backtests");
  const [draft, setDraft] = useState<S | null>(null);
  const [days, setDays] = useState(7);
  const [label, setLabel] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [openId, setOpenId] = useState<number | null>(null);
  const job = useApi<Job>(openId ? `/api/backtests/${openId}` : null, [openId]);
  useEffect(() => {
    if (!cfg.data) return;
    let d: S = structuredClone(cfg.data.settings);
    try { const raw = sessionStorage.getItem(BACKTEST_DRAFT_KEY); if (raw) d = JSON.parse(raw); } catch { /* ignore */ }
    setDraft(d);
  }, [cfg.data]);
  const active = (jobs.data?.jobs ?? []).some((j) => j.status === "queued" || j.status === "running");
  useEffect(() => {
    if (!active && !(job.data && (job.data.status === "queued" || job.data.status === "running"))) return;
    const t = setInterval(() => { jobs.reload(); if (openId) job.reload(); }, 3000);
    return () => clearInterval(t);
  }, [active, job.data?.status, openId]); // eslint-disable-line react-hooks/exhaustive-deps
  const changed = useMemo(() => (cfg.data && draft ? changedPaths(cfg.data.settings, draft) : []), [cfg.data, draft]);
  if (cfg.error) return <ErrorBox error={cfg.error} />;
  if (!cfg.data || !draft) return <div className="flex justify-center p-10"><Spinner /></div>;
  const C = cfg.data;
  const set = (p: string, v: unknown) => setDraft((d) => {
    const keys = p.split("."); const out = structuredClone(d as S); let cur = out;
    keys.slice(0, -1).forEach((k) => { cur = cur[k]; }); cur[keys[keys.length - 1]] = v; return out;
  });
  const run = async (kind: "compare" | "sweep") => {
    setErr(null);
    try {
      const r = await post<{ id: number }>("/api/backtests", { kind, settings: kind === "compare" ? draft : null, days, label: label || (kind === "sweep" ? "Early-value sweep" : changed.slice(0, 3).map((p) => C.help[p]?.label ?? p).join(", ") || "live settings") });
      setOpenId(r.id); jobs.reload();
    } catch (e) { setErr((e as Error).message); }
  };
  const res = job.data?.result;

  return (
    <div className="space-y-4">
      <h1 className="text-lg font-semibold">Backtest settings</h1>
      <p className="text-xs text-muted">Runs the live settings and your candidate over the same recent settled markets, so you can see what a change would have done before you save it. Takes about a minute.</p>
      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="Candidate settings" className="lg:col-span-2">
          {changed.length === 0 ? <p className="mb-3 text-xs text-muted">Same as the live settings — change something below (or on the Settings page) to compare.</p> : (
            <ul className="mb-3 space-y-0.5 text-xs">{changed.map((p) => (
              <li key={p}><span className="font-medium">{C.help[p]?.label ?? p}</span>: <span className="text-muted">{fmtSetting(C.help[p]?.unit ?? "", getPath(C.settings, p))}</span> → <span className="text-info">{fmtSetting(C.help[p]?.unit ?? "", getPath(draft, p))}</span>
                {!SIMULATED_FIELDS.includes(p) && !p.startsWith("windows") && <span className="ml-1 text-warn">(not simulated)</span>}</li>))}</ul>
          )}
          <div className="grid gap-3 md:grid-cols-2">
            {SIMULATED_FIELDS.map((p) => <Field key={p} path={p} h={C.help[p]} s={draft} defaults={C.settings} bounds={C.bounds} set={set} presets={C.presets} />)}
          </div>
          <p className="mt-2 text-[11px] text-muted">"default" here means the live value. Sizing presets and loss limits aren't simulated (every simulated trade risks $5).</p>
        </Card>
        <Card title="Run">
          <div className="space-y-3">
            <div><label className="label" htmlFor="bt-days">Recent days of settled markets</label>
              <input id="bt-days" type="number" min={1} max={30} className="input num w-24" value={days} onChange={(e) => setDays(Math.max(1, Math.min(30, Number(e.target.value))))} /></div>
            <div><label className="label" htmlFor="bt-label">Name (optional)</label><input id="bt-label" className="input" value={label} onChange={(e) => setLabel(e.target.value)} /></div>
            <ErrorBox error={err} />
            <button className="btn-primary w-full" disabled={active} onClick={() => run("compare")}>Compare with live settings</button>
            <button className="btn-ghost w-full" disabled={active} onClick={() => run("sweep")} title="Tries 18 Early-value settings and checks them on markets they didn't see">Find better Early-value settings</button>
            {active && <p className="text-xs text-info">A backtest is running…</p>}
            <button className="btn-ghost w-full text-xs" onClick={() => { sessionStorage.removeItem(BACKTEST_DRAFT_KEY); setDraft(structuredClone(C.settings)); }}>Start again from the live settings</button>
          </div>
        </Card>
      </div>

      <Card title="Backtests">
        {!jobs.data ? <Spinner /> : jobs.data.jobs.length === 0 ? <Empty>None yet.</Empty> : (
          <ul className="space-y-1 text-xs">{jobs.data.jobs.map((j) => (
            <li key={j.id}><button className={clsx("w-full rounded px-2 py-1 text-left hover:bg-panel2", openId === j.id && "bg-panel2")} onClick={() => setOpenId(j.id)}>
              <span className="font-medium">#{j.id} {j.label || j.kind}</span> <span className="text-muted">· {j.kind} · {j.days} d · {ago(j.created_at)}</span>{" "}
              <span className={clsx(j.status === "done" ? "text-up" : j.status === "failed" ? "text-down" : "text-info")}>{j.status}</span>
              {j.n_markets != null && <span className="text-muted"> · {j.n_markets} markets · {j.elapsed_s}s</span>}{j.error && <span className="text-down"> · {j.error}</span>}
            </button></li>))}</ul>
        )}
      </Card>

      {openId && !job.data && <Spinner />}
      {job.data && (job.data.status === "queued" || job.data.status === "running") && <Card><p className="text-sm text-info">Backtest #{job.data.id} is {job.data.status}…</p></Card>}
      {res && job.data?.status === "done" && (
        <div className="space-y-2">
          <Honest>{res.label}. {res.n_markets ?? `${res.n_dev} + ${res.n_holdout}`} markets{res.fidelity && ` (${res.fidelity.recorded} with our recorded books, ${res.fidelity.backfill} from venue 1-minute data)`}{res.span && `, ${new Date(res.span[0] * 1000).toLocaleDateString()} – ${new Date(res.span[1] * 1000).toLocaleDateString()}`}.</Honest>
          {res.not_simulated && res.not_simulated.length > 0 && <p className="text-xs text-warn">Not reflected in this backtest: {res.not_simulated.map((p) => C.help[p]?.label ?? p).join(", ")}.</p>}
          {(res.n_markets === 0 || (res.kind === "sweep" && !res.n_dev))
            ? <Empty>No settled markets with usable data in that period yet — try more days.</Empty>
            : res.kind === "sweep" ? <SweepResult r={res} /> : <CompareResult r={res} />}
          {res.caveats && <ul className="list-disc pl-5 text-[11px] text-muted">{res.caveats.map((c) => <li key={c}>{c}</li>)}</ul>}
        </div>
      )}
    </div>
  );
}
