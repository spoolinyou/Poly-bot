import { Card, Spinner } from "../../components/ui";
import { ago, usd } from "../../lib/format";
import { useApi } from "../../lib/hooks";

type Resp = {
  enabled: boolean; stripe_ready: boolean; stripe_mode: "test" | "live" | "none"; webhook_ready: boolean;
  plans: { id: string; name: string; price_usd_month: string; stripe_price_id: string | null; active: boolean }[];
  subscriptions: { user: string; plan: string; status: string; current_period_end: string | null; updated_at: string }[];
  mrr_usd: number;
};

export function Billing() {
  const { data } = useApi<Resp>("/api/admin/billing");
  if (!data) return <Spinner />;
  return (
    <div className="space-y-4">
      <Card title="Paid plans">
        <ul className="space-y-1 text-sm">
          <li>{data.enabled ? "✓ Paid plans are ON (Settings → Promotion and members)" : "○ Paid plans are OFF — everyone gets everything free"}</li>
          <li>{data.stripe_ready ? `✓ Stripe connected (${data.stripe_mode} mode)` : "○ Stripe keys not added (STRIPE_SECRET_KEY, STRIPE_PUBLISHABLE_KEY)"}</li>
          <li>{data.webhook_ready ? "✓ Stripe webhook secret set" : "○ Stripe webhook secret missing (STRIPE_WEBHOOK_SECRET) — payments won't update plans"}</li>
        </ul>
        <p className="mt-2 text-xs text-muted">Webhook URL for Stripe: <span className="select-all font-mono">{location.origin}/api/billing/webhook</span> (events: checkout.session.completed, customer.subscription.updated, customer.subscription.deleted, invoice.payment_failed).</p>
      </Card>
      <Card title="Plans">
        <table className="w-full text-sm">
          <thead><tr>{["Plan", "Price", "Stripe price", "Active"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
          <tbody>{data.plans.map((p) => <tr key={p.id} className="border-t border-line"><td className="td">{p.name}</td><td className="td num">{usd(p.price_usd_month)}/mo</td><td className="td font-mono text-xs">{p.stripe_price_id ?? "—"}</td><td className="td">{p.active ? "yes" : "no"}</td></tr>)}</tbody>
        </table>
      </Card>
      <Card title={`Subscriptions · MRR ${usd(data.mrr_usd)}`}>
        {data.subscriptions.length === 0 ? <p className="text-sm text-muted">None yet.</p> : (
          <table className="w-full text-sm">
            <thead><tr>{["User", "Plan", "Status", "Renews", "Updated"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
            <tbody>{data.subscriptions.map((s, i) => <tr key={i} className="border-t border-line"><td className="td text-xs">{s.user}</td><td className="td">{s.plan}</td><td className="td text-xs">{s.status}</td><td className="td text-xs">{s.current_period_end ? new Date(s.current_period_end).toLocaleDateString() : "—"}</td><td className="td text-xs">{ago(s.updated_at)}</td></tr>)}</tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
