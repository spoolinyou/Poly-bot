import clsx from "clsx";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Card, Confirm, ErrorBox, Spinner, Toggle } from "../components/ui";
import { post, put } from "../lib/api";
import { ago } from "../lib/format";
import { useApi } from "../lib/hooks";

type S = Record<string, any>;
type Resp = { version: number; config_hash: string; settings: S; hard_limits: Record<string, string | number>; presets: Record<string, { risk: string; kelly: string }> };
type Hist = { versions: { version: number; created_at: string; created_by: string; reason: string; config_hash: string; reverted_from: number | null; changes: { path: string; from: unknown; to: unknown }[] }[] };
type Suggest = { suggestion: S | null; why: string; based_on: string | null };

const WINDOWS = ["5m", "15m", "1h", "4h", "1d"];
const EXCHANGES = ["coinbase", "kraken", "bitstamp", "gemini", "cryptocom", "binanceus"];

function getPath(o: S, path: string): any { return path.split(".").reduce((a, k) => (a == null ? a : a[k]), o); }
function setPath(o: S, path: string, v: unknown): S {
  const keys = path.split(".");
  const out: S = structuredClone(o);
  let cur = out;
  keys.slice(0, -1).forEach((k) => { cur[k] = cur[k] ?? {}; cur = cur[k]; });
  cur[keys[keys.length - 1]] = v;
  return out;
}

function Num({ s, set, path, label, help, min, max, step = 0.01, pctMode }: { s: S; set: (p: string, v: unknown) => void; path: string; label: string; help?: ReactNode; min?: number; max?: number; step?: number; pctMode?: boolean }) {
  const raw = Number(getPath(s, path));
  const shown = pctMode ? +(raw * 100).toFixed(4) : raw;
  return (
    <div>
      <label className="label" htmlFor={path}>{label}{pctMode ? " (%)" : ""}</label>
      <input id={path} type="number" className="input num" step={pctMode ? step * 100 : step} min={min != null ? (pctMode ? min * 100 : min) : undefined} max={max != null ? (pctMode ? max * 100 : max) : undefined}
        value={Number.isFinite(shown) ? shown : ""} onChange={(e) => { const v = Number(e.target.value); set(path, pctMode ? +(v / 100).toFixed(6) : v); }} />
      {help && <p className="mt-0.5 text-[11px] text-muted">{help}</p>}
    </div>
  );
}

function Checks({ s, set, path, options, label }: { s: S; set: (p: string, v: unknown) => void; path: string; options: string[]; label: string }) {
  const cur: string[] = getPath(s, path) ?? [];
  return (
    <fieldset>
      <legend className="label">{label}</legend>
      <div className="flex flex-wrap gap-3 text-sm">
        {options.map((o) => (
          <label key={o} className="flex items-center gap-1.5">
            <input type="checkbox" checked={cur.includes(o)} onChange={(e) => set(path, e.target.checked ? [...cur, o] : cur.filter((x) => x !== o))} />{o}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

export default function SettingsPage() {
  const cfg = useApi<Resp>("/api/settings");
  const hist = useApi<Hist>("/api/settings/history");
  const sug = useApi<Suggest>("/api/settings/suggestion");
  const [draft, setDraft] = useState<S | null>(null);
  const [confirm, setConfirm] = useState<null | { kind: "save" } | { kind: "revert"; version: number }>(null);
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => { if (cfg.data) setDraft(structuredClone(cfg.data.settings)); }, [cfg.data]);
  const dirty = useMemo(() => !!cfg.data && !!draft && JSON.stringify(draft) !== JSON.stringify(cfg.data.settings), [cfg.data, draft]);
  if (cfg.error) return <ErrorBox error={cfg.error} />;
  if (!cfg.data || !draft) return <div className="flex justify-center p-10"><Spinner /></div>;
  const s = draft;
  const set = (p: string, v: unknown) => setDraft((d) => setPath(d as S, p, v));
  const H = cfg.data.hard_limits;
  const preset = s.sizing.preset as string;

  return (
    <div className="space-y-4">
      <div className="sticky top-14 z-20 flex flex-wrap items-center gap-2 rounded-lg border border-line bg-ink/95 p-2 backdrop-blur">
        <h1 className="mr-auto text-lg font-semibold">Settings <span className="text-sm font-normal text-muted">v{cfg.data.version} · {cfg.data.config_hash}</span></h1>
        {dirty && <span className="text-xs text-warn">Unsaved changes</span>}
        <button className="btn-ghost" disabled={!dirty} onClick={() => setDraft(structuredClone(cfg.data!.settings))}>Discard</button>
        <button className="btn-primary" disabled={!dirty} onClick={() => setConfirm({ kind: "save" })}>Save as new version…</button>
      </div>
      {msg && <div className="rounded-lg border border-info/40 bg-info/10 p-2 text-sm text-info">{msg}</div>}
      <p className="text-xs text-muted">Every save is a new version (who, when, why) and can be reverted in one click. Hard safety limits live in code and can't be raised here — the fields stop at them. Changes reach the Engine within 5 seconds and apply to paper and live alike.</p>

      {sug.data?.suggestion && (
        <Card title="Suggested by the latest research run">
          <p className="mb-2 text-xs text-muted">{sug.data.why} {sug.data.based_on && `(${sug.data.based_on})`}</p>
          <pre className="mb-2 overflow-x-auto rounded bg-panel2 p-2 text-[11px]">{JSON.stringify(sug.data.suggestion, null, 2)}</pre>
          <button className="btn-ghost text-xs" onClick={() => setDraft((d) => ({ ...(d as S), ...sug.data!.suggestion, thresholds: { ...(d as S).thresholds, ...(sug.data!.suggestion!.thresholds ?? {}) } }))}>Load into the form (review, then save)</button>
        </Card>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Risk per trade">
          <div className="mb-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
            {(["conservative", "balanced", "aggressive", "custom"] as const).map((p) => (
              <button key={p} className={clsx("rounded-lg border px-2 py-2 text-xs capitalize", preset === p ? "border-info bg-info/10 text-info" : "border-line text-muted")} onClick={() => set("sizing.preset", p)}>
                {p}<br /><span className="num">{p === "custom" ? `${(Number(s.sizing.custom_risk) * 100).toFixed(2)}% · ${Number(s.sizing.custom_kelly).toFixed(3)} Kelly` : `${(Number(cfg.data!.presets[p].risk) * 100).toFixed(1)}% · ${Number(cfg.data!.presets[p].kelly).toFixed(3)} Kelly`}</span>
              </button>
            ))}
          </div>
          {preset === "custom" && <div className="grid grid-cols-2 gap-3">
            <Num s={s} set={set} path="sizing.custom_risk" label="Risk per trade" pctMode min={0.0001} max={Number(H.max_risk_per_trade)} step={0.0005} help={`Hard cap ${(Number(H.max_risk_per_trade) * 100).toFixed(0)}%`} />
            <Num s={s} set={set} path="sizing.custom_kelly" label="Kelly fraction" min={0.01} max={Number(H.max_kelly_fraction)} step={0.005} help={`Hard cap ${H.max_kelly_fraction}`} />
          </div>}
          <p className="mt-2 text-[11px] text-muted">Size = the smallest of: the preset's cap, Kelly fraction × full Kelly f = (p − c)/(1 − c), and 20% of visible book depth. CALLED entries use {Math.round(Number(s.thresholds.called_size_fraction) * 100)}% of the LOCKED size.</p>
        </Card>
        <Card title="Loss limits and exposure caps">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
            <Num s={s} set={set} path="limits.daily_loss" label="Daily loss stop" pctMode max={Number(H.daily_loss_max)} step={0.005} />
            <Num s={s} set={set} path="limits.weekly_loss" label="Weekly loss stop" pctMode max={Number(H.weekly_loss_max)} step={0.005} />
            <Num s={s} set={set} path="limits.max_drawdown" label="Drawdown → paper only" pctMode max={Number(H.max_drawdown_max)} step={0.005} />
            <Num s={s} set={set} path="limits.per_coin" label="Max per coin" pctMode max={Number(H.max_exposure_per_coin)} step={0.005} />
            <Num s={s} set={set} path="limits.per_group" label="Max per correlated group" pctMode max={Number(H.max_exposure_per_group)} step={0.005} />
            <Num s={s} set={set} path="limits.total" label="Max total open" pctMode max={Number(H.max_exposure_total)} step={0.005} />
          </div>
          <p className="mt-2 text-[11px] text-muted">5 losses in a row halves the size until a win. Majors (BTC, ETH, SOL, XRP) count as one correlated group.</p>
        </Card>
        <Card title="Signal thresholds">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
            <Num s={s} set={set} path="thresholds.lean" label="LEAN at" pctMode min={0.5} max={0.9} />
            <Num s={s} set={set} path="thresholds.called" label="CALLED at" pctMode min={0.55} max={0.99} />
            <Num s={s} set={set} path="thresholds.called_exit" label="CALLED holds until" pctMode min={0.5} max={0.99} help="Hysteresis: stops flicker" />
            <Num s={s} set={set} path="thresholds.locked_confidence" label="LOCKED confidence" pctMode min={Number(H.locked_min_confidence)} max={0.9999} step={0.001} help={`Floor ${(Number(H.locked_min_confidence) * 100).toFixed(0)}%`} />
            <Num s={s} set={set} path="thresholds.locked_sigma" label="LOCKED distance (σ)" min={Number(H.locked_min_sigma)} max={10} step={0.1} help={`Floor ${H.locked_min_sigma}σ`} />
            <Num s={s} set={set} path="thresholds.min_edge" label="Min edge (¢ after fees)" min={Number(H.min_edge_floor)} max={0.2} step={0.005} help={`Floor ${(Number(H.min_edge_floor) * 100).toFixed(1)}¢; shown as a fraction of $1`} />
            <Num s={s} set={set} path="thresholds.max_spread" label="Max spread" min={0.01} max={0.3} />
            <Num s={s} set={set} path="thresholds.min_book_depth" label="Min book depth (contracts)" min={1} step={1} />
            <Num s={s} set={set} path="thresholds.vol_spike_ratio" label="Volatility spike ratio" min={1.2} max={10} step={0.1} />
            <Num s={s} set={set} path="thresholds.chop_crossings" label="Chop: crossings in 5 min" min={2} max={50} step={1} />
            <Num s={s} set={set} path="thresholds.calibration_shrink" label="Model weight vs market" min={0} max={1} step={0.05} />
            <Num s={s} set={set} path="thresholds.called_size_fraction" label="CALLED size vs LOCKED" min={0} max={1} step={0.05} />
          </div>
        </Card>
        <Card title="Entry: buy now or wait for a better price">
          <div className="space-y-3">
            <div>
              <label className="label" htmlFor="entry_mode">When a strategy wants in</label>
              <select id="entry_mode" className="input" value={getPath(s, "entry.mode") ?? "take"} onChange={(e) => set("entry.mode", e.target.value)}>
                <option value="take">Buy now at the ask (original)</option>
                <option value="patient">Place a limit order and wait for the price to come down</option>
              </select>
              <p className="mt-0.5 text-[11px] text-muted">
                Waiting buys cheaper when the price dips, but misses calls that run away, and those are often the winners. Check the latest entry study (docs/research) before switching, and paper-test it first.
              </p>
            </div>
            {getPath(s, "entry.mode") === "patient" && (
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                <Num s={s} set={set} path="entry.discount" label="Wait for (¢ below the ask)" min={0} max={0.2} step={0.01} help="0.03 = 3¢ below the ask when the call was made" />
                <Num s={s} set={set} path="entry.price_cap" label="Never pay more than" min={0.05} max={0.99} step={0.01} help="Also buys at once if the price is already at or under this" />
                <Num s={s} set={set} path="entry.max_wait_s" label="Give up after (s)" min={10} max={Number(H.resting_max_wait_s ?? 900)} step={10} help={`Hard limit ${H.resting_max_wait_s ?? 900} s`} />
                <Num s={s} set={set} path="entry.min_seconds_left" label="Cancel when this many s are left" min={Number(H.resting_min_seconds_left ?? 10)} max={3600} step={5} />
                <Num s={s} set={set} path="entry.paper_through_ticks" label="Paper fill: ask must go this many ¢ through" min={1} max={5} step={1} help="Stays pessimistic: others may be ahead of us in the queue" />
              </div>
            )}
            <p className="text-[11px] text-muted">
              Always cancelled when the call weakens or flips, on any risk condition, on a fast index move (&gt; 2σ in 5 s), or near the close. Live orders expire on their own and never buy at the ask (post-only).
            </p>
          </div>
        </Card>
        <Card title="Markets and exits">
          <div className="space-y-3">
            <Checks s={s} set={set} path="windows" options={WINDOWS} label="Windows the bot trades" />
            <Checks s={s} set={set} path="record_windows" options={WINDOWS} label="Windows recorded for research" />
            <div>
              <label className="label" htmlFor="coins">Coins (comma-separated, or "all")</label>
              <input id="coins" className="input" value={s.coins === "all" ? "all" : (s.coins as string[]).join(", ")} onChange={(e) => set("coins", e.target.value.trim().toLowerCase() === "all" ? "all" : e.target.value.split(",").map((x) => x.trim().toLowerCase()).filter(Boolean))} />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="label" htmlFor="exit_policy">Exit policy</label>
                <select id="exit_policy" className="input" value={s.exit_policy} onChange={(e) => set("exit_policy", e.target.value)}>
                  <option value="exit_if_better">Sell early if the price beats holding</option>
                  <option value="hold">Always hold to settlement</option>
                </select>
              </div>
              <Num s={s} set={set} path="exit_margin" label="Early-exit margin" min={0.005} max={0.2} step={0.005} />
            </div>
            <Checks s={s} set={set} path="spot_exchanges" options={EXCHANGES} label="Spot exchanges (US-accessible only)" />
          </div>
        </Card>
        <Card title="Promotion and members">
          <div className="space-y-3">
            <Toggle checked={!!s.auto_promote} onChange={(v) => set("auto_promote", v)} label="Auto-promote eligible strategies to live (still needs the Live switch)" />
            <Toggle checked={!!s.open_signup} onChange={(v) => set("open_signup", v)} label="Open sign-up (off = invite only)" />
            <Toggle checked={!!s.paid_plans_enabled} onChange={(v) => set("paid_plans_enabled", v)} label="Paid plans (needs Stripe keys)" />
            <Num s={s} set={set} path="member_signal_delay_s" label="Free-plan delay (seconds, when paid plans are on)" min={0} max={3600} step={30} />
          </div>
        </Card>
        <Card title="AI helpers">
          <div className="grid grid-cols-2 gap-3">
            <Num s={s} set={set} path="ai_monthly_cap_usd" label="Monthly spend cap ($)" min={0} max={1000} step={1} />
            <div />
            <div><label className="label" htmlFor="ai_model_routine">Routine model</label><input id="ai_model_routine" className="input" value={s.ai_model_routine} onChange={(e) => set("ai_model_routine", e.target.value)} /></div>
            <div><label className="label" htmlFor="ai_model_deep">Deep-analysis model</label><input id="ai_model_deep" className="input" value={s.ai_model_deep} onChange={(e) => set("ai_model_deep", e.target.value)} /></div>
          </div>
          <p className="mt-2 text-[11px] text-muted">The AI only reads logs you send it, never sees keys, and can't deploy or touch the bot.</p>
        </Card>
        <Card title="Scheduled macro events (no new trades around them)" className="lg:col-span-2">
          <div className="space-y-2">
            {(s.macro_events as any[]).map((ev, i) => (
              <div key={i} className="grid grid-cols-2 gap-2 sm:grid-cols-5">
                <input aria-label="Event name" className="input" value={ev.name} onChange={(e) => set(`macro_events.${i}.name`, e.target.value)} />
                <input aria-label="Time (UTC)" className="input num sm:col-span-2" value={ev.at_utc} placeholder="2026-12-09T19:00:00Z" onChange={(e) => set(`macro_events.${i}.at_utc`, e.target.value)} />
                <input aria-label="Minutes before" type="number" className="input num" value={ev.before_min} onChange={(e) => set(`macro_events.${i}.before_min`, Number(e.target.value))} />
                <div className="flex gap-2"><input aria-label="Minutes after" type="number" className="input num" value={ev.after_min} onChange={(e) => set(`macro_events.${i}.after_min`, Number(e.target.value))} />
                  <button className="btn-ghost px-2" aria-label="Remove event" onClick={() => set("macro_events", (s.macro_events as any[]).filter((_, j) => j !== i))}>✕</button></div>
              </div>
            ))}
            <button className="btn-ghost text-xs" onClick={() => set("macro_events", [...(s.macro_events as any[]), { name: "FOMC", at_utc: "", before_min: 30, after_min: 30 }])}>Add event</button>
          </div>
        </Card>
      </div>

      <Card title="Version history">
        {!hist.data ? <Spinner /> : (
          <ul className="space-y-2 text-xs">
            {hist.data.versions.map((v) => (
              <li key={v.version} className="flex flex-wrap items-start gap-2 border-t border-line pt-2">
                <span className="font-semibold">v{v.version}</span>
                <span className="text-muted">{ago(v.created_at)} · {v.created_by} · {v.config_hash}{v.reverted_from ? ` · revert of v${v.reverted_from}` : ""}</span>
                <span className="w-full">{v.reason || "(no reason given)"}</span>
                {v.changes.length > 0 && <span className="num w-full text-muted">{v.changes.slice(0, 8).map((c) => `${c.path}: ${JSON.stringify(c.from)} → ${JSON.stringify(c.to)}`).join(" · ")}{v.changes.length > 8 ? ` · +${v.changes.length - 8} more` : ""}</span>}
                {v.version !== cfg.data!.version && <button className="btn-ghost px-2 py-0.5 text-xs" onClick={() => setConfirm({ kind: "revert", version: v.version })}>Revert to this</button>}
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Confirm open={!!confirm} needCode
        title={confirm?.kind === "revert" ? `Revert to v${confirm.version}?` : "Save these settings?"}
        body={confirm?.kind === "revert" ? "Creates a new version with that version's settings." : "Creates a new version. The Engine picks it up within 5 seconds; every later trade is tagged with the new config hash."}
        onCancel={() => setConfirm(null)}
        onConfirm={async (code, reason) => {
          if (confirm?.kind === "revert") await post("/api/settings/revert", { version: confirm.version, code, reason });
          else await put("/api/settings", { settings: draft, code, reason });
          setConfirm(null); setMsg("Saved."); cfg.reload(); hist.reload();
        }} />
    </div>
  );
}
