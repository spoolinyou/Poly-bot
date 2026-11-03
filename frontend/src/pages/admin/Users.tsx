import { useState } from "react";
import { Card, Confirm, ErrorBox, Spinner } from "../../components/ui";
import { post } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { ago } from "../../lib/format";
import { useApi } from "../../lib/hooks";

type U = { id: number; email: string; display_name: string; role: string; plan: string; is_active: boolean; banned: boolean; muted_until: string | null; staff_badge: boolean; totp_enabled: boolean; email_verified: boolean; created_at: string; last_login: string | null; is_test: boolean };

export function Users() {
  const { user: me } = useAuth();
  const [q, setQ] = useState("");
  const users = useApi<{ users: U[] }>(`/api/admin/users?q=${encodeURIComponent(q)}`, [q]);
  const [pending, setPending] = useState<{ u: U; change: Record<string, unknown>; label: string } | null>(null);
  const [link, setLink] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const ask = (u: U, change: Record<string, unknown>, label: string) => setPending({ u, change, label });
  return (
    <Card title="Users" actions={<input aria-label="Search users" className="input w-56" placeholder="Search email or name" value={q} onChange={(e) => setQ(e.target.value)} />}>
      {link && <div className="mb-3 rounded-lg border border-info/40 bg-info/10 p-2 text-xs">One-time password reset link (valid 24 h) — send it to the user privately: <span className="select-all break-all font-mono">{link}</span></div>}
      <ErrorBox error={err || users.error} />
      {!users.data ? <Spinner /> : (
        <div className="overflow-x-auto"><table className="w-full min-w-[860px]">
          <thead><tr>{["User", "Role", "Plan", "Security", "Joined", "Last sign-in", "Status", ""].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
          <tbody>{users.data.users.map((u) => (
            <tr key={u.id} className="border-t border-line align-top">
              <td className="td"><div className="font-medium">{u.display_name}{u.staff_badge && <span className="ml-1 text-info" title="Verified staff">✔</span>}{u.is_test && <span className="ml-1 rounded bg-warn/15 px-1 text-[10px] text-warn">test</span>}</div><div className="text-xs text-muted">{u.email}</div></td>
              <td className="td">
                <select aria-label={`Role for ${u.email}`} className="input w-auto py-1 text-xs" value={u.role} disabled={u.id === me?.id || u.role === "owner"}
                  onChange={(e) => ask(u, { role: e.target.value }, `Change ${u.display_name}'s role to ${e.target.value}?`)}>
                  {["member", "moderator", "admin"].map((r) => <option key={r} value={r}>{r}</option>)}
                  {u.role === "owner" && <option value="owner">owner</option>}
                </select>
              </td>
              <td className="td text-xs">{u.plan}</td>
              <td className="td text-xs">{u.totp_enabled ? "2FA ✓" : "no 2FA"} · {u.email_verified ? "email ✓" : "email ✗"}</td>
              <td className="td text-xs">{ago(u.created_at)}</td>
              <td className="td text-xs">{ago(u.last_login)}</td>
              <td className="td text-xs">{u.banned ? <span className="text-down">banned</span> : !u.is_active ? <span className="text-warn">disabled</span> : u.muted_until && Date.parse(u.muted_until) > Date.now() ? <span className="text-warn">muted</span> : "active"}</td>
              <td className="td">
                {u.id !== me?.id && u.role !== "owner" && (
                  <div className="flex flex-wrap gap-1 text-xs">
                    <button className="text-info" onClick={() => ask(u, { staff_badge: !u.staff_badge }, `${u.staff_badge ? "Remove" : "Give"} the verified-staff badge?`)}>{u.staff_badge ? "Unbadge" : "Badge"}</button>
                    <button className="text-info" onClick={() => ask(u, { is_active: !u.is_active }, `${u.is_active ? "Disable" : "Enable"} ${u.display_name}?`)}>{u.is_active ? "Disable" : "Enable"}</button>
                    <button className="text-info" onClick={() => ask(u, { sign_out: true }, `Sign ${u.display_name} out everywhere?`)}>Sign out</button>
                    <button className="text-info" onClick={() => ask(u, { reset_link: true }, `Create a password reset link for ${u.display_name}?`)}>Reset link</button>
                  </div>
                )}
              </td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
      <Confirm open={!!pending} needCode title={pending?.label ?? ""} body="This is recorded in the log with your reason." onCancel={() => { setPending(null); users.reload(); }}
        onConfirm={async (code, reason) => {
          if (!pending) return;
          setErr(null);
          const r = await post<{ reset_link?: string }>(`/api/admin/users/${pending.u.id}`, { ...pending.change, code, reason });
          if (r.reset_link) setLink(r.reset_link);
          setPending(null); users.reload();
        }} />
    </Card>
  );
}
