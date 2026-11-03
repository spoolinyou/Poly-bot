import { useState } from "react";
import { Card, ErrorBox, Spinner } from "../../components/ui";
import { del, post } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { ago } from "../../lib/format";
import { useApi } from "../../lib/hooks";

type Report = { id: number; created_at: string; reporter: string; reason: string; status: string; auto: boolean; message: { id: number; channel: string; author: string; author_id: number; body: string; deleted: boolean } };
type Action = { id: number; ts: string; moderator: string; action: string; target: string; reason: string; until: string | null };
type Filter = { id: number; kind: string; pattern: string; action: string; created_by: string };
type Channel = { slug: string; name: string; read_only: boolean; slowmode_s: number };

export function Moderation() {
  const { can } = useAuth();
  const reports = useApi<{ reports: Report[] }>("/api/mod/reports?status=open");
  const log = useApi<{ actions: Action[] }>("/api/mod/log");
  const filters = useApi<{ filters: Filter[] }>("/api/mod/filters");
  const chans = useApi<{ channels: Channel[] }>("/api/chat/channels");
  const [kind, setKind] = useState("word");
  const [pattern, setPattern] = useState("");
  const [faction, setFaction] = useState("block");
  const [err, setErr] = useState<string | null>(null);
  const run = async (f: () => Promise<unknown>, after: () => void) => { setErr(null); try { await f(); after(); } catch (e) { setErr((e as Error).message); } };

  return (
    <div className="space-y-4">
      <ErrorBox error={err} />
      <Card title="Reports to review">
        {!reports.data ? <Spinner /> : reports.data.reports.length === 0 ? <p className="text-sm text-muted">Nothing to review. 🎉</p> : (
          <ul className="space-y-3">
            {reports.data.reports.map((r) => (
              <li key={r.id} className="rounded-lg border border-line p-3 text-sm">
                <div className="mb-1 text-xs text-muted">#{r.message.channel} · {ago(r.created_at)} · {r.auto ? "flagged automatically" : `reported by ${r.reporter}`}: {r.reason}</div>
                <div className="mb-2 rounded bg-panel2 p-2"><strong>{r.message.author}:</strong> <span className="whitespace-pre-wrap">{r.message.deleted ? "(deleted)" : r.message.body}</span></div>
                <div className="flex flex-wrap gap-2 text-xs">
                  <button className="btn-ghost px-2 py-1" onClick={() => void run(() => post(`/api/mod/reports/${r.id}`, { action: "dismiss" }), reports.reload)}>Dismiss</button>
                  {!r.message.deleted && <button className="btn-ghost px-2 py-1" onClick={() => void run(() => post(`/api/mod/reports/${r.id}`, { action: "delete_message" }), reports.reload)}>Delete message</button>}
                  <button className="btn-ghost px-2 py-1" onClick={() => void run(() => post(`/api/mod/users/${r.message.author_id}/mute`, { minutes: 1440, reason: `report #${r.id}: ${r.reason}`, message_id: r.message.id }).then(() => post(`/api/mod/reports/${r.id}`, { action: "resolve" })), () => { reports.reload(); log.reload(); })}>Mute author 24 h</button>
                  <button className="btn-danger px-2 py-1" onClick={() => void run(() => post(`/api/mod/users/${r.message.author_id}/ban`, { reason: `report #${r.id}: ${r.reason}`, message_id: r.message.id }).then(() => post(`/api/mod/reports/${r.id}`, { action: "resolve" })), () => { reports.reload(); log.reload(); })}>Ban author</button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Word and link filters">
          <form className="mb-3 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); void run(() => post("/api/mod/filters", { kind, pattern, action: faction }), () => { setPattern(""); filters.reload(); }); }}>
            <select aria-label="Filter type" className="input w-auto" value={kind} onChange={(e) => setKind(e.target.value)}><option value="word">Word or phrase</option><option value="domain">Link domain</option><option value="regex">Pattern (regex)</option></select>
            <input aria-label="Pattern" className="input min-w-40 flex-1" value={pattern} onChange={(e) => setPattern(e.target.value)} placeholder="e.g. airdrop-claim.xyz" required />
            <select aria-label="Action" className="input w-auto" value={faction} onChange={(e) => setFaction(e.target.value)}><option value="block">Block message</option><option value="flag">Allow but flag for review</option></select>
            <button className="btn-primary">Add</button>
          </form>
          <p className="mb-2 text-[11px] text-muted">Built in and always on: seed phrases (BIP-39 word runs), private keys, wallet-drainer and look-alike Polymarket domains, link shorteners, and "DM me" support scams.</p>
          {!filters.data ? <Spinner /> : (
            <ul className="space-y-1 text-xs">
              {filters.data.filters.map((f) => (
                <li key={f.id} className="flex items-center justify-between border-t border-line pt-1"><span><span className="text-muted">{f.kind} · {f.action}:</span> <span className="font-mono">{f.pattern}</span></span><button className="text-down" onClick={() => void run(() => del(`/api/mod/filters/${f.id}`), filters.reload)}>Remove</button></li>
              ))}
            </ul>
          )}
        </Card>
        <Card title="Channels">
          {!chans.data ? <Spinner /> : (
            <table className="w-full text-sm">
              <thead><tr><th className="th">Channel</th><th className="th">Slow mode</th>{can("admin") && <th className="th">Staff-only posting</th>}</tr></thead>
              <tbody>{chans.data.channels.map((c) => (
                <tr key={c.slug} className="border-t border-line">
                  <td className="td"># {c.name}</td>
                  <td className="td">
                    <select aria-label={`Slow mode for ${c.name}`} className="input w-auto py-1 text-xs" value={c.slowmode_s} onChange={(e) => void run(() => post(`/api/mod/channels/${c.slug}`, { slowmode_s: Number(e.target.value) }), chans.reload)}>
                      {[0, 5, 10, 30, 60, 300].map((s) => <option key={s} value={s}>{s === 0 ? "off" : `${s} s`}</option>)}
                    </select>
                  </td>
                  {can("admin") && <td className="td"><input type="checkbox" aria-label={`Staff-only posting in ${c.name}`} checked={c.read_only} onChange={(e) => void run(() => post(`/api/mod/channels/${c.slug}`, { read_only: e.target.checked }), chans.reload)} /></td>}
                </tr>
              ))}</tbody>
            </table>
          )}
        </Card>
      </div>
      <Card title="Moderation log">
        {!log.data ? <Spinner /> : log.data.actions.length === 0 ? <p className="text-sm text-muted">No actions yet.</p> : (
          <ul className="space-y-1 text-xs">
            {log.data.actions.map((a) => <li key={a.id} className="border-t border-line pt-1"><span className="text-muted">{ago(a.ts)}</span> · <strong>{a.moderator}</strong> {a.action} <strong>{a.target}</strong>{a.until ? ` until ${new Date(a.until).toLocaleString()}` : ""}{a.reason ? ` — ${a.reason}` : ""}</li>)}
          </ul>
        )}
      </Card>
    </div>
  );
}
