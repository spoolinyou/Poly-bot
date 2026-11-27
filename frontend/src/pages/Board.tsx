import clsx from "clsx";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ConfidenceGauge, DEFAULT_THRESHOLDS, firstCallProgress, LockTrack, MarketGauges, lockProgress, rememberCall, sideConfidence, sideSigma } from "../components/Gauges";
import { Empty, StateBadge, Spinner, TitleBlock } from "../components/ui";
import { get, put } from "../lib/api";
import { useAuth } from "../lib/auth";
import { cents, countdown, num, pct } from "../lib/format";
import { useLive, useNow } from "../lib/hooks";
import { HORIZON_LABEL, type GaugeThresholds, type Grid, type GridRow } from "../lib/types";
import { distance } from "./Grid";
import { GRAPH_KINDS, MAX_GRAPHS, TileGraph, type GraphKind } from "../components/TileGraphs";

/* ── layout model (pure, tested) ──────────────────────────────────────────── */
export type Tile = { id: string; asset: string; horizon: string; w: number; h: number; graphs?: GraphKind[] };
export type BoardLayout = { cols: number; rows: number; tiles: Tile[] };
export type Density = "full" | "compact" | "mini";

export const MAX_COLS = 6;
export const MAX_ROWS = 8;
const KEY = "ticklock.board.v1";
const ASSETS = ["btc", "eth", "sol", "xrp"];
const HORIZONS = ["5m", "15m", "1h", "4h", "1d"];

let seq = 0;
const newId = () => `t${Date.now().toString(36)}${(seq++).toString(36)}`;

export const DEFAULT_LAYOUT: BoardLayout = {
  cols: 3, rows: 2,
  tiles: [
    { id: "a", asset: "btc", horizon: "5m", w: 1, h: 1 },
    { id: "b", asset: "eth", horizon: "15m", w: 1, h: 1 },
    { id: "c", asset: "sol", horizon: "15m", w: 1, h: 1 },
    { id: "d", asset: "btc", horizon: "1h", w: 1, h: 1 },
    { id: "e", asset: "eth", horizon: "5m", w: 1, h: 1 },
    { id: "f", asset: "xrp", horizon: "15m", w: 1, h: 1 },
  ],
};

const clamp = (x: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, Math.round(x)));

/** Keep every number in range and every tile inside the grid. */
export function normalize(l: BoardLayout): BoardLayout {
  const cols = clamp(l.cols, 1, MAX_COLS), rows = clamp(l.rows, 1, MAX_ROWS);
  return {
    cols, rows,
    tiles: (l.tiles ?? []).filter((t) => t && typeof t.asset === "string" && typeof t.horizon === "string").slice(0, 48)
      .map((t) => ({ id: t.id || newId(), asset: t.asset, horizon: t.horizon, w: clamp(t.w || 1, 1, cols), h: clamp(t.h || 1, 1, rows),
                     graphs: (Array.isArray(t.graphs) ? t.graphs : []).filter((g): g is GraphKind => g in GRAPH_KINDS).slice(0, MAX_GRAPHS) })),
  };
}

/** Local copy per account: instant first paint and offline fallback. The account copy wins. */
const cacheKey = (userId: number | string | null | undefined) => `${KEY}:${userId ?? "anon"}`;

export function loadLayout(userId?: number | string | null): BoardLayout {
  try {
    const raw = localStorage.getItem(cacheKey(userId)) ?? localStorage.getItem(KEY);   // KEY = pre-account copy
    if (raw) return normalize(JSON.parse(raw));
  } catch { /* storage blocked or bad JSON: fall back */ }
  return DEFAULT_LAYOUT;
}

function cacheLayout(userId: number | string | null | undefined, l: BoardLayout) {
  try { localStorage.setItem(cacheKey(userId), JSON.stringify(l)); } catch { /* private mode */ }
}

export const PREF_PATH = "/api/me/prefs/board";
type SyncState = "loading" | "saved" | "saving" | "error";

/** Keeps the board in step with the signed-in account on every device: load, debounced save, refresh on focus. */
export function useAccountLayout(userId: number | string | null | undefined) {
  const [layout, setState] = useState<BoardLayout>(() => loadLayout(userId));
  const [sync, setSync] = useState<SyncState>("loading");
  const [err, setErr] = useState<string | null>(null);
  const timer = useRef<number | null>(null);
  const dirty = useRef(false);

  const pull = useCallback(async (migrateLocal: boolean) => {
    if (dirty.current) return;                      // don't clobber an edit that hasn't saved yet
    try {
      const r = await get<{ value: BoardLayout | null }>(PREF_PATH);
      if (dirty.current) return;
      if (r.value) {
        const n = normalize(r.value);
        setState(n); cacheLayout(userId, n);
      } else if (migrateLocal) {
        const local = loadLayout(userId);           // first visit with account sync: keep what they had
        await put(PREF_PATH, local);
        setState(local);
      }
      setSync("saved"); setErr(null);
    } catch (e) {
      setSync("error"); setErr((e as Error).message);
    }
  }, [userId]);

  useEffect(() => {
    setState(loadLayout(userId));
    void pull(true);
    const onFocus = () => { if (document.visibilityState === "visible") void pull(false); };
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onFocus);
    return () => { window.removeEventListener("focus", onFocus); document.removeEventListener("visibilitychange", onFocus); };
  }, [userId, pull]);

  const save = useCallback((next: BoardLayout) => {
    const n = normalize(next);
    setState(n); cacheLayout(userId, n);
    dirty.current = true; setSync("saving");
    if (timer.current) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(async () => {
      try {
        await put(PREF_PATH, n);
        dirty.current = false; setSync("saved"); setErr(null);
      } catch (e) {
        dirty.current = false; setSync("error"); setErr((e as Error).message);
      }
    }, 600);
  }, [userId]);

  useEffect(() => () => { if (timer.current) window.clearTimeout(timer.current); }, []);
  return { layout, setLayout: save, sync, err };
}

/**
 * How much a tile shows. Fewer columns/rows (bigger tiles) → more data; more → condensed.
 * Based on the share of the board the tile covers in each direction.
 */
export function densityFor(t: Pick<Tile, "w" | "h">, cols: number, rows: number): Density {
  const across = cols / t.w;      // how many tiles of this width fit across
  const down = rows / t.h;        // … and down
  if (across <= 3 && down <= 2) return "full";
  if (across <= 4 && down <= 3) return "compact";
  return "mini";
}

/** The live window for a coin + window length: the open one ending soonest, else the next to open. */
export function pickMarket(rows: GridRow[], asset: string, horizon: string, now: number): GridRow | null {
  const mine = rows.filter((r) => r.asset === asset && r.horizon === horizon && !r.settled && r.window_end_ms > now - 5000);
  const open = mine.filter((r) => r.window_start_ms <= now).sort((a, b) => a.window_end_ms - b.window_end_ms);
  if (open.length) return open[0];
  return mine.sort((a, b) => a.window_start_ms - b.window_start_ms)[0] ?? null;
}

/* ── tiles ────────────────────────────────────────────────────────────────── */
function TileBody({ r, density, now, ts, th }: { r: GridRow; density: Density; now: number; ts: number | null; th: GaugeThresholds }) {
  const left = Math.max(0, r.seconds_left - (ts ? (now - ts) / 1000 : 0));
  const pre = now < r.window_start_ms;
  const when = pre ? `opens ${countdown((r.window_start_ms - now) / 1000)}` : `${countdown(left)} left`;
  const d = distance(r);                 // live price first; the 60 s average (what settles) beside it (D40)
  const dist = d.live ?? d.avg;
  const conf = sideConfidence(r);

  if (density === "mini") {
    const sigma = sideSigma(r);
    const prog = lockProgress(conf, sigma, r.state, th);
    return (
      <div className="flex flex-1 flex-col gap-1.5">
        <div className="flex flex-wrap items-center justify-between gap-1">
          <StateBadge state={r.state} side={r.side} />
          <span className="num whitespace-nowrap text-[11px] text-muted">{when}</span>
        </div>
        <div className="flex items-center gap-2">
          <ConfidenceGauge conf={conf} state={r.state} th={th} size={64} />
          <div className="num text-[11px] leading-tight text-muted">
            <div>P(Up) <span className="text-fg">{pct(r.p_up, 0)}</span></div>
            <div>edge <span className={clsx(r.edge != null && r.edge > 0 ? "text-up" : "text-fg")}>{cents(r.edge)}</span></div>
          </div>
        </div>
        <LockTrack progress={prog} callAt={firstCallProgress(r, th) ?? rememberCall(r.slug, r.state, prog)} state={r.state} conf={conf} sigma={sigma} th={th} compact />
      </div>
    );
  }
  const compact = density === "compact";
  return (
    <div className="flex flex-1 flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <span className="num text-xs text-muted">{when}</span>
        <StateBadge fixed state={r.state} side={r.side} />
      </div>
      <MarketGauges r={r} th={th} size={compact ? 92 : 132} compact={compact} />
      <dl className={clsx("grid grid-cols-2 gap-x-3 gap-y-1 [&>dd]:num [&>dt]:text-muted", compact ? "text-[11px]" : "text-[12px]")}>
        <dt className="text-muted" title="Live price minus the price to beat (the 60 s average that settles trails it in a move)">Distance (live)</dt>
        <dd className={clsx("text-right", dist != null && (dist >= 0 ? "text-up" : "text-down"))}>
          {dist == null ? "—" : `${dist >= 0 ? "+" : "−"}${num(Math.abs(dist))}`}{r.z != null && <span className="text-muted"> ({r.z.toFixed(1)}σ)</span>}
        </dd>
        <dt className="text-muted">Model P(Up)</dt><dd className="text-right">{pct(r.p_up)}</dd>
        <dt className="text-muted">Edge after fees</dt><dd className={clsx("text-right", r.edge != null && r.edge > 0 && "text-up")}>{cents(r.edge)}</dd>
        {!compact && <>
          <dt className="text-muted">Price to beat</dt><dd className="text-right">{r.price_to_beat ? num(r.price_to_beat) : "waiting"}</dd>
          <dt className="text-muted">Price now (live)</dt><dd className="text-right">{d.live != null ? num(r.live_value) : "—"}</dd>
          <dt className="text-muted">60 s avg (settles)</dt><dd className="text-right">{num(r.index_value)}</dd>
          <dt className="text-muted">Bid / ask</dt><dd className="text-right">{r.bid ?? "—"} / {r.ask ?? "—"}</dd>
        </>}
      </dl>
      {!compact && r.reason && <p className="line-clamp-2 text-[11px] text-muted" title={r.reason}>{r.reason}</p>}
    </div>
  );
}

function Stepper({ label, value, min, max, onChange }: { label: string; value: number; min: number; max: number; onChange: (v: number) => void }) {
  return (
    <div className="flex items-center gap-1 text-xs">
      <span className="text-muted">{label}</span>
      <button type="button" className="btn-ghost px-2 py-0.5" aria-label={`Fewer ${label.toLowerCase()}`} disabled={value <= min} onClick={() => onChange(value - 1)}>−</button>
      <span className="num w-4 text-center font-semibold">{value}</span>
      <button type="button" className="btn-ghost px-2 py-0.5" aria-label={`More ${label.toLowerCase()}`} disabled={value >= max} onClick={() => onChange(value + 1)}>+</button>
    </div>
  );
}

function TileEditor({ t, layout, index, assets, horizons, update, move, remove }: {
  t: Tile; layout: BoardLayout; index: number; assets: string[]; horizons: string[];
  update: (p: Partial<Tile>) => void; move: (d: -1 | 1) => void; remove: () => void;
}) {
  return (
    <div className="flex flex-col gap-2 text-xs">
      <div className="flex gap-1">
        <select aria-label="Coin" className="input py-1 text-xs" value={t.asset} onChange={(e) => update({ asset: e.target.value })}>
          {assets.map((a) => <option key={a} value={a}>{a.toUpperCase()}</option>)}
        </select>
        <select aria-label="Window" className="input py-1 text-xs" value={t.horizon} onChange={(e) => update({ horizon: e.target.value })}>
          {horizons.map((h) => <option key={h} value={h}>{HORIZON_LABEL[h] ?? h}</option>)}
        </select>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Stepper label="Width" value={t.w} min={1} max={layout.cols} onChange={(w) => update({ w })} />
        <Stepper label="Height" value={t.h} min={1} max={layout.rows} onChange={(h) => update({ h })} />
      </div>
      <GraphsEditor graphs={t.graphs ?? []} onChange={(graphs) => update({ graphs })} />
      <div className="flex items-center gap-1">
        <button type="button" className="btn-ghost px-2 py-0.5" aria-label="Move earlier" disabled={index === 0} onClick={() => move(-1)}>←</button>
        <button type="button" className="btn-ghost px-2 py-0.5" aria-label="Move later" disabled={index === layout.tiles.length - 1} onClick={() => move(1)}>→</button>
        <button type="button" className="btn-danger ml-auto px-2 py-0.5" onClick={remove}>Remove</button>
      </div>
    </div>
  );
}

/** The graphs on one tile: how many (up to 4) and which type each is. */
export function GraphsEditor({ graphs, onChange }: { graphs: GraphKind[]; onChange: (g: GraphKind[]) => void }) {
  const kinds = Object.keys(GRAPH_KINDS) as GraphKind[];
  return (
    <div className="space-y-1" aria-label="Graphs on this tile">
      <div className="text-muted">Graphs ({graphs.length}/{MAX_GRAPHS})</div>
      {graphs.map((g, i) => (
        <div key={i} className="flex gap-1">
          <select aria-label={`Graph ${i + 1} type`} className="input py-1 text-xs" value={g}
                  onChange={(e) => onChange(graphs.map((x, j) => (j === i ? (e.target.value as GraphKind) : x)))}>
            {kinds.map((k) => <option key={k} value={k}>{GRAPH_KINDS[k]}</option>)}
          </select>
          <button type="button" className="btn-ghost px-2 py-0.5" aria-label={`Remove graph ${i + 1}`} onClick={() => onChange(graphs.filter((_, j) => j !== i))}>✕</button>
        </div>
      ))}
      {graphs.length < MAX_GRAPHS && (
        <button type="button" className="btn-ghost px-2 py-0.5" onClick={() => onChange([...graphs, kinds.find((k) => !graphs.includes(k)) ?? "price"])}>+ Add graph</button>
      )}
    </div>
  );
}

/* ── page ─────────────────────────────────────────────────────────────────── */
export default function BoardPage() {
  const grid = useLive<Grid>("grid", "grid", "/api/live/grid");
  const now = useNow(250);
  const { user } = useAuth();
  const { layout, setLayout, sync, err } = useAccountLayout(user?.id);
  const [editing, setEditing] = useState(false);
  useEffect(() => { document.title = "My board · PolyCracker"; }, []);

  const th = grid?.thresholds ?? DEFAULT_THRESHOLDS;
  const rows = grid?.markets ?? [];
  const assets = useMemo(() => [...new Set([...ASSETS, ...rows.map((r) => r.asset)])], [rows]);
  const horizons = useMemo(() => [...new Set([...HORIZONS, ...rows.map((r) => r.horizon)])], [rows]);
  const rowH = `max(${layout.rows >= 5 ? 120 : 150}px, calc((100vh - 200px) / ${layout.rows}))`;
  const cells = layout.tiles.reduce((n, t) => n + t.w * t.h, 0);
  const free = Math.max(0, layout.cols * layout.rows - cells);

  const updateTile = (i: number, p: Partial<Tile>) => setLayout({ ...layout, tiles: layout.tiles.map((t, j) => (j === i ? { ...t, ...p } : t)) });
  const moveTile = (i: number, d: -1 | 1) => {
    const tiles = [...layout.tiles]; const j = i + d;
    if (j < 0 || j >= tiles.length) return;
    [tiles[i], tiles[j]] = [tiles[j], tiles[i]];
    setLayout({ ...layout, tiles });
  };
  const addTile = () => setLayout({ ...layout, tiles: [...layout.tiles, { id: newId(), asset: "btc", horizon: "5m", w: 1, h: 1 }] });
  const preset = (c: number, r: number) => setLayout({ ...layout, cols: c, rows: r });

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-2">
        <TitleBlock index="04" label="Board" title="My board" sub="The markets and graphs you choose to watch." />
        <span role="status" className={clsx("caption self-end pb-1", sync === "error" ? "text-warn" : "text-muted")} title={err ?? undefined}>
          {sync === "loading" ? "loading your layout…" : sync === "saving" ? "saving…" : sync === "saved" ? "saved to your account" : "couldn't sync — using this device's copy"}
        </span>
        {editing && (
          <>
            <Stepper label="Columns" value={layout.cols} min={1} max={MAX_COLS} onChange={(cols) => setLayout({ ...layout, cols })} />
            <Stepper label="Rows" value={layout.rows} min={1} max={MAX_ROWS} onChange={(r) => setLayout({ ...layout, rows: r })} />
            <div className="flex gap-1" aria-label="Quick layouts">
              {[[1, 1], [2, 2], [3, 2], [3, 3], [4, 3], [6, 4]].map(([c, r]) => (
                <button key={`${c}x${r}`} type="button" className={clsx("btn-ghost px-2 py-0.5 text-xs", layout.cols === c && layout.rows === r && "border-info text-info")} onClick={() => preset(c, r)}>{c}×{r}</button>
              ))}
            </div>
            <button type="button" className="btn-ghost text-xs" onClick={() => setLayout(DEFAULT_LAYOUT)}>Reset</button>
          </>
        )}
        <button type="button" className={editing ? "btn-primary" : "btn-ghost"} onClick={() => setEditing(!editing)} aria-pressed={editing}>
          {editing ? "Done" : "Customize"}
        </button>
      </div>
      {editing && (
        <p className="text-xs text-muted">
          Pick a coin and window for each box. Tiles fill left to right, top to bottom. Fewer columns and rows give each box more room and more detail; more give a denser, at-a-glance view. Saved to your account, so it follows you to any device you sign in on.
        </p>
      )}
      {grid?.delayed_s ? <div className="rounded-lg border border-warn/40 bg-warn/10 p-2 text-xs text-warn">Free plan: this view is {grid.delayed_s} s behind real time. <Link className="underline" to="/plans">See plans</Link>.</div> : null}
      {!grid ? <div className="flex justify-center p-10"><Spinner /></div> : layout.tiles.length === 0 && !editing ? (
        <Empty>Your board is empty. Press Customize to add markets.</Empty>
      ) : (
        <div className="grid gap-3" style={{ gridTemplateColumns: `repeat(${layout.cols}, minmax(0, 1fr))`, gridAutoRows: `minmax(${rowH}, auto)`, gridAutoFlow: "row dense" }}>
          {layout.tiles.map((t, i) => {
            const r = pickMarket(rows, t.asset, t.horizon, now);
            const density = densityFor(t, layout.cols, layout.rows);
            const head = (
              <div className="mb-2 flex items-baseline justify-between gap-2">
                <span className="flex items-baseline gap-2 whitespace-nowrap">
                  <span className={clsx("font-medium uppercase leading-none tracking-[-0.02em]", density === "mini" ? "text-sm" : "text-[19px]")}>{t.asset}</span>
                  <span className="eyebrow">{HORIZON_LABEL[t.horizon] ?? t.horizon}</span>
                </span>
                {r && !r.traded && density !== "mini" && <span className="text-[10px] text-muted">watch only</span>}
              </div>
            );
            const graphs = r && (t.graphs ?? []).length > 0 && (
              <div className={clsx("mt-2 grid shrink-0 gap-2 border-t border-line pt-2", (t.graphs ?? []).length > 1 && t.w > 1 && "sm:grid-cols-2")}>
                {(t.graphs ?? []).map((g, k) => <TileGraph key={k} r={r} kind={g} height={density === "mini" ? 44 : 64} />)}
              </div>
            );
            const body = r ? <><TileBody r={r} density={density} now={now} ts={grid.ts} th={th} />{graphs}</>
              : <p className="text-xs text-muted">No open {t.asset.toUpperCase()} {HORIZON_LABEL[t.horizon] ?? t.horizon} window right now — the next one appears here automatically.</p>;
            const style = { gridColumn: `span ${t.w}`, gridRow: `span ${t.h}` };
            const cls = clsx("card flex flex-col overflow-hidden", density === "mini" && "p-2.5", r?.state === "LOCKED" && "border-lock/60", r?.state === "HALTED" && "border-down/50");
            if (editing) {
              return (
                <div key={t.id} style={style} className={clsx(cls, "border-dashed border-line2")}>
                  {head}
                  <TileEditor t={t} layout={layout} index={i} assets={assets} horizons={horizons}
                    update={(p) => updateTile(i, p)} move={(d) => moveTile(i, d)} remove={() => setLayout({ ...layout, tiles: layout.tiles.filter((_, j) => j !== i) })} />
                </div>
              );
            }
            return r ? (
              <Link key={t.id} to={`/market/${r.slug}`} style={style} className={clsx(cls, "transition hover:border-line2 hover:bg-panel")}>{head}{body}</Link>
            ) : <div key={t.id} style={style} className={cls}>{head}{body}</div>;
          })}
          {editing && (
            <button type="button" onClick={addTile} className="card flex items-center justify-center border-dashed border-line2 font-mono text-[11px] uppercase tracking-[0.08em] text-muted hover:border-fg/40 hover:text-fg">
              + Add market{free > 0 ? ` (${free} free cell${free === 1 ? "" : "s"})` : ""}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
