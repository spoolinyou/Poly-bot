import { useMemo } from "react";
import type { CallMark } from "../lib/calls";
import { callLabel } from "../lib/calls";
import { color, ToggleChart, type Mark, type Pt , type ChartItem } from "./Chart";

export type Quote = [number, number | null, number | null];   // ms, best bid, best ask of the Up book

/** Cost of buying a side at a moment: Up = the ask; Down = 1 − the bid. Null when that side had no quote. */
export function buyPrice(book: Quote[], tMs: number, side: string | null): number | null {
  if (!side) return null;
  let q: Quote | null = null;
  for (const row of book) { if (row[0] <= tMs) q = row; else break; }
  if (!q) return null;
  if (side === "UP") return q[2];
  return q[1] == null ? null : 1 - q[1];
}

/** What each side cost (1¢–99¢) through the whole window, with every call marked at the price it could have been bought for. */
export function SidePrices({ book, calls, outcome, range, height = 240, storageKey = "side-prices" }: {
  book: Quote[]; calls: CallMark[]; outcome: string | null; range?: [number, number]; height?: number; storageKey?: string;
}) {
  const lines = useMemo(() => [
    { id: "up", label: "Buy UP", color: color.up(), data: book.filter((q) => q[2] != null).map((q) => [q[0], (q[2] as number) * 100] as Pt) },
    { id: "down", label: "Buy DOWN", color: color.down(), data: book.filter((q) => q[1] != null).map((q) => [q[0], (1 - (q[1] as number)) * 100] as Pt) },
  ], [book]);
  const marks: Mark[] = useMemo(() => calls.filter((c) => c.call !== "LEAN").map((c) => {
    const p = buyPrice(book, Date.parse(c.ts), c.side);
    const right = outcome && c.side ? c.side === outcome : null;
    return {
      t: Date.parse(c.ts),
      text: `${callLabel(c.call)} ${c.side ?? ""}${p == null ? "" : ` @ ${(p * 100).toFixed(0)}¢`}${right == null ? "" : right ? " ✓" : " ✗"}`,
      color: right == null ? color.info() : right ? color.up() : color.down(),
      shape: c.side === "UP" ? "arrowUp" : "arrowDown", position: c.side === "DOWN" ? "aboveBar" : "belowBar",
    } as Mark;
  }), [book, calls, outcome]);
  const items = useMemo<ChartItem[]>(() => [
    { id: "up", label: "Buy UP", color: color.up(), kind: "line", line: lines[0] },
    { id: "down", label: "Buy DOWN", color: color.down(), kind: "line", line: lines[1] },
    { id: "even", label: "50¢", color: color.muted(), kind: "ref", price: 50, on: false },
    { id: "calls", label: "Calls", color: color.info(), kind: "marks", marks },
    { id: "labels", label: "Labels", color: color.muted(), kind: "labels" },
  ], [lines, marks]);
  if (lines[0].data.length < 2 && lines[1].data.length < 2) return <p className="text-xs text-muted">No order-book prices were recorded for this market.</p>;
  return <ToggleChart storageKey={storageKey} label="Price to buy each side" items={items} range={range} height={height} fixed={[0, 100]} unit="¢" />;
}
