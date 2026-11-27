import clsx from "clsx";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Card, ErrorBox, Spinner } from "../components/ui";
import { post } from "../lib/api";
import { useApi } from "../lib/hooks";

type Plan = { id: string; name: string; price_usd_month: string; features: string[]; delay_s: number };
type Resp = { enabled: boolean; stripe_ready: boolean; current: { plan: string; status: string | null; renews_at: string | null }; plans: Plan[] };

export default function PlansPage() {
  const { data, error } = useApi<Resp>("/api/plans");
  const [params] = useSearchParams();
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  if (error) return <ErrorBox error={error} />;
  if (!data) return <div className="flex justify-center p-10"><Spinner /></div>;
  const go = async (path: string, body: unknown, key: string) => {
    setErr(null); setBusy(key);
    try { const r = await post<{ url: string }>(path, body); window.location.assign(r.url); } catch (e) { setErr((e as Error).message); setBusy(null); }
  };
  return (
    <div className="space-y-4">
      <h1 className="text-lg font-semibold">Plans</h1>
      {params.get("checkout") === "success" && <p className="rounded-lg border border-up/40 bg-up/10 p-2 text-sm text-up">Thanks! Your plan updates as soon as Stripe confirms the payment (usually seconds).</p>}
      {!data.enabled && <p className="rounded-lg border border-info/40 bg-info/10 p-2 text-sm text-info">Paid plans are switched off — every member gets everything, in real time, for free right now.</p>}
      <div className="grid gap-4 md:grid-cols-2">
        {data.plans.map((p) => {
          const current = data.current.plan === p.id;
          return (
            <Card key={p.id} className={clsx(current && "border-info")} title={<span>{p.name} {current && <span className="ml-1 text-xs text-info">your plan</span>}</span>}>
              <div className="num mb-2 text-2xl font-semibold">{Number(p.price_usd_month) === 0 ? "Free" : `$${p.price_usd_month}/mo`}</div>
              <ul className="mb-3 space-y-1 text-sm">{p.features.map((f) => <li key={f}>✓ {f}</li>)}</ul>
              {data.enabled && Number(p.price_usd_month) > 0 && !current && (
                <button className="btn-primary" disabled={!data.stripe_ready || busy !== null} onClick={() => void go("/api/billing/checkout", { plan: p.id }, p.id)}>{busy === p.id ? "Opening Stripe…" : `Upgrade to ${p.name}`}</button>
              )}
              {data.enabled && current && Number(p.price_usd_month) > 0 && (
                <button className="btn-ghost" disabled={busy !== null} onClick={() => void go("/api/billing/portal", {}, "portal")}>Manage or cancel</button>
              )}
            </Card>
          );
        })}
      </div>
      {data.enabled && !data.stripe_ready && <p className="text-xs text-warn">Payments aren't connected yet (Stripe keys missing), so upgrades are unavailable.</p>}
      <ErrorBox error={err} />
      <p className="text-xs text-muted">Payments are handled by Stripe; PolyCracker never sees your card. Cancel any time — you keep access until the end of the paid period. Not financial advice.</p>
    </div>
  );
}
