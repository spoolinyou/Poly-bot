import clsx from "clsx";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Card, Empty, ErrorBox, Honest, Spinner, TitleBlock } from "../components/ui";
import { ago, pct } from "../lib/format";
import { useApi } from "../lib/hooks";
import { TodayTally, useTodayTally } from "../components/TodayTally";
import { resultLabel } from "../lib/states";

export type Tally = {
  n: number; right: number; accuracy: number | null; ci: [number, number] | null; avg_confidence: number | null;
  avg_frac: number | null; n_priced: number; break_even: number | null; edge: number | null; edge_ci: [number, number] | null;
  calibration_gap: number | null;
};
export type TypeRow = Tally & { type: string; label: string; bands: (Tally & { band: string })[]; horizons: (Tally & { horizon: string })[] };
type Summary = { n_markets: number; types: TypeRow[]; days: number; label: string; explain: Record<string, any> };
type Read = { side: string; conf: number; frac: number | null; price: number | null; right: boolean | null; state?: string; blocked?: string; flipped_from?: string } | null;
type Recent = { calls: { slug: string; asset: string; horizon: string; window_end: string; outcome: string | null; result: string;
  final_side: string | null; final_state: string; flips: number; source: string; early: Read; first_call: Read;
  first_call_type: string | null; locked: Read; final: Read }[] };

const pp = (x: number | null | undefined) => (x == null ? "—" : `${x >= 0 ? "+" : "−"}${Math.abs(x * 100).toFixed(1)} pts`);

export function AccuracyBar({ t }: { t: Tally }) {
  if (t.accuracy == null) return null;
  return (
    <div className="relative h-2 w-28 rounded bg-panel2" title={`accuracy ${pct(t.accuracy)} vs break-even ${pct(t.break_even)}`}>
      {t.ci && <div className="absolute h-full rounded bg-info/25" style={{ left: `${t.ci[0] * 100}%`, width: `${(t.ci[1] - t.ci[0]) * 100}%` }} />}
      <div className="absolute top-0 h-full w-0.5 bg-info" style={{ left: `${t.accuracy * 100}%` }} />
      {t.break_even != null && <div className="absolute -top-0.5 h-3 w-0.5 bg-warn" style={{ left: `${Math.min(1, t.break_even) * 100}%` }} />}
    </div>
  );
}

export function TallyCells({ t }: { t: Tally }) {
  const tone = t.edge == null ? "" : t.edge_ci && t.edge_ci[0] > 0 ? "text-up" : t.edge_ci && t.edge_ci[1] < 0 ? "text-down" : "text-muted";
  return (
    <>
      <td className="td num text-right">{t.n}</td>
      <td className="td num text-right">{pct(t.accuracy)}</td>
      <td className="td num text-right text-muted">{t.ci ? `${pct(t.ci[0], 0)}–${pct(t.ci[1], 0)}` : "—"}</td>
      <td className="td"><AccuracyBar t={t} /></td>
      <td className="td num text-right">{pct(t.avg_confidence)}</td>
      <td className="td num text-right">{pct(t.break_even)}</td>
      <td className={clsx("td num text-right font-medium", tone)} title={t.edge_ci ? `95% range ${pp(t.edge_ci[0])} to ${pp(t.edge_ci[1])}` : ""}>{pp(t.edge)}</td>
      <td className={clsx("td num text-right", t.calibration_gap != null && Math.abs(t.calibration_gap) > 0.05 && "text-warn")}>{pp(t.calibration_gap)}</td>
    </>
  );
}

export function TallyHead({ first }: { first: string }) {
  return (
    <tr>
      <th className="th">{first}</th><th className="th text-right">Calls</th><th className="th text-right">Right</th>
      <th className="th text-right">95% range</th><th className="th">vs break-even</th><th className="th text-right">Avg confidence</th>
      <th className="th text-right">Break-even</th><th className="th text-right">Edge</th><th className="th text-right">Calibration</th>
    </tr>
  );
}

function ReadCell({ r, label }: { r: Read; label?: string }) {
  if (!r) return <span className="text-muted">—</span>;
  return (
    <span className="whitespace-nowrap">
      <span className={r.side === "UP" ? "text-up" : "text-down"}>{r.side === "UP" ? "▲" : "▼"} {r.side}</span>{" "}
      <span className="num">{(r.conf * 100).toFixed(0)}%</span>
      {r.frac != null && <span className="text-muted"> @{(r.frac * 100).toFixed(0)}%</span>}
      {label && <span className="text-muted"> {label}</span>}
      {r.blocked && <span className="text-warn" title={`Trading was paused when this call was made: ${r.blocked}`}> ⏸</span>}
      {r.flipped_from && <span className="text-warn" title={`Reversed from ${r.flipped_from} and never came back: graded wrong whatever the outcome.`}> ↺</span>}
      {r.right != null && <span className={r.right ? "text-up" : "text-down"}> {r.right ? "✓" : "✗"}</span>}
    </span>
  );
}

export default function CallsPage() {
  const [days, setDays] = useState("7");
  const [horizon, setHorizon] = useState("");
  const [asset, setAsset] = useState("");
  const [source, setSource] = useState("all");
  const [botOnly, setBotOnly] = useState(false);
  const qs = `days=${days}&source=${source}${horizon ? `&horizon=${horizon}` : ""}${asset ? `&asset=${asset}` : ""}${botOnly ? "&bot_windows_only=true" : ""}`;
  const sum = useApi<Summary>(`/api/calls/summary?${qs}`, [qs]);
  const rec = useApi<Recent>(`/api/calls/recent?limit=60&${qs.replace("&bot_windows_only=true", "")}`, [qs]);
  const [focus, setFocus] = useState("called");
  const types = sum.data?.types ?? [];
  const sel = types.find((t) => t.type === focus) ?? types[0];
  const tally = useTodayTally();

  return (
    <div className="space-y-4">
      <TodayTally t={tally} />
      <div className="flex flex-wrap items-end gap-2">
        <TitleBlock index="02" label="Calls" title="How often the bot is right" sub="Graded from each window\u2019s first call." />
        <select aria-label="Period" className="input select-pill" value={days} onChange={(e) => setDays(e.target.value)}>
          <option value="1">Last 24 h</option><option value="7">Last 7 days</option><option value="30">Last 30 days</option><option value="90">Last 90 days</option>
        </select>
        <select aria-label="Window" className="input select-pill" value={horizon} onChange={(e) => setHorizon(e.target.value)}>
          <option value="">All windows</option>{["5m", "15m", "1h", "4h", "1d"].map((h) => <option key={h} value={h}>{h}</option>)}
        </select>
        <select aria-label="Coin" className="input select-pill" value={asset} onChange={(e) => setAsset(e.target.value)}>
          <option value="">All coins</option>{["btc", "eth", "sol", "xrp"].map((a) => <option key={a} value={a}>{a.toUpperCase()}</option>)}
        </select>
        <select aria-label="Source" className="input select-pill" value={source} onChange={(e) => setSource(e.target.value)}>
          <option value="all">Live + rebuilt history</option><option value="live">Live ledger only</option><option value="history">Rebuilt history only</option>
        </select>
        <label className="flex items-center gap-1.5 text-xs"><input type="checkbox" checked={botOnly} onChange={(e) => setBotOnly(e.target.checked)} />Bot's windows only</label>
      </div>

      <Card>
        <ul className="space-y-1 text-xs text-muted">
          <li><strong className="text-fg">Right</strong> — share of markets where that call's side matched the official result. The <strong className="text-fg">95% range</strong> is where the true rate probably lies given the sample size.</li>
          <li><strong className="text-fg">Break-even</strong> — what that side cost at that moment plus the fee. Buying the call paid on average only if <em>Right</em> beat it (blue line past the orange mark). <strong className="text-fg">Edge</strong> is the difference: green only when even the low end of the range is above break-even.</li>
          <li><strong className="text-fg">Calibration</strong> — Right minus average confidence: near 0 means the confidence % can be taken at face value.</li>
          <li>Reads at 10–90% show the model's side at that point of the window: they answer <em>how early the confidence can be trusted</em>.</li>
          <li><strong className="text-fg">⏸</strong> — the call was made while a risk filter had trading paused (wide spread, chop, thin or spoof-like book). Since 12 Nov 2026 such calls are recorded and graded like any other; before that they showed as <em>no call</em>.</li>
        </ul>
        <Honest>{sum.data ? `${sum.data.label}. ${sum.data.n_markets} settled markets.` : undefined}</Honest>
      </Card>

      <ErrorBox error={sum.error} />
      {!sum.data ? <div className="flex justify-center p-10"><Spinner /></div> : types.length === 0 ? (
        <Empty>No graded calls in this period yet. Markets appear here once they settle.</Empty>
      ) : (
        <>
          <Card title="Each type of call: how often it was right, and did it pay?">
            <div className="overflow-x-auto">
              <table className="rt w-full min-w-[820px]">
                <thead><TallyHead first="Call" /></thead>
                <tbody>
                  {types.map((t) => (
                    <tr key={t.type} className={clsx("cursor-pointer border-t border-line hover:bg-panel2", t.type === sel?.type && "bg-panel2")} onClick={() => setFocus(t.type)}>
                      <td className="td">{t.label}{t.avg_frac != null && !t.type.startsWith("cp") && <span className="text-[11px] text-muted"> · avg at {(t.avg_frac * 100).toFixed(0)}%</span>}</td>
                      <TallyCells t={t} />
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="mt-2 text-[11px] text-muted">Click a row for its confidence bands and windows. Slippage isn't in this table — backtests and paper trades include it.</p>
          </Card>

          {sel && (
            <div className="grid gap-4">
              <Card title={<>{sel.label}: by confidence</>}>
                <div className="overflow-x-auto">
                  <table className="rt w-full min-w-[640px]"><thead><TallyHead first="Confidence" /></thead>
                    <tbody>{sel.bands.map((b) => <tr key={b.band} className="border-t border-line"><td className="td num">{b.band}</td><TallyCells t={b} /></tr>)}</tbody>
                  </table>
                </div>
                <p className="mt-2 text-[11px] text-muted">If the confidence is honest, each band is right about as often as its confidence says.</p>
              </Card>
              <Card title={<>{sel.label}: by window</>}>
                <div className="overflow-x-auto">
                  <table className="rt w-full min-w-[640px]"><thead><TallyHead first="Window" /></thead>
                    <tbody>{sel.horizons.map((h) => <tr key={h.horizon} className="border-t border-line"><td className="td">{h.horizon}</td><TallyCells t={h} /></tr>)}</tbody>
                  </table>
                </div>
              </Card>
            </div>
          )}
        </>
      )}

      <Card title="Recent calls">
        {!rec.data ? <Spinner /> : rec.data.calls.length === 0 ? <Empty>None yet.</Empty> : (
          <div className="overflow-x-auto">
            <table className="rt w-full min-w-[860px] text-xs">
              <thead><tr><th className="th">Settled</th><th className="th">Market</th><th className="th">Early read (25%)</th><th className="th">First call</th><th className="th">LOCKED</th><th className="th">Final call</th><th className="th">Result</th></tr></thead>
              <tbody>
                {rec.data.calls.map((c) => (
                  <tr key={c.slug} className="border-t border-line">
                    <td className="td text-muted">{ago(c.window_end)}</td>
                    <td className="td"><Link className="uppercase" to={`/market/${c.slug}`}>{c.asset} {c.horizon}</Link>{c.flips > 0 && <span className="ml-1 text-warn">↺{c.flips}</span>}{c.source === "history" && <span className="ml-1 text-[10px] text-muted">rebuilt</span>}</td>
                    <td className="td"><ReadCell r={c.early} /></td>
                    <td className="td"><ReadCell r={c.first_call} label={c.first_call_type ?? undefined} /></td>
                    <td className="td"><ReadCell r={c.locked} /></td>
                    <td className="td"><ReadCell r={c.final} /></td>
                    <td className="td">
                      {c.outcome ? <span className={c.outcome === "UP" ? "text-up" : "text-down"}>{c.outcome}</span> : "void"}{" "}
                      <span title={resultLabel(c.result, c.final?.flipped_from, c.final_side).title} className={clsx("font-semibold", c.result === "WIN" ? "text-up" : c.result === "LOSS" ? "text-down" : "text-muted")}>{resultLabel(c.result, c.final?.flipped_from, c.final_side).text}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}

