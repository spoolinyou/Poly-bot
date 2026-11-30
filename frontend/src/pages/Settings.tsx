import clsx from "clsx";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Card, Confirm, ErrorBox, Spinner, Toggle } from "../components/ui";
import { post, put } from "../lib/api";
import { ago } from "../lib/format";
import { useApi } from "../lib/hooks";
import { fmtSetting, fromInput, getPath, mmss, parseMmss, setPath, toInput, type HelpEntry, type S } from "../lib/settings";

export type Bounds = Record<string, { minimum?: number; maximum?: number; exclusiveMinimum?: number; exclusiveMaximum?: number; options?: string[] }>;
export type Resp = {
  version: number; config_hash: string; settings: S; defaults: S;
  hard_limits: Record<string, string | number>; presets: Record<string, { risk: string; kelly: string }>;
  help: Record<string, HelpEntry>; groups: Record<string, string>; bounds: Bounds;
};
type Hist = { versions: { version: number; created_at: string; created_by: string; reason: string; config_hash: string; reverted_from: number | null; changes: { path: string; from: unknown; to: unknown }[] }[] };
type Suggest = { suggestion: S | null; why: string; based_on: string | null };

const OPTIONS: Record<string, string[]> = {
  windows: ["5m", "15m", "1h", "4h", "1d"], record_windows: ["5m", "15m", "1h", "4h", "1d"],
  spot_exchanges: ["coinbase", "kraken", "bitstamp", "gemini", "cryptocom", "binanceus"],
};
const OPTION_LABELS: Record<string, Record<string, string>> = {
  exit_policy: { exit_if_better: "Sell early if the price beats holding", hold: "Always hold to settlement" },
};
export const BACKTEST_DRAFT_KEY = "ticklock:backtest-draft";
const COINS = ["btc", "eth", "sol", "xrp"];
const SQ_WINDOWS: [string, string][] = [["m15", "15-minute windows"], ["m5", "5-minute windows"], ["h1", "1-hour windows"]];
const SQ_PARTS: [string, (f: string) => boolean][] = [
  ["Window", (f) => ["enabled", "coins", "cross_enabled", "dip_enabled", "require_model_agree", "max_entries_per_market", "reenter_after_stop"].includes(f)],
  ["Threshold entry", (f) => f.startsWith("entry_m") || ["min_seconds_left", "confirm_ms"].includes(f)],
  ["Dip entry", (f) => ["touch_price", "touch_max_seconds_left", "dip_price", "buy_max_seconds_left", "dip_disarm_price", "arm_timeout_s", "entry_order"].includes(f)],
  ["Threshold exit (stop)", (f) => f.startsWith("cross_stop.")],
  ["Dip exit (stop)", (f) => f.startsWith("dip_stop.")],
];

/** A text box that shows and takes min:sec, stored as seconds. Keeps what is being typed until it parses. */
function MmssInput({ id, value, onChange }: { id: string; value: unknown; onChange: (v: number) => void }) {
  const [text, setText] = useState(mmss(value));
  useEffect(() => { setText(mmss(value)); }, [value]);
  const bad = Number.isNaN(parseMmss(text));
  return (
    <input id={id} className={clsx("input num w-28", bad && "border-down")} value={text} placeholder="m:ss"
      onChange={(e) => { setText(e.target.value); const n = parseMmss(e.target.value); if (!Number.isNaN(n)) onChange(n); }} />
  );
}

function Range({ b, unit }: { b?: Bounds[string]; unit: string }) {
  if (!b || b.options) return null;
  const lo = b.minimum ?? b.exclusiveMinimum;
  const hi = b.maximum ?? b.exclusiveMaximum;
  if (lo == null && hi == null) return null;
  return <span>allowed {lo != null ? fmtSetting(unit, lo) : "…"}{b.exclusiveMinimum != null ? " (excl.)" : ""} – {hi != null ? fmtSetting(unit, hi) : "…"}</span>;
}

export function Field({ path, h, s, defaults, bounds, set, presets }: {
  path: string; h: HelpEntry; s: S; defaults: S; bounds: Bounds; set: (p: string, v: unknown) => void;
  presets: Resp["presets"];
}) {
  const v = getPath(s, path);
  const d = getPath(defaults, path);
  const changed = JSON.stringify(v) !== JSON.stringify(d);
  const b = bounds[path];
  const id = `f-${path}`;
  let input: ReactNode;
  if (path === "sizing.preset") {
    input = (
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {(["conservative", "balanced", "aggressive", "custom"] as const).map((p) => (
          <button key={p} type="button" className={clsx("rounded-lg border px-2 py-2 text-xs capitalize", v === p ? "border-info bg-info/10 text-info" : "border-line text-muted")} onClick={() => set(path, p)}>
            {p}{p !== "custom" && <><br /><span className="num">{(Number(presets[p].risk) * 100).toFixed(1)}% · {Number(presets[p].kelly).toFixed(3)} Kelly</span></>}
          </button>
        ))}
      </div>
    );
  } else if (h.unit === "mmss") {
    input = <div className="flex items-center gap-2"><MmssInput id={id} value={v} onChange={(n) => set(path, n)} /><span className="text-xs text-muted">min:sec</span></div>;
  } else if (path.startsWith("squawk.") && path.endsWith(".coins")) {
    const cur: string[] = v ?? [];
    input = (
      <div className="flex flex-wrap gap-3 text-sm">
        {COINS.map((o) => (
          <label key={o} className="flex items-center gap-1.5"><input type="checkbox" checked={cur.includes(o)} onChange={(e) => set(path, e.target.checked ? [...cur, o] : cur.filter((x) => x !== o))} />{o.toUpperCase()}</label>
        ))}
      </div>
    );
  } else if (h.unit === "bool") {
    input = <Toggle checked={!!v} onChange={(x) => set(path, x)} label={v ? "On" : "Off"} />;
  } else if (OPTIONS[path]) {
    const cur: string[] = v ?? [];
    input = (
      <div className="flex flex-wrap gap-3 text-sm">
        {OPTIONS[path].map((o) => (
          <label key={o} className="flex items-center gap-1.5"><input type="checkbox" checked={cur.includes(o)} onChange={(e) => set(path, e.target.checked ? [...cur, o] : cur.filter((x) => x !== o))} />{o}</label>
        ))}
      </div>
    );
  } else if (b?.options) {
    input = (
      <select id={id} className="input" value={String(v)} onChange={(e) => set(path, e.target.value)}>
        {b.options.map((o) => <option key={o} value={o}>{OPTION_LABELS[path]?.[o] ?? o}</option>)}
      </select>
    );
  } else if (path === "coins") {
    input = <input id={id} className="input" value={v === "all" ? "all" : (v as string[]).join(", ")} onChange={(e) => set(path, e.target.value.trim().toLowerCase() === "all" ? "all" : e.target.value.split(",").map((x) => x.trim().toLowerCase()).filter(Boolean))} />;
  } else if (path === "macro_events") {
    const evs = (v as any[]) ?? [];
    input = (
      <div className="space-y-2">
        {evs.map((ev, i) => (
          <div key={i} className="grid grid-cols-2 gap-2 sm:grid-cols-5">
            <input aria-label="Event name" className="input" value={ev.name} onChange={(e) => set(`macro_events.${i}.name`, e.target.value)} />
            <input aria-label="Time (UTC)" className="input num sm:col-span-2" value={ev.at_utc} placeholder="2026-12-09T19:00:00Z" onChange={(e) => set(`macro_events.${i}.at_utc`, e.target.value)} />
            <input aria-label="Minutes before" type="number" className="input num" value={ev.before_min} onChange={(e) => set(`macro_events.${i}.before_min`, Number(e.target.value))} />
            <div className="flex gap-2"><input aria-label="Minutes after" type="number" className="input num" value={ev.after_min} onChange={(e) => set(`macro_events.${i}.after_min`, Number(e.target.value))} />
              <button className="btn-ghost px-2" aria-label="Remove event" onClick={() => set("macro_events", evs.filter((_, j) => j !== i))}>✕</button></div>
          </div>
        ))}
        <button className="btn-ghost text-xs" onClick={() => set("macro_events", [...evs, { name: "FOMC", at_utc: "", before_min: 30, after_min: 30 }])}>Add event</button>
      </div>
    );
  } else if (h.unit === "text") {
    input = <input id={id} className="input" value={String(v ?? "")} onChange={(e) => set(path, e.target.value)} />;
  } else {
    const step = h.unit === "pct" || h.unit === "cents" ? 0.1 : h.unit === "price" ? 1 : h.unit === "ratio" ? 0.01 : h.unit === "sigma" ? 0.1 : h.unit === "ms" ? 100 : 1;
    input = (
      <div className="flex items-center gap-2">
        <input id={id} type="number" className="input num w-32" step={step} value={toInput(h.unit, v)}
          onChange={(e) => set(path, fromInput(h.unit, e.target.value))} />
        <span className="text-xs text-muted">{h.unit === "pct" ? "%" : h.unit === "cents" ? "¢ per $1" : h.unit === "price" ? "¢" : h.unit === "sigma" ? "σ" : h.unit === "seconds" ? "s" : h.unit === "ms" ? "ms" : h.unit === "usd" ? "$" : h.unit === "contracts" ? "contracts" : ""}</span>
      </div>
    );
  }
  return (
    <div className={clsx("rounded-lg border p-3", changed ? "border-info/50 bg-info/5" : "border-line")} data-setting={path}>
      <div className="mb-1 flex flex-wrap items-baseline gap-2">
        <label htmlFor={id} className="text-sm font-medium">{h.label}</label>
        {changed && <span className="rounded bg-info/15 px-1.5 text-[10px] text-info">changed from default</span>}
        <span className="ml-auto text-[11px] text-muted">default {fmtSetting(h.unit, d)}{changed && <> · <button className="underline" onClick={() => set(path, structuredClone(d))}>reset</button></>}</span>
      </div>
      {input}
      <p className="mt-2 text-xs text-fg/80">{h.what}</p>
      {(h.higher || h.lower) && (
        <ul className="mt-1 space-y-0.5 text-[11px] text-muted">
          {h.higher && <li><span className="text-up">▲ Raise it:</span> {h.higher}</li>}
          {h.lower && <li><span className="text-down">▼ Lower it:</span> {h.lower}</li>}
        </ul>
      )}
      <p className="mt-1 text-[10px] text-muted"><Range b={b} unit={h.unit} /></p>
    </div>
  );
}

export default function SettingsPage() {
  const cfg = useApi<Resp>("/api/settings");
  const hist = useApi<Hist>("/api/settings/history");
  const sug = useApi<Suggest>("/api/settings/suggestion");
  const nav = useNavigate();
  const [draft, setDraft] = useState<S | null>(null);
  const [confirm, setConfirm] = useState<null | { kind: "save" } | { kind: "revert"; version: number }>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [showAdvanced, setShowAdvanced] = useState(false);
  useEffect(() => { if (cfg.data) setDraft(structuredClone(cfg.data.settings)); }, [cfg.data]);
  const dirty = useMemo(() => !!cfg.data && !!draft && JSON.stringify(draft) !== JSON.stringify(cfg.data.settings), [cfg.data, draft]);
  if (cfg.error) return <ErrorBox error={cfg.error} />;
  if (!cfg.data || !draft) return <div className="flex justify-center p-10"><Spinner /></div>;
  const C = cfg.data;
  const set = (p: string, v: unknown) => setDraft((d) => setPath(d as S, p, v));
  const needle = q.trim().toLowerCase();
  const visible = (path: string) => {
    const h = C.help[path];
    if (h.group === "advanced" && !showAdvanced && !needle) return false;
    if (path.startsWith("sizing.custom_") && getPath(draft, "sizing.preset") !== "custom" && !needle) return false;
    return !needle || `${h.label} ${h.what} ${path}`.toLowerCase().includes(needle);
  };

  return (
    <div className="space-y-4">
      <div className="sticky top-14 z-20 flex flex-wrap items-center gap-2 rounded-lg border border-line bg-ink/95 p-2 backdrop-blur">
        <h1 className="page-title mr-auto">Settings <span className="text-sm font-normal text-muted">v{C.version} · {C.config_hash}</span></h1>
        <input aria-label="Find a setting" className="input w-48" placeholder="Find a setting…" value={q} onChange={(e) => setQ(e.target.value)} />
        {dirty && <span className="text-xs text-warn">Unsaved changes</span>}
        <button className="btn-ghost" onClick={() => { sessionStorage.setItem(BACKTEST_DRAFT_KEY, JSON.stringify(draft)); nav("/backtest?from=settings"); }}
          title="Run these settings over recent markets before saving">Backtest these settings</button>
        <button className="btn-ghost" disabled={!dirty} onClick={() => setDraft(structuredClone(C.settings))}>Discard</button>
        <button className="btn-primary" disabled={!dirty} onClick={() => setConfirm({ kind: "save" })}>Save as new version…</button>
      </div>
      {msg && <div className="rounded-lg border border-info/40 bg-info/10 p-2 text-sm text-info">{msg}</div>}
      <p className="text-xs text-muted">Each setting says what it does and what raising or lowering it changes. Try a change with <strong>Backtest these settings</strong> before saving. Every save is a new version you can revert in one click; hard safety limits live in code and the fields stop at them. Changes reach the Engine within 5 seconds.</p>

      {sug.data?.suggestion && (
        <Card title="Suggested by the latest research run">
          <p className="mb-2 text-xs text-muted">{sug.data.why} {sug.data.based_on && `(${sug.data.based_on})`}</p>
          <pre className="mb-2 overflow-x-auto rounded bg-panel2 p-2 text-[11px]">{JSON.stringify(sug.data.suggestion, null, 2)}</pre>
          <button className="btn-ghost text-xs" onClick={() => setDraft((d) => ({ ...(d as S), ...sug.data!.suggestion, thresholds: { ...(d as S).thresholds, ...(sug.data!.suggestion!.thresholds ?? {}) } }))}>Load into the form (review, then save)</button>
        </Card>
      )}

      {Object.entries(C.groups).map(([g, title]) => {
        const paths = Object.keys(C.help).filter((p) => C.help[p].group === g && visible(p));
        if (paths.length === 0) return null;
        if (g === "squawkbot") {
          const field = (p: string) => <Field key={p} path={p} h={C.help[p]} s={draft} defaults={C.defaults} bounds={C.bounds} set={set} presets={C.presets} />;
          return (
            <Card key={g} title={title}>
              <p className="mb-3 text-xs text-muted">SquawkBot trades paper only until selling before resolution is verified on the venue (hard rule, see <Link className="underline" to="/squawk">the SquawkBot page</Link>). Times are min:sec. Each window length has its own profile; the threshold and dip modes keep separate stop settings.</p>
              <div className="mb-3 grid gap-3 lg:grid-cols-3">{paths.filter((p) => !/^squawk\.(m5|m15|h1)\./.test(p)).map(field)}</div>
              {SQ_WINDOWS.map(([w, wname]) => {
                const wp = paths.filter((p) => p.startsWith(`squawk.${w}.`));
                if (!wp.length) return null;
                const on = !!getPath(draft, `squawk.${w}.enabled`);
                return (
                  <details key={w} className="mb-2 rounded-lg border border-line p-2" open={w === "m15" || !!needle} data-squawk-window={w}>
                    <summary className="cursor-pointer text-sm font-medium">{wname} <span className={clsx("ml-2 text-xs", on ? "text-up" : "text-muted")}>{on ? "on" : "off"}</span></summary>
                    {SQ_PARTS.map(([part, test]) => {
                      const pp = wp.filter((p) => test(p.slice(`squawk.${w}.`.length)));
                      if (!pp.length) return null;
                      return (
                        <div key={part} className="mt-3">
                          <div className="eyebrow mb-2">{part}</div>
                          <div className="grid gap-3 lg:grid-cols-2">{pp.map(field)}</div>
                        </div>
                      );
                    })}
                  </details>
                );
              })}
            </Card>
          );
        }
        return (
          <Card key={g} title={title}>
            <div className="grid gap-3 lg:grid-cols-2">
              {paths.map((p) => <Field key={p} path={p} h={C.help[p]} s={draft} defaults={C.defaults} bounds={C.bounds} set={set} presets={C.presets} />)}
            </div>
          </Card>
        );
      })}
      {!needle && <button className="btn-ghost text-xs" onClick={() => setShowAdvanced(!showAdvanced)}>{showAdvanced ? "Hide" : "Show"} advanced settings</button>}

      <Card title="Version history">
        {!hist.data ? <Spinner /> : (
          <ul className="space-y-2 text-xs">
            {hist.data.versions.map((v) => (
              <li key={v.version} className="flex flex-wrap items-start gap-2 border-t border-line pt-2">
                <span className="font-semibold">v{v.version}</span>
                <span className="text-muted">{ago(v.created_at)} · {v.created_by} · {v.config_hash}{v.reverted_from ? ` · revert of v${v.reverted_from}` : ""}</span>
                <span className="w-full">{v.reason || "(no reason given)"}</span>
                {v.changes.length > 0 && <span className="num w-full text-muted">{v.changes.slice(0, 8).map((c) => `${C.help[c.path]?.label ?? c.path}: ${JSON.stringify(c.from)} → ${JSON.stringify(c.to)}`).join(" · ")}{v.changes.length > 8 ? ` · +${v.changes.length - 8} more` : ""}</span>}
                {v.version !== C.version && <button className="btn-ghost px-2 py-0.5 text-xs" onClick={() => setConfirm({ kind: "revert", version: v.version })}>Revert to this</button>}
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
