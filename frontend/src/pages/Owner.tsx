import clsx from "clsx";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Logo } from "../components/Brand";
import { Card, Confirm, ErrorBox, Spinner } from "../components/ui";
import { post, put } from "../lib/api";
import { useApi } from "../lib/hooks";

type Key = { name: string; label: string; what: string; set: boolean; mode: "test" | "live" | "unknown" | null;
  get_it: string; edit_url: string; new_url: string };
export type Plan = { id: string; name: string; price_cents: number; interval: "month" | "year"; trial_days: number;
  features: string[]; signal_delay_s: number; stripe_price_id: string | null; active: boolean; position: number };
type Site = { plans: Plan[]; keys: Key[]; warnings: string[]; repo: string; deployed_commit: string; can_apply: boolean; rule: string };
type SettingsResp = { settings: Record<string, unknown> & { paid_plans_enabled: boolean; ai_monthly_cap_usd: string;
  ai_model_routine: string; ai_model_deep: string } };

type Pending =
  | { kind: "plan"; plan: Plan; isNew: boolean }
  | { kind: "apply" }
  | { kind: "switches"; next: SettingsResp["settings"] };

/** Turns the form's text back into a plan (dollars → cents, one feature per line). */
export function planFromForm(f: PlanForm): Plan {
  return {
    id: f.id.trim().toLowerCase(), name: f.name.trim(), price_cents: Math.round(Number(f.price || "0") * 100),
    interval: f.interval, trial_days: Number(f.trial || "0"), signal_delay_s: Number(f.delay || "0"),
    features: f.features.split("\n").map((x) => x.trim()).filter(Boolean), stripe_price_id: f.stripe_price_id,
    active: f.active, position: Number(f.position || "0"),
  };
}
export type PlanForm = { id: string; name: string; price: string; interval: "month" | "year"; trial: string; delay: string;
  features: string; active: boolean; position: string; stripe_price_id: string | null };
const toForm = (p: Plan): PlanForm => ({ id: p.id, name: p.name, price: (p.price_cents / 100).toFixed(2), interval: p.interval,
  trial: String(p.trial_days), delay: String(p.signal_delay_s), features: p.features.join("\n"), active: p.active,
  position: String(p.position), stripe_price_id: p.stripe_price_id });
const BLANK: PlanForm = { id: "", name: "", price: "0.00", interval: "month", trial: "0", delay: "0", features: "", active: false,
  position: "9", stripe_price_id: null };

function KeyRow({ k }: { k: Key }) {
  return (
    <div className="flex flex-wrap items-start gap-x-3 gap-y-1 border-t border-line py-2 first:border-t-0">
      <span className={clsx("mt-0.5 rounded px-1.5 py-0.5 text-[10px] font-bold", k.set ? "bg-up/15 text-up" : "bg-warn/15 text-warn")}>{k.set ? "SET" : "MISSING"}</span>
      <div className="min-w-0 flex-1">
        <div className="text-sm font-medium">{k.label} {k.mode && <span className={clsx("ml-1 rounded px-1 text-[10px] uppercase", k.mode === "live" ? "bg-down/15 text-down" : "bg-info/15 text-info")}>{k.mode}</span>}</div>
        <div className="text-[11px] text-muted">{k.what} <code className="text-[10px]">{k.name}</code></div>
      </div>
      <div className="flex gap-2 text-xs">
        <a className="text-info underline" href={k.get_it} target="_blank" rel="noreferrer">Get it</a>
        <a className="text-info underline" href={k.set ? k.edit_url : k.new_url} target="_blank" rel="noreferrer">{k.set ? "Change in GitHub" : "Add in GitHub"}</a>
      </div>
    </div>
  );
}

function PlanEditor({ initial, isNew, onSave, onCancel }: { initial: PlanForm; isNew: boolean; onSave: (f: PlanForm) => void; onCancel?: () => void }) {
  const [f, setF] = useState(initial);
  useEffect(() => setF(initial), [initial]);
  const set = <K extends keyof PlanForm>(k: K, v: PlanForm[K]) => setF((x) => ({ ...x, [k]: v }));
  const free = f.id === "free";
  const changed = JSON.stringify(f) !== JSON.stringify(initial);
  const valid = f.name.trim() && (!isNew || /^[a-z0-9_-]{2,16}$/.test(f.id.trim().toLowerCase())) && Number(f.price) >= 0 && Number(f.price) <= 1000;
  return (
    <div className="grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-4">
      {isNew && <label className="block">Plan id (letters, numbers)<input className="input mt-0.5" value={f.id} onChange={(e) => set("id", e.target.value)} placeholder="pro" /></label>}
      <label className="block">Name<input className="input mt-0.5" value={f.name} onChange={(e) => set("name", e.target.value)} /></label>
      <label className="block">Price (US$){free && " — free stays free"}<input className="input num mt-0.5" inputMode="decimal" disabled={free} value={f.price} onChange={(e) => set("price", e.target.value)} /></label>
      <label className="block">Billed every<select className="input mt-0.5" value={f.interval} onChange={(e) => set("interval", e.target.value as "month" | "year")}><option value="month">month</option><option value="year">year</option></select></label>
      <label className="block">Free trial (days)<input className="input num mt-0.5" inputMode="numeric" value={f.trial} onChange={(e) => set("trial", e.target.value)} /></label>
      <label className="block">Signals delayed by (s)<input className="input num mt-0.5" inputMode="numeric" value={f.delay} onChange={(e) => set("delay", e.target.value)} /></label>
      <label className="block">Order on the Plans page<input className="input num mt-0.5" inputMode="numeric" value={f.position} onChange={(e) => set("position", e.target.value)} /></label>
      <label className="flex items-center gap-2 self-end pb-2"><input type="checkbox" checked={f.active} onChange={(e) => set("active", e.target.checked)} /> Shown to members</label>
      <label className="block sm:col-span-2 lg:col-span-4">Features (one per line)<textarea className="input mt-0.5 h-20" value={f.features} onChange={(e) => set("features", e.target.value)} /></label>
      <div className="flex items-center gap-2 sm:col-span-2 lg:col-span-4">
        <span className="mr-auto text-[11px] text-muted">{f.stripe_price_id ? `Stripe price ${f.stripe_price_id}` : Number(f.price) > 0 ? "No Stripe price yet: not purchasable until Stripe is connected and the plan is saved" : "Free: no Stripe price"}</span>
        {onCancel && <button type="button" className="btn-ghost" onClick={onCancel}>Cancel</button>}
        <button type="button" className="btn-primary" disabled={!valid || (!isNew && !changed)} onClick={() => onSave(f)}>{isNew ? "Create plan" : "Save"}</button>
      </div>
    </div>
  );
}

export default function OwnerPage() {
  const site = useApi<Site>("/api/admin/site");
  const cfg = useApi<SettingsResp>("/api/settings");
  const [pending, setPending] = useState<Pending | null>(null);
  const [adding, setAdding] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const [sw, setSw] = useState<SettingsResp["settings"] | null>(null);
  useEffect(() => { document.title = "Site settings · PolyCracker"; }, []);
  useEffect(() => { if (cfg.data) setSw(cfg.data.settings); }, [cfg.data]);

  const act = async (code: string, reason: string) => {
    if (!pending) return;
    if (pending.kind === "plan") {
      const { id, stripe_price_id: _sp, ...body } = pending.plan;
      const r = pending.isNew
        ? await post<{ note: string }>("/api/admin/site/plans", { ...body, id, code, reason })
        : await put<{ note: string }>(`/api/admin/site/plans/${id}`, { ...body, code, reason });
      setDone(`Plan ${id} saved — ${r.note}.`); setAdding(false); site.reload();
    } else if (pending.kind === "apply") {
      const r = await post<{ url: string; commit: string }>("/api/admin/site/apply-keys", { code, reason });
      setDone(`Applying keys: re-deploying ${r.commit} (takes a few minutes). Progress: ${r.url}`);
    } else {
      await put("/api/settings", { settings: pending.next, code, reason });
      setDone("Site switches saved."); cfg.reload();
    }
    setPending(null);
  };

  if (site.error) return <ErrorBox error={site.error} />;
  if (!site.data) return <div className="flex justify-center p-10"><Spinner /></div>;
  const d = site.data;
  const swChanged = sw && cfg.data && JSON.stringify(sw) !== JSON.stringify(cfg.data.settings);
  return (
    <div className="space-y-4">
      <div className="flex items-center gap-3">
        <Logo kind="captain-polly" size={72} decorative className="ring-1 ring-gold/40" />
        <div>
        <h1 className="text-lg font-semibold">Site settings <span className="text-sm font-normal text-gold">· Captain Polly</span></h1>
        <p className="text-xs text-muted">Everything the site needs from you as the owner: keys, plans and prices, and site switches. Every change asks for a fresh 2FA code and is written to the log. Trading settings live on <Link className="text-info underline" to="/settings">Settings</Link>; servers and deploys on <Link className="text-info underline" to="/admin">Admin → Setup &amp; Ops</Link>.</p>
        </div>
      </div>
      {done && <div className="rounded-lg border border-up/40 bg-up/10 p-2 text-xs text-up" role="status">{done}</div>}

      <Card title="Keys (Stripe, AI, GitHub)">
        <p className="mb-2 text-[11px] text-muted">{d.rule} To change one: open “Change in GitHub”, paste the new value there, save, then press Apply. This page only shows whether each key is set and which Stripe mode it is in — never the key.</p>
        {d.warnings.map((w) => <div key={w} className="mb-2 rounded border border-warn/40 bg-warn/10 p-2 text-xs text-warn">{w}</div>)}
        {d.keys.map((k) => <KeyRow key={k.name} k={k} />)}
        <div className="mt-2 flex flex-wrap items-center gap-2 border-t border-line pt-2">
          <span className="mr-auto text-[11px] text-muted">Apply re-deploys the version running now ({d.deployed_commit.slice(0, 12)}) so the server loads the keys from GitHub. The code doesn't change; trading pauses for about a minute.</span>
          <button type="button" className="btn-primary" disabled={!d.can_apply} title={d.can_apply ? undefined : "Needs the GitHub token key above (or press 2 · Deploy backend in GitHub Actions)"} onClick={() => setPending({ kind: "apply" })}>Apply keys</button>
        </div>
      </Card>

      <Card title="Plans and prices">
        <p className="mb-2 text-[11px] text-muted">A new price creates a new Stripe price and retires the old one; members already subscribed keep the price they signed up at. Paid plans are only offered when “Paid plans” is on below.</p>
        <div className="space-y-4">
          {d.plans.map((p) => (
            <div key={p.id} className="rounded-lg border border-line p-2">
              <div className="mb-1 text-sm font-semibold">{p.name} <span className="font-normal text-muted">· {p.id}{p.active ? "" : " · hidden"}</span></div>
              <PlanEditor initial={toForm(p)} isNew={false} onSave={(f) => setPending({ kind: "plan", plan: planFromForm(f), isNew: false })} />
            </div>
          ))}
          {adding ? (
            <div className="rounded-lg border border-dashed border-info/60 p-2">
              <div className="mb-1 text-sm font-semibold">New plan</div>
              <PlanEditor initial={BLANK} isNew onCancel={() => setAdding(false)} onSave={(f) => setPending({ kind: "plan", plan: planFromForm(f), isNew: true })} />
            </div>
          ) : <button type="button" className="btn-ghost" onClick={() => setAdding(true)}>+ Add a plan</button>}
        </div>
      </Card>

      <Card title="Site switches">
        {!sw ? <Spinner /> : (
          <div className="grid gap-3 text-xs sm:grid-cols-2">
            <label className="flex items-center gap-2"><input type="checkbox" checked={!!sw.paid_plans_enabled} onChange={(e) => setSw({ ...sw, paid_plans_enabled: e.target.checked })} /> Paid plans on (members can subscribe)</label>
            <label className="block">AI spending cap per month (US$)<input className="input num mt-0.5" inputMode="decimal" value={String(sw.ai_monthly_cap_usd)} onChange={(e) => setSw({ ...sw, ai_monthly_cap_usd: e.target.value })} /></label>
            <label className="block">AI model for routine help<input className="input mt-0.5" value={sw.ai_model_routine} onChange={(e) => setSw({ ...sw, ai_model_routine: e.target.value })} /></label>
            <label className="block">AI model for deep analysis<input className="input mt-0.5" value={sw.ai_model_deep} onChange={(e) => setSw({ ...sw, ai_model_deep: e.target.value })} /></label>
            <div className="flex justify-end sm:col-span-2"><button type="button" className="btn-primary" disabled={!swChanged} onClick={() => sw && setPending({ kind: "switches", next: sw })}>Save switches</button></div>
          </div>
        )}
      </Card>

      <Confirm open={!!pending} needCode
        title={pending?.kind === "apply" ? "Apply keys now?" : pending?.kind === "switches" ? "Save site switches?" : pending?.kind === "plan" ? (pending.isNew ? `Create plan ${pending.plan.id}?` : `Save plan ${pending.plan.id}?`) : ""}
        body={pending?.kind === "apply" ? "Re-deploys the running version so the server reads the keys from GitHub. Trading pauses for about a minute; the dashboard reconnects by itself."
          : pending?.kind === "plan" ? `$${(pending.plan.price_cents / 100).toFixed(2)} per ${pending.plan.interval}${pending.plan.trial_days ? `, ${pending.plan.trial_days}-day trial` : ""}${pending.plan.active ? "" : " (hidden)"}.`
          : "Saved as a new settings version (you can revert it on Settings)."}
        onCancel={() => setPending(null)} onConfirm={act} />
    </div>
  );
}
