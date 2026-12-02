import clsx from "clsx";
import { useEffect, useState } from "react";
import { get } from "../lib/api";
import { pct } from "../lib/format";
import { HORIZON_LABEL } from "../lib/types";
import { live } from "../lib/ws";

export type TallyCall = {
  slug: string; asset: string; horizon: string; window_end: string; side: "UP" | "DOWN"; conf: number | null;
  outcome: "UP" | "DOWN"; flipped: boolean; win: boolean;
};
type Count = { n: number; right: number; accuracy: number | null; ci: number[] | null; flipped: number };
export type Tally = Count & { horizons: (Count & { horizon: string })[]; markets?: (Count & { asset: string; horizon: string })[];
  calls: TallyCall[]; day: string; tz: string; rule: string };

/** Green from 75% right, amber from 60%, red below (with fewer than 10 calls: neutral). */
export function rateTone(acc: number | null, n: number): "good" | "ok" | "bad" | "none" {
  if (acc == null || n < 10) return "none";
  return acc >= 0.75 ? "good" : acc >= 0.6 ? "ok" : "bad";
}

const TONE = {
  good: "border-up/30 bg-up/[0.05] text-up",
  ok: "border-warn/30 bg-warn/[0.05] text-warn",
  bad: "border-down/30 bg-down/[0.05] text-down",
  none: "border-line2 text-muted",
};

function viewerZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "America/Indiana/Indianapolis";
  } catch {
    return "America/Indiana/Indianapolis";
  }
}

/** Fetches today's tally and refreshes it every 30 s and whenever a window settles. */
export function useTodayTally(): Tally | null {
  const [t, setT] = useState<Tally | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => get<Tally>(`/api/calls/today?tz=${encodeURIComponent(viewerZone())}`).then((d) => alive && setT(d)).catch(() => {});
    load();
    const iv = setInterval(load, 30_000);
    const off = live.on("signal", (d: { state?: string }) => { if (d?.state === "RESOLVED") setTimeout(load, 2_000); });
    return () => { alive = false; clearInterval(iv); off(); };
  }, []);
  return t;
}

const H_ORDER = ["5m", "15m", "1h", "4h", "1d"];
const A_ORDER = ["btc", "eth", "sol", "xrp"];

const ordered = (want: string[], order: string[]) =>
  order.filter((x) => want.includes(x)).concat([...new Set(want)].filter((x) => !order.includes(x)));

/** Today's signal calls: one simple record per coin and timeframe — right / called and the % (D53).
 *  Given the coins and timeframes on screen, every row and column is there from the first paint (a dash
 *  until something settles), so the box never grows and pushes the cards below it down (mobile jitter). */
export function TodayTally({ t, assets = [], horizons = [] }: { t: Tally | null; open?: number; assets?: string[]; horizons?: string[] }) {
  const recs = t?.markets ?? [];
  if (!t && assets.length === 0) return null;
  const hs = ordered([...horizons, ...recs.map((r) => r.horizon)], H_ORDER);
  const as = ordered([...assets, ...recs.map((r) => r.asset)], A_ORDER);
  const cell = (a: string, h: string) => recs.find((r) => r.asset === a && r.horizon === h);
  return (
    <div className="card" aria-label="Today's signal calls">
      <div className="mb-1 flex items-baseline justify-between gap-2">
        <span className="eyebrow flex items-center gap-2 whitespace-nowrap"><span aria-hidden className="h-1 w-1 rounded-full bg-fg/70" />Today's calls</span>
        <span className="caption truncate" title={t?.rule}>since 12 am · a flip counts as wrong</span>
      </div>
      {as.length === 0 || hs.length === 0 ? <p className="text-xs text-muted">No called signal has settled yet today.</p> : (
        <table className="num mt-1 w-full text-xs">
          <thead><tr><th className="py-1 text-left" />{hs.map((h) => <th key={h} className="py-1 text-center font-mono text-[10px] font-normal uppercase tracking-[0.08em] text-muted">{HORIZON_LABEL[h] ?? h}</th>)}</tr></thead>
          <tbody>
            {as.map((a) => (
              <tr key={a}>
                <td className="border-t border-line py-1.5 pr-2 font-sans text-[13px] font-medium uppercase">{a}</td>
                {hs.map((h) => {
                  const c = cell(a, h);
                  return (
                    <td key={h} className="border-t border-line px-0.5 py-1.5 text-center">
                      {c ? <span className={clsx("inline-block min-w-[12.5ch] rounded-full border px-2 py-[2px] text-[11px]", TONE[rateTone(c.accuracy, c.n)])} title={c.flipped ? `${c.flipped} flipped (counted wrong)` : undefined}>
                        {c.right}/{c.n} · {c.accuracy == null ? "—" : pct(c.accuracy, 0)}
                      </span> : <span className="text-muted">—</span>}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
