import clsx from "clsx";
import { useEffect, useState } from "react";
import { get } from "../lib/api";
import { ci, clock, pct } from "../lib/format";
import { HORIZON_LABEL } from "../lib/types";
import { live } from "../lib/ws";

export type TallyCall = {
  slug: string; asset: string; horizon: string; window_end: string; side: "UP" | "DOWN"; conf: number | null;
  outcome: "UP" | "DOWN"; flipped: boolean; win: boolean;
};
type Count = { n: number; right: number; accuracy: number | null; ci: number[] | null; flipped: number };
export type Tally = Count & { horizons: (Count & { horizon: string })[]; calls: TallyCall[]; day: string; tz: string; rule: string };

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

/** Today's signal calls: right / called, the share, by window, and one mark per call (D42). */
export function TodayTally({ t, open = 0 }: { t: Tally | null; open?: number }) {
  if (!t) return null;
  const tone = rateTone(t.accuracy, t.n);
  const wrong = t.n - t.right;
  const flippedWrong = t.flipped;
  return (
    <div className={clsx("card", tone !== "none" && TONE[tone].split(" ")[0])} aria-label="Today's signal calls">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div>
          <div className="text-[11px] uppercase text-muted" title={t.rule}>Today's calls · since 12:00 am</div>
          <div className="num flex items-baseline gap-2">
            <span className="text-2xl font-bold">{t.right}/{t.n}</span>
            <span className={clsx("rounded border px-2 py-0.5 text-lg font-semibold", TONE[tone])}>{t.accuracy == null ? "—" : pct(t.accuracy, 0)}</span>
            <span className="text-xs text-muted">right{t.ci ? ` · 95% range ${ci(t.ci)}` : ""}</span>
          </div>
        </div>
        <div className="flex flex-wrap gap-1.5 text-xs">
          {t.horizons.map((h) => (
            <span key={h.horizon} className={clsx("num rounded border px-1.5 py-0.5", TONE[rateTone(h.accuracy, h.n)])}>
              {HORIZON_LABEL[h.horizon] ?? h.horizon} {h.right}/{h.n} · {h.accuracy == null ? "—" : pct(h.accuracy, 0)}
            </span>
          ))}
        </div>
        <div className="ml-auto h-8 text-right text-xs leading-4 text-muted">
          <div className={clsx(flippedWrong === 0 && "invisible")}><span className="text-warn">↺ {flippedWrong} flipped</span> (counted wrong)</div>
          <div className={clsx(open === 0 && "invisible")}>{open} call{open === 1 ? "" : "s"} still open</div>
        </div>
      </div>
      {(
        <div className="mt-2 flex h-2 overflow-hidden rounded bg-panel2" title={`${t.right} right · ${wrong - flippedWrong} wrong · ${flippedWrong} flipped`}>
          <div className="bg-up/70" style={{ width: `${(t.right / t.n) * 100}%` }} />
          <div className="bg-down/70" style={{ width: `${((wrong - flippedWrong) / t.n) * 100}%` }} />
          <div className="bg-warn/70" style={{ width: `${(flippedWrong / t.n) * 100}%` }} />
        </div>
      )}
      {t.calls.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-0.5" aria-label="Each call today, oldest first">
          {t.calls.map((c) => (
            <span key={c.slug} title={`${c.asset.toUpperCase()} ${HORIZON_LABEL[c.horizon] ?? c.horizon} · ended ${clock(c.window_end, false)} · called ${c.side}${c.flipped ? ", then flipped" : ""} · went ${c.outcome}`}
                  className={clsx("flex h-3.5 w-3.5 items-center justify-center rounded-sm text-[9px] font-bold text-black/80",
                                  c.win ? "bg-up" : c.flipped ? "bg-warn" : "bg-down")}>
              {c.win ? "✓" : c.flipped ? "↺" : "✕"}
            </span>
          ))}
        </div>
      )}
      {t.n === 0 && <p className="mt-1 text-xs text-muted">No called signal has settled yet today.</p>}
    </div>
  );
}
