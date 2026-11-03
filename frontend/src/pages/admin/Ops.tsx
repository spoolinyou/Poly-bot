import clsx from "clsx";
import { useState } from "react";
import { Card, Confirm, ErrorBox, Spinner, Stat } from "../../components/ui";
import { post } from "../../lib/api";
import { ago, num, usd } from "../../lib/format";
import { useApi } from "../../lib/hooks";

type Btn = { id: string; name: string; description: string; danger: boolean; last_run: { status: string; conclusion: string | null; url: string; created_at: string } | null };
type OpsResp = { gh_token: boolean; repo: string; actions_url: string; buttons: Btn[]; note?: string };
type Health = {
  commit: string; uptime_s: number | null; engine: { heartbeat_age_ms: number | null; status: Record<string, unknown> | null };
  db: { ok: boolean; size_mb: number | null; rows: Record<string, number> }; redis: { ok: boolean; used_mb: number | null };
  disk: { total_gb: number; free_gb: number } | null; memory: { total_mb: number; available_mb: number } | null; load: number[] | null;
  checks: { name: string; ok: boolean; detail: string }[];
};
type Usage = { month_usd: number; cap_usd: number; calls: number; key: boolean };

export function Ops() {
  const ops = useApi<OpsResp>("/api/admin/ops");
  const health = useApi<Health>("/api/admin/health");
  const usage = useApi<Usage>("/api/ai/usage");
  const [pending, setPending] = useState<Btn | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const h = health.data;
  return (
    <div className="space-y-4">
      <Card title="Server health" actions={<button className="btn-ghost px-2 py-1 text-xs" onClick={health.reload}>Refresh</button>}>
        <ErrorBox error={health.error} />
        {!h ? <Spinner /> : (
          <>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              <Stat label="Engine heartbeat" value={h.engine.heartbeat_age_ms == null ? "missing" : `${(h.engine.heartbeat_age_ms / 1000).toFixed(1)} s`} tone={h.engine.heartbeat_age_ms != null && h.engine.heartbeat_age_ms < 5000 ? "up" : "down"} sub={`commit ${h.commit.slice(0, 12)}`} />
              <Stat label="Database" value={h.db.ok ? `${num(h.db.size_mb, 0)} MB` : "down"} tone={h.db.ok ? undefined : "down"} sub={Object.entries(h.db.rows).map(([k, v]) => `${k} ${v.toLocaleString()}`).slice(0, 3).join(" · ")} />
              <Stat label="Disk free" value={h.disk ? `${num(h.disk.free_gb, 1)} GB` : "—"} sub={h.disk ? `of ${num(h.disk.total_gb, 0)} GB` : undefined} tone={h.disk && h.disk.free_gb < 5 ? "warn" : undefined} />
              <Stat label="Memory available" value={h.memory ? `${num(h.memory.available_mb, 0)} MB` : "—"} sub={h.load ? `load ${h.load.map((x) => x.toFixed(2)).join(" / ")}` : undefined} tone={h.memory && h.memory.available_mb < 300 ? "warn" : undefined} />
            </div>
            <ul className="mt-3 grid gap-1 text-xs sm:grid-cols-2">
              {h.checks.map((c) => <li key={c.name} className={c.ok ? "text-up" : "text-down"}>{c.ok ? "✓" : "✗"} {c.name} <span className="text-muted">— {c.detail}</span></li>)}
            </ul>
          </>
        )}
      </Card>
      <Card title="One-click buttons (GitHub Actions)">
        {msg && <p className="mb-2 rounded border border-info/40 bg-info/10 p-2 text-sm text-info">{msg}</p>}
        {!ops.data ? <Spinner /> : (
          <>
            {!ops.data.gh_token && <p className="mb-3 rounded border border-warn/40 bg-warn/10 p-2 text-xs text-warn">Running buttons from here needs the <code>TICKLOCK_GH_TOKEN</code> secret (a fine-grained token with Actions: read and write on this repository). Until then, press them on <a className="underline" href={ops.data.actions_url} target="_blank" rel="noreferrer">GitHub → Actions</a>.</p>}
            <ul className="divide-y divide-line">
              {ops.data.buttons.map((b) => (
                <li key={b.id} className="flex flex-wrap items-center gap-3 py-2">
                  <div className="min-w-0 flex-1">
                    <div className="text-sm font-medium">{b.name}</div>
                    <div className="text-xs text-muted">{b.description}</div>
                  </div>
                  <div className="text-xs">
                    {b.last_run ? <a href={b.last_run.url} target="_blank" rel="noreferrer" className={clsx(b.last_run.conclusion === "success" ? "text-up" : b.last_run.conclusion ? "text-down" : "text-warn")}>{b.last_run.conclusion ?? b.last_run.status} · {ago(b.last_run.created_at)}</a> : <span className="text-muted">never run</span>}
                  </div>
                  <button className={b.danger ? "btn-danger px-3 py-1 text-xs" : "btn-ghost px-3 py-1 text-xs"} disabled={!ops.data!.gh_token} onClick={() => setPending(b)}>Run</button>
                </li>
              ))}
            </ul>
            <p className="mt-2 text-[11px] text-muted">Buttons run the same workflows as GitHub's Run workflow button. None of them can turn on live trading.</p>
          </>
        )}
      </Card>
      <Card title="AI helper spend">
        {!usage.data ? <Spinner /> : (
          <div className="text-sm">
            {usage.data.key ? <>This month {usd(usage.data.month_usd)} of the {usd(usage.data.cap_usd)} cap · {usage.data.calls} calls. Calls stop at the cap; "Copy prompt" always works.</> : <>No Anthropic API key yet — the AI buttons offer "Copy prompt" instead. Add the <code>ANTHROPIC_API_KEY</code> secret, then run <strong>2 · Deploy backend</strong>.</>}
          </div>
        )}
      </Card>
      <Confirm open={!!pending} needCode danger={pending?.danger} title={pending ? `Run "${pending.name}"?` : ""} body={pending?.description ?? ""}
        onCancel={() => setPending(null)}
        onConfirm={async (code, reason) => {
          if (!pending) return;
          const r = await post<{ url: string }>(`/api/admin/ops/${pending.id}`, { code, reason });
          setPending(null); setMsg(`Started. Follow it on GitHub: ${r.url}`); ops.reload();
        }} />
    </div>
  );
}
