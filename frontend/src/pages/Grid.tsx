import clsx from "clsx";
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { MarketGauges } from "../components/Gauges";
import { CallPanel, Card, Empty, Fit, PageHeader, StateBadge, Spinner } from "../components/ui";
import { useAuth } from "../lib/auth";
import { cents, countdown, num, pct, clock } from "../lib/format";
import { useLive, useNow } from "../lib/hooks";
import { resultLabel } from "../lib/states";
import { HORIZON_LABEL, type AlgoVote, type EnsembleVote, type Feeds, type FlipWatch, type GaugeThresholds, type Grid, type GridRow, type SignalMsg } from "../lib/types";
import { get } from "../lib/api";
import { live } from "../lib/ws";
import { TodayTally, useTodayTally } from "../components/TodayTally";

/** Distance from the price to beat, by the live index price (what you see moving) and by the 60 s
 *  average that settles the market (it trails the live price by ~30 s in a move). */
export function distance(r: GridRow): { live: number | null; avg: number | null; sigma: number | null } {
  if (r.price_to_beat == null) return { live: null, avg: null, sigma: null };
  const ptb = Number(r.price_to_beat);
  const fresh = r.live_value != null && (r.live_age_ms == null || r.live_age_ms < 5000);
  return {
    live: fresh ? Number(r.live_value) - ptb : null,
    avg: r.index_value != null ? Number(r.index_value) - ptb : null,
    sigma: r.z,
  };
}

/** A signed distance, in a slot as wide as the widest it gets, so the numbers beside it never shift. */
function Signed({ v, widest }: { v: number | null; widest: string }) {
  return (
    <Fit widest={[widest]} align="right">
      {v == null ? "—" : <span className={v >= 0 ? "text-up" : "text-down"}>{v >= 0 ? "+" : "−"}{num(Math.abs(v))}</span>}
    </Fit>
  );
}

export function MarketCard({ r, now, ts, admin, th }: { r: GridRow; now: number; ts: number | null; admin: boolean; th?: GaugeThresholds }) {
  // seconds_left was computed when the Engine published; age it locally so the countdown ticks smoothly.
  const left = Math.max(0, r.seconds_left - (ts ? (now - ts) / 1000 : 0));
  const total = (r.window_end_ms - r.window_start_ms) / 1000;
  const elapsed = Math.min(1, Math.max(0, 1 - left / total));
  const pre = now < r.window_start_ms;
  const d = distance(r);
  const mid = r.bid != null && r.ask != null ? (Number(r.bid) + Number(r.ask)) / 2 : null;
  // the distance slot fits a 1% move from the price to beat; a bigger move (rare) widens it rather than clipping it
  const wide = `−${num(Math.max(1, Number(r.price_to_beat ?? r.index_value ?? 1) * 0.01))}`.replace(/\d/g, "8");
  return (
    <Link to={`/market/${r.slug}`} className={clsx("card group block transition hover:border-line2 hover:bg-panel", r.state === "LOCKED" && "border-lock/40", r.state === "HALTED" && "border-down/40")}>
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="flex items-baseline gap-2 whitespace-nowrap">
            <span className="text-[19px] font-medium uppercase leading-none tracking-[-0.02em]">{r.asset}</span>
            <span className="eyebrow">{HORIZON_LABEL[r.horizon] ?? r.horizon}</span>
          </div>
          <div className="num mt-1.5 text-[11px] text-muted">{pre ? `opens in ${countdown((r.window_start_ms - now) / 1000)}` : `${countdown(left)} left`}</div>
        </div>
        <div className="flex flex-col items-end gap-1">
          <StateBadge fixed state={r.blocked && r.call_state ? r.call_state : r.state} side={r.side} />
          {/* the slot is always there, so a pause never changes the card's height (mobile jitter) */}
          <span title={r.blocked ? `Trading paused: ${r.blocked}. The call still stands and is graded.` : undefined} aria-hidden={!r.blocked}
                className={clsx("rounded-full border border-warn/30 px-2 py-[3px] font-mono text-[9.5px] uppercase leading-none tracking-[0.08em] text-warn", !r.blocked && "invisible")}>Trade paused</span>
        </div>
      </div>
      <div className="mt-3 h-px overflow-hidden bg-line2" title={`${(elapsed * 100).toFixed(0)}% of the window gone`}><div className="h-full bg-fg/70" style={{ width: `${elapsed * 100}%` }} /></div>
      <CallPanel state={r.state} side={r.side} confidence={r.confidence} pUp={r.p_up} firstCall={r.first_call} callState={r.call_state} blockedWhy={r.blocked} />
      <div className="h-5 overflow-hidden">{!pre && <FlipWatchLine f={r.flip} />}</div>
      <div className="mt-1 h-[60px] overflow-hidden"><MarketGauges r={r} th={th} size={56} compact /></div>
      <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5 whitespace-nowrap text-[12px] [&>dd]:num [&>dd]:truncate [&>dt]:text-[11.5px]">
        <dt className="text-muted">Price to beat</dt><dd className="text-right">{r.price_to_beat ? num(r.price_to_beat) : "waiting"}</dd>
        <dt className="text-muted" title="The live index price, estimated from Coinbase, Kraken, Bitstamp, Gemini and Crypto.com">Price now (live)</dt>
        <dd className="text-right">{d.live != null ? num(r.live_value) : "—"} <Signed v={d.live} widest={wide} /><Fit widest={["(+8.8σ)"]} className="invisible ml-1"> </Fit></dd>
        <dt className="text-muted" title="What settles the market: the average of the last 60 one-second index prints. It trails the live price by about 30 s when the price moves.">60 s avg (settles)</dt>
        <dd className="text-right">{num(r.index_value)} <Signed v={d.avg} widest={wide} /><Fit widest={["(+8.8σ)"]} align="right" className="ml-1 text-muted">
          {d.sigma != null ? `(${d.sigma >= 0 ? "+" : "−"}${Math.abs(d.sigma).toFixed(1)}σ)` : ""}</Fit></dd>
        <dt className="text-muted">Model P(Up)</dt><dd className="text-right">{pct(r.p_up)}</dd>
        <dt className="text-muted">Market (bid/ask)</dt><dd className="text-right">{r.bid ?? "—"} / {r.ask ?? "—"} <Fit widest={["· 100%"]} align="right" className="text-muted">{mid != null ? `· ${pct(mid, 0)}` : ""}</Fit></dd>
        <dt className="text-muted">Edge after fees</dt><dd className={clsx("text-right", r.edge != null && r.edge > 0 && "text-up")}>{cents(r.edge)}</dd>
      </dl>
      <div className="h-[56px] overflow-hidden"><EnsemblePanel v={r.ensemble ?? null} status={r.ensemble_status} pre={pre} /></div>
      <p className="mt-1 h-8 overflow-hidden text-[11px] leading-4 text-muted line-clamp-2" title={r.reason || undefined}>{r.reason}</p>
      <div className="h-7 overflow-hidden"><LastWindow p={r.previous} /></div>
      <div className="mt-1 flex h-5 flex-nowrap gap-1 overflow-hidden text-[10px]">
        {r.traded ? <span className="tag text-fg/80">bot window</span> : <span className="tag text-muted">watch only</span>}
        {r.rule !== "RECOGNIZED" && <span className="tag border-warn/30 text-warn">rule {r.rule.toLowerCase()} → no trade</span>}
        {admin && r.size && <span className="tag border-lock/30 text-lock" title={r.size.why}>size ${num(r.size.usd)}</span>}
      </div>
    </Link>
  );
}

/** The algorithm ensemble's vote: combined side and %, how many of the algos agree, and each algo's lean.
 *  Shown beside the model's call, never instead of it: it has not passed backtest → paper → live (D38). */
export function EnsemblePanel({ v, status, pre }: { v: EnsembleVote | null; status?: string; pre?: boolean }) {
  if (!v) {
    if (pre || !status) return null;
    return <p className="mt-2 text-[11px] text-muted" title="The algorithm ensemble (research stage)">Algos: {status === "ok" ? "no vote yet" : status}</p>;
  }
  const up = v.side === "UP";
  if (v.usable === false) {
    return <p className="mt-2 text-[11px] text-muted" title="Algorithm ensemble — not counted until it has enough data">Algos: {v.why_not ?? "not enough data yet"}</p>;
  }
  const side = v.weight_side ?? null;
  return (
    <div className="mt-2 rounded-md border border-line bg-panel2/30 px-2 py-1.5 text-[11px]" title="Algorithm ensemble — research stage, paper only. Graded on the Calls page beside the model and the price.">
      {/* fixed columns, each as wide as its widest value: nothing moves when the vote changes */}
      <div className="grid grid-cols-[auto_1fr_auto_auto] items-center gap-2">
        <span className="eyebrow text-[9.5px]">Algos</span>
        <Fit widest={["▼ DOWN 100%"]} className={clsx("num font-semibold", up ? "text-up" : "text-down")}>{up ? "▲" : "▼"} {v.side} {pct(v.conf, 0)}</Fit>
        <Fit widest={[`${v.algos.length}/${v.algos.length} agree`]} align="right" className="num text-muted">
          <span title={side == null ? "Algos with enough inputs that point this way" : `${pct(side, 0)} of the vote's weight is on this side; the bar below shows each algo's share`}>{v.agree}/{v.voting} agree</span>
        </Fit>
        <Fit widest={["−88.8¢"]} align="right" className={clsx("num", v.edge != null && v.edge > 0 ? "text-up" : "text-muted")}>
          <span title="Edge after fees and 1¢ slippage at the price to buy this side">{v.edge == null ? "—" : cents(v.edge)}</span>
        </Fit>
      </div>
      <VoteStrip algos={v.algos} />
    </div>
  );
}

/** One slim bar, one segment per algo: its width is that algo's share of the combined vote, its colour
 *  the side it pulls to (UP segments first). Hover or tap a segment for the algo's name and share. */
export function VoteStrip({ algos }: { algos: AlgoVote[] }) {
  // every algo gets a segment, even one the combiner gives almost no weight: those draw as a thin grey
  // sliver, so the bar always has all of them (13), never only the ones with weight
  const weighted = algos.some((a) => (a.share ?? 0) > 0.005);
  if (!weighted) {
    // an older model without weights: the original equal columns, height = how sure each algo is
    return (
      <div className="mt-1 grid gap-0.5" style={{ gridTemplateColumns: `repeat(${algos.length}, minmax(0, 1fr))` }} aria-label="Each algorithm's P(Up)">
        {algos.map((a) => (
          <div key={a.name} title={`${a.label}: P(Up) ${pct(a.p_up, 0)}`} className="flex h-4 flex-col justify-end overflow-hidden rounded-sm bg-panel2">
            <div className={clsx("w-full", !a.inputs ? "bg-line" : a.p_up >= 0.5 ? "bg-up/70" : "bg-down/70")} style={{ height: `${Math.max(8, Math.abs(a.p_up - 0.5) * 200)}%` }} />
          </div>
        ))}
      </div>
    );
  }
  const pulls = (a: AlgoVote) => a.votes !== false && (a.share ?? 0) > 0.005 && (a.toward === "UP" || a.toward === "DOWN");
  const ordered = [...algos.filter((a) => pulls(a) && a.toward === "UP").sort((a, b) => (b.share ?? 0) - (a.share ?? 0)),
                   ...algos.filter((a) => !pulls(a)),
                   ...algos.filter((a) => pulls(a) && a.toward === "DOWN").sort((a, b) => (a.share ?? 0) - (b.share ?? 0))];
  return (
    <div className="mt-1 flex h-2.5 gap-px overflow-hidden rounded-sm" role="img"
         aria-label={`Vote weight: ${ordered.map((a) => `${a.label} ${a.toward ?? ""} ${pct(a.share ?? 0, 0)}`).join(", ")}`}>
      {ordered.map((a) => (
        <div key={a.name} title={`${a.label}: ${pullText(a)}`} style={{ flexGrow: a.share ?? 0, flexBasis: 0, minWidth: 3 }}
             className={clsx(!pulls(a) ? "bg-line" : a.toward === "UP" ? "bg-up/80" : "bg-down/80")} />
      ))}
    </div>
  );
}

function pullText(a: AlgoVote): string {
  if (a.votes === false) return `too few inputs (${a.inputs}/${a.of}), ${pct(a.share ?? 0, 0)} of the weight`;
  if ((a.share ?? 0) <= 0.005) return `almost no weight in the combined vote (its own P(Up) ${pct(a.p_up, 0)})`;
  return `${a.toward === "UP" ? "pulls UP" : a.toward === "DOWN" ? "pulls DOWN" : "no pull"} with ${pct(a.share ?? 0, 0)} of the weight (its own P(Up) ${pct(a.p_up, 0)})`;
}

/** The combined pull split by side: how much of the weight points each way, and how many algos. */
export function WeightBar({ wUp, nUp, nDown }: { wUp: number; nUp: number; nDown: number }) {
  return (
    <div className="mt-1" aria-label="Share of the combined pull toward each side">
      <div className="flex h-1.5 overflow-hidden rounded bg-panel2">
        <div className="bg-up/70" style={{ width: `${wUp * 100}%` }} />
        <div className="bg-down/70" style={{ width: `${(1 - wUp) * 100}%` }} />
      </div>
      <div className="num mt-0.5 flex justify-between text-muted">
        <span><span className="text-up">▲ UP {pct(wUp, 0)}</span> of the weight · {nUp} algo{nUp === 1 ? "" : "s"}</span>
        <span>{nDown} algo{nDown === 1 ? "" : "s"} · <span className="text-down">▼ DOWN {pct(1 - wUp, 0)}</span></span>
      </div>
    </div>
  );
}

/** Every algo's pull on the combined vote, biggest first (market page). */
export function AlgoTable({ v }: { v: EnsembleVote }) {
  const rows = [...v.algos].sort((a, b) => (b.share ?? 0) - (a.share ?? 0));
  return (
    <div className="card text-xs">
      <div className="mb-1 flex flex-wrap items-baseline justify-between gap-2">
        <span className="font-semibold">Algos: <span className={v.side === "UP" ? "text-up" : "text-down"}>{v.side === "UP" ? "▲" : "▼"} {v.side} {pct(v.conf, 0)}</span></span>
        <span className="text-muted">research stage · paper only · model {v.model ?? "—"}</span>
      </div>
      {v.weight_up != null && <WeightBar wUp={v.weight_up} nUp={v.pulling_up ?? 0} nDown={v.pulling_down ?? 0} />}
      <table className="num mt-2 w-full">
        <thead className="text-left text-muted"><tr><th className="font-normal">Algo</th><th className="font-normal">Pulls</th><th className="font-normal">Share of the weight</th><th className="text-right font-normal">Its own P(Up)</th><th className="text-right font-normal">Inputs</th></tr></thead>
        <tbody>
          {rows.map((a) => (
            <tr key={a.name} className={clsx(a.votes === false && "text-muted")}>
              <td>{a.label}</td>
              <td className={a.toward === "UP" ? "text-up" : a.toward === "DOWN" ? "text-down" : ""}>{a.toward === "UP" ? "▲ UP" : a.toward === "DOWN" ? "▼ DOWN" : "—"}</td>
              <td><div className="flex items-center gap-1"><div className="h-1.5 w-24 overflow-hidden rounded bg-panel2"><div className={a.toward === "UP" ? "h-full bg-up/70" : "h-full bg-down/70"} style={{ width: `${(a.share ?? 0) * 100}%` }} /></div>{pct(a.share ?? 0, 0)}</div></td>
              <td className="text-right">{pct(a.p_up, 0)}</td>
              <td className="text-right">{a.inputs}/{a.of}{a.votes === false ? " (no vote)" : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-1 text-muted">Share = how much of the combined vote each algo moves (its weight in the combiner × how sure it is). An algo the combiner weighs negatively pulls against what it says.</p>
    </div>
  );
}

/** Flip watch (D41): how likely the call is to fall behind before the close, and which way it is heading. */
export function FlipWatchLine({ f }: { f: FlipWatch | null | undefined }) {
  if (!f) return null;
  const badge = { behind: "BEHIND NOW", high: "FLIP RISK", watch: "WATCH", low: "STEADY" }[f.level];
  const heading = f.toward == null ? "" : f.toward ? (f.eta_s != null ? ` · heading to the line, ~${f.eta_s} s at this pace` : " · heading to the line")
    : " · moving away from the line";
  return (
    <p className={clsx("mt-1 text-[11px]", f.level === "behind" ? "text-down" : f.level === "high" ? "text-warn" : "text-muted")}
       title="Chance the call's side is behind the price to beat at some point before the close: 2 × (1 − confidence), the chance of touching the line for a random walk. Checked against the recording (Edge research, dips mode, flip check).">
      <span className={clsx("tag mr-1.5 justify-center", f.level === "behind" ? "border-down/35" : f.level === "high" ? "border-warn/35" : "border-line2")}>
        <Fit widest={["BEHIND NOW", "FLIP RISK"]} align="center">{badge}</Fit>
      </span>
      {f.level === "behind" ? `${f.side} is behind the price to beat now` : `Flip chance ${pct(f.chance, 0)} before the close`}{heading}
    </p>
  );
}

/** A settled call's mark in the feed, on today's tally's rule: any flip is not a win (D42). */
export function feedMark(s: { result?: string | null; flipped?: boolean; reversed?: boolean }): "win" | "loss" | "flipped" | "void" {
  if (s.result === "VOID" || !s.result) return "void";
  if (s.flipped || s.reversed) return "flipped";
  return s.result === "WIN" ? "win" : "loss";
}

/** One line under the card: how the previous window of this coin and length ended. */
export function LastWindow({ p }: { p: GridRow["previous"] }) {
  if (!p) return null;
  const called = p.side && p.call !== "WATCHING" && p.call !== "UNDECIDED" && p.call !== "LEAN";
  const verdict = p.result ? resultLabel(p.result, p.reversed ? "the first side" : null, p.side) : null;
  return (
    <p className="mt-1 truncate border-t border-line pt-1.5 text-[11px] text-muted" title={verdict?.title || undefined}>
      Last window ({clock(p.window_end_ms, false)}):{" "}
      <Fit widest={["▼ DOWN", "no call"]}>{called ? <span className={p.side === "UP" ? "text-up" : "text-down"}>{p.side === "UP" ? "▲" : "▼"} {p.side}</span> : "no call"}</Fit>
      {p.result == null ? <span> · settling…</span> : called && verdict ? (
        <span className={clsx("font-semibold", p.result === "WIN" ? "text-up" : p.result === "LOSS" ? "text-down" : "")}> · {verdict.text}</span>
      ) : p.outcome ? <span> · went {p.outcome}</span> : null}
    </p>
  );
}

function FeedTable({ feeds }: { feeds: Feeds | null }) {
  if (!feeds) return <Spinner />;
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[520px]">
        <thead><tr><th className="th">Feed</th><th className="th">Status</th><th className="th text-right">Age</th><th className="th text-right">Latency</th><th className="th text-right">Expected every</th></tr></thead>
        <tbody>
          {feeds.feeds.map((f) => (
            <tr key={f.feed} className="border-t border-line">
              <td className="td">{f.feed}{f.required && <span className="ml-1 text-[10px] text-muted">required</span>}</td>
              <td className={clsx("td font-medium", f.status === "ok" ? "text-up" : f.required ? "text-down" : "text-warn")}>{f.status}</td>
              <td className="td num text-right">{f.age_ms == null ? "—" : `${(f.age_ms / 1000).toFixed(1)} s`}</td>
              <td className="td num text-right">{f.latency_ms == null ? "—" : `${Math.round(f.latency_ms)} ms`}</td>
              <td className="td num text-right">{f.expected_interval_ms ? `${f.expected_interval_ms} ms` : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-2 text-xs text-muted">
        Clock drift {feeds.clock_drift_ms == null ? "unknown" : `${feeds.clock_drift_ms.toFixed(0)} ms`} · venue API errors (60 s) {feeds.api_errors_60s ?? 0} · venue stream {feeds.ws_mode ?? "—"}.
        A required feed later than its cadence + 500 ms halts trading on the markets it affects.
      </p>
    </div>
  );
}

export default function GridPage() {
  const { can } = useAuth();
  const grid = useLive<Grid>("grid", "grid", "/api/live/grid");
  const feeds = useLive<Feeds>("feeds", "feeds", "/api/live/feeds");
  const now = useNow(250);
  const [params, setParams] = useSearchParams();
  const asset = params.get("asset") ?? "all";
  const horizon = params.get("h") ?? "all";
  const [signals, setSignals] = useState<(SignalMsg & { at: number })[]>([]);
  const tally = useTodayTally();
  useEffect(() => {
    let alive = true;
    // first paint: the Engine's kept feed, so the list is never empty after a reload (D37)
    get<{ items: SignalMsg[] }>("/api/live/signals").then((d) => {
      if (!alive) return;
      setSignals((s) => {
        const seen = new Set(s.map((x) => `${x.slug}|${x.state}|${x.at}`));
        const kept = (d.items ?? []).map((x) => ({ ...x, at: x.at ?? Date.now() })).filter((x) => !seen.has(`${x.slug}|${x.state}|${x.at}`));
        return [...s, ...kept].sort((a, b) => b.at - a.at).slice(0, 40);
      });
    }).catch(() => undefined);
    live.subscribe(["signal"]);
    const off = live.on("signal", (d: SignalMsg) => setSignals((s) => [{ ...d, at: d.at ?? Date.now() }, ...s].slice(0, 40)));
    return () => { alive = false; off(); };
  }, []);
  const rows = useMemo(() => (grid?.markets ?? []).filter((r) => (asset === "all" || r.asset === asset) && (horizon === "all" || r.horizon === horizon)), [grid, asset, horizon]);
  const assets = useMemo(() => [...new Set((grid?.markets ?? []).map((r) => r.asset))], [grid]);
  const horizons = useMemo(() => [...new Set((grid?.markets ?? []).map((r) => r.horizon))], [grid]);
  const set = (k: string, v: string) => { const p = new URLSearchParams(params); if (v === "all") p.delete(k); else p.set(k, v); setParams(p, { replace: true }); };

  return (
    <div className="space-y-4">
      {params.get("welcome") && (
        <div className="card border-info/50 text-sm">
          <strong>Welcome to PolyCracker.</strong> Each card is one live Polymarket US Up/Down market. The badge is the model's call; LOCKED means it reached its strictest bar (≥97% and ≥3σ). Calls can still lose — see Performance for honest results with sample sizes.
        </div>
      )}
      <PageHeader index="01" label="Live" title="Live markets" sub="Every crypto Up/Down window, called as it happens."
        actions={<>
          <select aria-label="Coin" className="input w-auto rounded-full py-1.5 font-mono text-[11px] uppercase tracking-[0.06em]" value={asset} onChange={(e) => set("asset", e.target.value)}>
            <option value="all">All coins</option>
            {assets.map((a) => <option key={a} value={a}>{a.toUpperCase()}</option>)}
          </select>
          <select aria-label="Window" className="input w-auto rounded-full py-1.5 font-mono text-[11px] uppercase tracking-[0.06em]" value={horizon} onChange={(e) => set("h", e.target.value)}>
            <option value="all">All windows</option>
            {horizons.map((h) => <option key={h} value={h}>{HORIZON_LABEL[h] ?? h}</option>)}
          </select>
        </>} />
      <TodayTally t={tally} assets={assets} horizons={horizons} />
      {grid?.delayed_s ? <div className="rounded-lg border border-warn/40 bg-warn/10 p-2 text-xs text-warn">Free plan: this view is {grid.delayed_s} s behind real time. <Link className="underline" to="/plans">See plans</Link>.</div> : null}
      {!grid ? <div className="flex justify-center p-10"><Spinner /></div> : rows.length === 0 ? (
        <Empty>No markets right now. The Engine loads each window from the official API a few minutes before it opens.</Empty>
      ) : (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 [&>*]:min-w-0">
          {/* keyed by coin and window length: the card stays put and rolls to the next window (D37) */}
          {rows.map((r) => <MarketCard key={`${r.asset}-${r.horizon}`} r={r} now={now} ts={grid.ts} admin={can("admin")} th={grid.thresholds} />)}
        </div>
      )}
      <div className="grid gap-4 lg:grid-cols-3 [&>*]:min-w-0">
        <Card title="Signal changes" className="lg:col-span-1">
          {signals.length === 0 ? <p className="text-xs text-muted">Calls, flips, locks and results appear here as they happen.</p> : (
            <ul className="space-y-2 text-xs">
              {signals.map((s, i) => (
                <li key={`${s.slug}-${s.at}-${i}`} className={clsx("flex items-center gap-2", s.state === "RESOLVED" && s.result && "border-l-2 pl-1.5",
                    s.state === "RESOLVED" && s.result && (feedMark(s) === "win" ? "border-up" : feedMark(s) === "flipped" ? "border-warn" : feedMark(s) === "loss" ? "border-down" : "border-line"))}>
                  <span className="num text-[11px] text-faint">{clock(s.at)}</span>
                  <Link className="font-mono text-[11px] uppercase tracking-[0.04em]" to={`/market/${s.slug}`}>{s.asset} {s.horizon}</Link>
                  <StateBadge state={s.state} side={s.side} />
                  {s.state === "RESOLVED" && s.result ? (
                    <span className={clsx("font-semibold", { win: "text-up", flipped: "text-warn", loss: "text-down", void: "text-muted" }[feedMark(s)])}
                      title={feedMark(s) === "flipped" ? `The call flipped (first side ${s.first_side ?? "?"}): counted wrong in today's tally.` : resultLabel(s.result, s.reversed ? "the first side" : null, s.side).title || undefined}>
                      {{ win: "✓ right", flipped: "↺ flipped", loss: "✕ wrong", void: "void" }[feedMark(s)]}
                    </span>
                  ) : <span className="num text-muted">{pct(s.confidence)}</span>}
                </li>
              ))}
            </ul>
          )}
        </Card>
        <Card title={<span id="feeds">Data feeds</span>} className="lg:col-span-2"><FeedTable feeds={feeds} /></Card>
      </div>
    </div>
  );
}
