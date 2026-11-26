import clsx from "clsx";
import type { GridRow, GaugeThresholds } from "../lib/types";

/** Defaults mirror backend config_schema.Thresholds; the live grid payload overrides them. */
export const DEFAULT_THRESHOLDS: GaugeThresholds = { lean: 0.55, called: 0.75, locked_confidence: 0.97, locked_sigma: 3 };

/** Confidence in the leading side (0.5–1). Uses the signal's confidence, else |P(Up) − 0.5| + 0.5. */
export function sideConfidence(r: Pick<GridRow, "confidence" | "p_up">): number | null {
  if (r.confidence != null) return r.confidence;
  if (r.p_up != null) return Math.max(r.p_up, 1 - r.p_up);
  return null;
}

/** Distance from the price to beat in σ, measured in the direction of the call (+ = toward winning). */
export function sideSigma(r: Pick<GridRow, "z" | "side" | "p_up">): number | null {
  if (r.z == null) return null;
  const side = r.side ?? (r.p_up != null ? (r.p_up >= 0.5 ? "UP" : "DOWN") : null);
  return side === "DOWN" ? -r.z : r.z;
}

/**
 * Where a market sits on the road from no call to LOCKED, 0–1.
 * 0–15% up to LEAN, 15–45% LEAN → CALLED, 45–100% CALLED → LOCKED. LOCKED needs both the
 * confidence and the σ distance, so the call-to-lock leg advances by the weaker of the two.
 */
export function lockProgress(conf: number | null, sigma: number | null, state: string, th: GaugeThresholds): number {
  if (state === "LOCKED" || state === "LOCKED_AT_RISK") return 1;
  if (conf == null) return 0;
  const seg = (x: number, a: number, b: number) => Math.min(1, Math.max(0, (x - a) / (b - a)));
  if (conf < th.lean) return 0.15 * seg(conf, 0.5, th.lean);
  if (conf < th.called) return 0.15 + 0.3 * seg(conf, th.lean, th.called);
  const c = seg(conf, th.called, th.locked_confidence);
  const s = sigma == null ? 0 : Math.min(1, Math.max(0, sigma / th.locked_sigma));
  return 0.45 + 0.55 * Math.min(c, s);
}

const TONE: Record<string, string> = {
  LOCKED: "var(--color-lock)", LOCKED_AT_RISK: "var(--color-warn)", CALLED: "var(--color-info)",
  LEAN: "var(--color-info)", FLIPPED: "var(--color-warn)", HALTED: "var(--color-down)", NO_TRADE_RISK: "var(--color-warn)",
};
export const stateColor = (state: string) => TONE[state] ?? "var(--color-muted)";

/** Semicircle confidence dial from 50% (no idea) to 100%, with the CALLED and LOCKED marks. */
export function ConfidenceGauge({ conf, state, th = DEFAULT_THRESHOLDS, size = 120, label = true }: {
  conf: number | null; state: string; th?: GaugeThresholds; size?: number; label?: boolean;
}) {
  const w = size, h = size * (label ? 0.72 : 0.56), r = size * 0.42, cx = w / 2, cy = size * 0.5, sw = Math.max(4, size * 0.07);
  const frac = conf == null ? 0 : Math.min(1, Math.max(0, (conf - 0.5) / 0.5));
  const pt = (f: number, rr = r) => [cx - rr * Math.cos(Math.PI * f), cy - rr * Math.sin(Math.PI * f)] as const;
  const arc = (f0: number, f1: number) => {
    const [x0, y0] = pt(f0); const [x1, y1] = pt(f1);
    return `M ${x0} ${y0} A ${r} ${r} 0 0 1 ${x1} ${y1}`;   // a semicircle never needs the large arc
  };
  const fC = (th.called - 0.5) / 0.5, fL = (th.locked_confidence - 0.5) / 0.5;
  const color = stateColor(state);
  return (
    <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} role="meter" aria-label="Confidence"
      aria-valuemin={50} aria-valuemax={100} aria-valuenow={conf == null ? undefined : Math.round(conf * 100)} className="block">
      <path d={arc(0, 1)} fill="none" stroke="var(--color-panel2)" strokeWidth={sw} strokeLinecap="round" />
      <path d={arc(fC, fL)} fill="none" stroke="var(--color-info)" strokeOpacity={0.18} strokeWidth={sw} />
      <path d={arc(fL, 1)} fill="none" stroke="var(--color-lock)" strokeOpacity={0.25} strokeWidth={sw} />
      {frac > 0.001 && (
        <path d={arc(0, frac)} fill="none" stroke={color} strokeWidth={sw} strokeLinecap="round"
          style={{ transition: "d 400ms ease, stroke 300ms ease" }} />
      )}
      {[fC, fL].map((f) => { const [x0, y0] = pt(f, r - sw); const [x1, y1] = pt(f, r + sw); return <line key={f} x1={x0} y1={y0} x2={x1} y2={y1} stroke="var(--color-muted)" strokeWidth={1.5} />; })}
      <g style={{ transform: `rotate(${frac * 180}deg)`, transformOrigin: `${cx}px ${cy}px`, transition: "transform 400ms cubic-bezier(.3,1.4,.6,1)" }}>
        <line x1={cx} y1={cy} x2={cx - r + sw} y2={cy} stroke="var(--color-fg)" strokeWidth={2} strokeLinecap="round" />
      </g>
      <circle cx={cx} cy={cy} r={3} fill="var(--color-fg)" />
      {label && (
        <text x={cx} y={cy + size * 0.19} textAnchor="middle" className="num" fontSize={size * 0.15} fontWeight={600} fill={color}>
          {conf == null ? "—" : `${(conf * 100).toFixed(0)}%`}
        </text>
      )}
    </svg>
  );
}

/**
 * Horizontal track: no call → LEAN → CALLED → LOCKED, with a live marker for where the market
 * is now and a tick where the first CALL happened.
 */
export function LockTrack({ progress, callAt, state, conf, sigma, th = DEFAULT_THRESHOLDS, compact = false }: {
  progress: number; callAt: number | null; state: string; conf: number | null; sigma: number | null;
  th?: GaugeThresholds; compact?: boolean;
}) {
  const color = stateColor(state);
  const locked = progress >= 1;
  return (
    <div className="w-full" role="meter" aria-label="Progress to LOCKED" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(progress * 100)}>
      <div className="relative h-2.5 rounded-full bg-panel2">
        <div className="absolute inset-y-0 left-[15%] w-px bg-line" />
        <div className="absolute inset-y-0 left-[45%] w-px bg-muted/60" />
        <div className={clsx("absolute inset-y-0 left-0 rounded-full", locked && "animate-pulse")}
          style={{ width: `${progress * 100}%`, background: color, transition: "width 400ms ease, background 300ms ease" }} />
        {callAt != null && (
          <div className="absolute -top-1 h-4.5 w-0.5 rounded bg-fg/80" style={{ left: `${callAt * 100}%` }} title="Where this window\u2019s first CALL was made" />
        )}
        <div className="absolute top-1/2 h-3.5 w-3.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-ink"
          style={{ left: `${progress * 100}%`, background: color, transition: "left 400ms ease" }} />
      </div>
      {!compact && (
        <div className="mt-1 flex justify-between text-[10px] text-muted">
          <span>none</span><span className="ml-[6%]">lean</span><span className="ml-[10%]">called</span><span className={clsx(locked && "font-semibold text-lock")}>locked</span>
        </div>
      )}
      {!compact && !locked && (
        <div className="num mt-0.5 text-[10px] text-muted">
          to lock: {conf == null ? "—" : `${(conf * 100).toFixed(0)}%`}/{(th.locked_confidence * 100).toFixed(0)}% · {sigma == null ? "—" : `${sigma.toFixed(1)}σ`}/{th.locked_sigma}σ
        </div>
      )}
    </div>
  );
}

/** Where on the lock track the window's first call sat, from the Engine's call ledger (D28).
 *  The ledger keeps confidence, not σ distance, so the tick is placed by confidence alone. */
export function firstCallProgress(r: Pick<GridRow, "first_call">, th: GaugeThresholds): number | null {
  const fc = r.first_call;
  if (!fc || fc.conf == null || fc.type === "lean") return null;
  if (fc.type === "locked") return 1;
  return Math.min(lockProgress(fc.conf, th.locked_sigma, "CALLED", th), 1);
}

/** Fallback when the Engine hasn't sent a first call: what this browser saw first. */
const firstCall = new Map<string, number>();
export function rememberCall(slug: string, state: string, progress: number): number | null {
  if (!firstCall.has(slug) && ["CALLED", "LOCKED", "LOCKED_AT_RISK"].includes(state)) firstCall.set(slug, Math.min(progress, 1));
  return firstCall.get(slug) ?? null;
}

/** Both gauges for one market row. */
export function MarketGauges({ r, th, size = 110, compact = false }: { r: GridRow; th?: GaugeThresholds; size?: number; compact?: boolean }) {
  const t = th ?? DEFAULT_THRESHOLDS;
  const conf = sideConfidence(r);
  const sigma = sideSigma(r);
  const prog = lockProgress(conf, sigma, r.state, t);
  const callAt = firstCallProgress(r, t) ?? rememberCall(r.slug, r.state, prog);
  return (
    <div className="flex items-center gap-3">
      <ConfidenceGauge conf={conf} state={r.state} th={t} size={size} />
      <div className="min-w-0 flex-1"><LockTrack progress={prog} callAt={callAt} state={r.state} conf={conf} sigma={sigma} th={t} compact={compact} /></div>
    </div>
  );
}
