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
  good: "border-up/50 bg-up/10 text-up",
  ok: "border-warn/50 bg-warn/10 text-warn",
  bad: "border-down/50 bg-down/10 text-down",
  none: "border-line bg-panel2 text-muted",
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

/** Today's signal calls: one simple record per coin and timeframe — right / called and the % (D53). */
export function TodayTally({ t }: { t: Tally | null; open?: number }) {
  if (!t) return null;
  const recs = t.markets ?? [];
  const hs = H_ORDER.filter((h) => recs.some((r) => r.horizon === h)).concat([...new Set(recs.map((r) => r.horizon))].filter((h) => !H_ORDER.includes(h)));
  const as = A_ORDER.filter((a) => recs.some((r) => r.asset === a)).concat([...new Set(recs.map((r) => r.asset))].filter((a) => !A_ORDER.includes(a)));
  const cell = (a: string, h: string) => recs.find((r) => r.asset === a && r.horizon === h);
  return (
    <div className="card" aria-label="Today's signal calls">
      <div className="mb-1 flex items-baseline justify-between gap-2">
        <span className="whitespace-nowrap text-[11px] uppercase text-muted">Today's calls</span>
        <span className="truncate text-[10px] text-muted" title={t.rule}>since 12 am · a flip counts as wrong</span>
      </div>
      {recs.length === 0 ? <p className="text-xs text-muted">No called signal has settled yet today.</p> : (
        <table className="num w-full text-xs">
          <thead><tr><th className="py-0.5 text-left font-normal text-muted" />{hs.map((h) => <th key={h} className="py-0.5 text-center font-normal text-muted">{HORIZON_LABEL[h] ?? h}</th>)}</tr></thead>
          <tbody>
            {as.map((a) => (
              <tr key={a}>
                <td className="py-0.5 pr-2 font-semibold uppercase">{a}</td>
                {hs.map((h) => {
                  const c = cell(a, h);
                  return (
                    <td key={h} className="px-0.5 py-0.5 text-center">
                      {c ? <span className={clsx("inline-block rounded border px-1.5", TONE[rateTone(c.accuracy, c.n)])} title={c.flipped ? `${c.flipped} flipped (counted wrong)` : undefined}>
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
