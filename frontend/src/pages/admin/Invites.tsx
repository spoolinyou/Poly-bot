import { useState } from "react";
import { Card, ErrorBox, Spinner } from "../../components/ui";
import { del, post } from "../../lib/api";
import { ago } from "../../lib/format";
import { useApi } from "../../lib/hooks";

type Inv = { id: number; role: string; note: string; uses: number; max_uses: number; expires_at: string; revoked: boolean; created_at: string; created_by: string };

export function Invites() {
  const inv = useApi<{ invites: Inv[] }>("/api/admin/invites");
  const [role, setRole] = useState("member");
  const [uses, setUses] = useState(1);
  const [days, setDays] = useState(7);
  const [note, setNote] = useState("");
  const [created, setCreated] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  return (
    <div className="space-y-4">
      <Card title="Create an invite link">
        <form className="grid gap-2 sm:grid-cols-5" onSubmit={async (e) => {
          e.preventDefault(); setErr(null);
          try { const r = await post<{ link: string }>("/api/admin/invites", { role, max_uses: uses, days, note }); setCreated(r.link); setNote(""); inv.reload(); }
          catch (x) { setErr((x as Error).message); }
        }}>
          <select aria-label="Role" className="input" value={role} onChange={(e) => setRole(e.target.value)}><option value="member">Member</option><option value="moderator">Moderator</option></select>
          <input aria-label="Max uses" className="input num" type="number" min={1} max={100} value={uses} onChange={(e) => setUses(Number(e.target.value))} />
          <input aria-label="Valid for days" className="input num" type="number" min={1} max={90} value={days} onChange={(e) => setDays(Number(e.target.value))} />
          <input aria-label="Note" className="input" placeholder="Who it's for (optional)" value={note} onChange={(e) => setNote(e.target.value)} />
          <button className="btn-primary">Create link</button>
        </form>
        <p className="mt-1 text-[11px] text-muted">Uses · valid for (days). Admins can't be invited directly: invite as member, then change the role.</p>
        {created && <div className="mt-3 rounded-lg border border-up/40 bg-up/10 p-2 text-xs">Copy this now — it's shown only once: <span className="select-all break-all font-mono">{created}</span></div>}
        <ErrorBox error={err} />
      </Card>
      <Card title="Invites">
        {!inv.data ? <Spinner /> : inv.data.invites.length === 0 ? <p className="text-sm text-muted">No invites yet.</p> : (
          <table className="w-full text-sm">
            <thead><tr>{["Created", "Role", "Note", "Used", "Expires", ""].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
            <tbody>{inv.data.invites.map((i) => (
              <tr key={i.id} className="border-t border-line">
                <td className="td text-xs">{ago(i.created_at)} · {i.created_by}</td><td className="td text-xs">{i.role}</td><td className="td text-xs">{i.note}</td>
                <td className="td num text-xs">{i.uses}/{i.max_uses}</td><td className="td text-xs">{i.revoked ? "revoked" : Date.parse(i.expires_at) < Date.now() ? "expired" : new Date(i.expires_at).toLocaleDateString()}</td>
                <td className="td">{!i.revoked && <button className="text-xs text-down" onClick={async () => { await del(`/api/admin/invites/${i.id}`); inv.reload(); }}>Revoke</button>}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
