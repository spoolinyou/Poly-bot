import { color, type Mark } from "../components/Chart";
import { STATE_STYLE } from "./states";

export type SignalEvent = { ts: string; state: string; side: string | null; confidence: number | null; reason: string; call?: string | null; market_price?: number | null };
export type CallMark = { ts: string; call: string; side: string | null; confidence: number | null; price: number | null; paused: boolean; why: string };

const CALLS = ["LEAN", "CALLED", "NO_TRADE_NO_EDGE", "LOCKED", "FLIPPED", "LOCKED_AT_RISK"];
export const callLabel = (c: string) => (c === "NO_TRADE_NO_EDGE" ? "CALLED (no edge)" : STATE_STYLE[c]?.label ?? c);

/** Every lean and call of a window in order, including calls made while trading was paused;
 *  a repeat of the same call on the same side is listed once. */
export function callsOf(signals: SignalEvent[]): CallMark[] {
  const out: CallMark[] = [];
  for (const s of signals) {
    const paused = s.state === "NO_TRADE_RISK";
    const call = paused ? s.call ?? "" : s.state;
    if (!CALLS.includes(call)) continue;
    const last = out[out.length - 1];
    if (last && last.call === call && last.side === s.side) continue;
    out.push({ ts: s.ts, call, side: s.side, confidence: s.confidence, price: s.market_price ?? null, paused, why: s.reason });
  }
  return out;
}

export function callMarks(calls: CallMark[]): Mark[] {
  return calls.map((s) => ({
    t: Date.parse(s.ts),
    text: `${callLabel(s.call)}${s.confidence != null ? ` ${(s.confidence * 100).toFixed(0)}%` : ""}${s.paused ? " ⏸" : ""}`,
    color: s.call === "LOCKED" ? color.lock() : s.call === "FLIPPED" || s.call === "LOCKED_AT_RISK" ? color.warn() : s.call === "LEAN" ? color.muted() : color.info(),
    shape: s.call === "LEAN" ? "circle" : s.side === "UP" ? "arrowUp" : s.side === "DOWN" ? "arrowDown" : "circle",
    position: s.side === "DOWN" ? "aboveBar" : "belowBar",
  }));
}
