import clsx from "clsx";
import { useEffect, useMemo, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { Card, ErrorBox, Spinner } from "../../components/ui";
import { get, post } from "../../lib/api";
import { ago } from "../../lib/format";
import { useApi } from "../../lib/hooks";
import { live } from "../../lib/ws";

type Ev = {
  id: string; ts: string; category: string; severity: string; label: string; actor: string; summary: string; reason: string;
  code_location: string; commit: string; trace_id: string | null; data: Record<string, unknown>; fix: string; next_actions: string[];
  ai_analysis: Record<string, { text: string; model: string; at: string }> | null;
};
type Digest = { since: string; by_severity: Record<string, number>; by_category: Record<string, number>; top_faults: { summary: string; n: number; last: string; id: string }[] };

const SEV = ["INFO", "WARN", "ERROR", "CRITICAL"];
const CATS = ["TRADE", "ORDER", "SIGNAL", "RISK", "FEED", "AUTH", "USER", "CHAT", "ADMIN", "DEPLOY", "SYSTEM"];
const sevCls = (s: string) => (s === "CRITICAL" ? "bg-down text-ink" : s === "ERROR" ? "bg-down/20 text-down" : s === "WARN" ? "bg-warn/20 text-warn" : "bg-panel2 text-muted");

function SevTag({ s }: { s: string }) { return <span className={clsx("rounded px-1.5 py-0.5 text-[10px] font-bold", sevCls(s))}>{s}</span>; }

export function Logs() {
  const [params, setParams] = useSearchParams();
  const qs = useMemo(() => { const p = new URLSearchParams(params); p.set("limit", "100"); return p.toString(); }, [params]);
  const logs = useApi<{ events: Ev[]; next_before: string | null }>(`/api/logs?${qs}`, [qs]);
  const digest = useApi<Digest>("/api/logs/digest");
  const [fresh, setFresh] = useState<Ev[]>([]);
  const [older, setOlder] = useState<Ev[]>([]);
  const [next, setNext] = useState<string | null>(null);
  useEffect(() => { setFresh([]); setOlder([]); setNext(logs.data?.next_before ?? null); }, [logs.data]);
  useEffect(() => {
    live.subscribe(["event"]);
    return live.on("event", (e: Ev) => {
      const sev = params.get("severity"); const cat = params.get("category");
      if ((sev && !sev.split(",").includes(e.severity)) || (cat && !cat.split(",").includes(e.category)) || params.get("q") || params.get("trace_id")) return;
      setFresh((f) => [e, ...f].slice(0, 200));
    });
  }, [params]);
  const set = (k: string, v: string) => { const p = new URLSearchParams(params); if (v) p.set(k, v); else p.delete(k); setParams(p, { replace: true }); };
  const rows = [...fresh, ...(logs.data?.events ?? []), ...older];
  const exportUrl = `/api/logs/export?${new URLSearchParams([...params.entries()]).toString()}`;

  return (
    <div className="space-y-4">
      {digest.data && (
        <Card title="Last 24 hours">
          <div className="flex flex-wrap gap-2 text-xs">
            {SEV.map((s) => <button key={s} onClick={() => set("severity", s)} className="flex items-center gap-1"><SevTag s={s} /><span className="num">{digest.data!.by_severity[s] ?? 0}</span></button>)}
          </div>
          {digest.data.top_faults.length > 0 && (
            <ul className="mt-2 space-y-0.5 text-xs">
              {digest.data.top_faults.map((f) => <li key={f.id}><Link className="text-info" to={`/admin/logs/${f.id}`}>{f.summary}</Link> <span className="text-muted">× {f.n} · last {ago(f.last)}</span></li>)}
            </ul>
          )}
        </Card>
      )}
      <Card title="Logs" actions={<a className="btn-ghost px-2 py-1 text-xs" href={exportUrl} download>Export (JSON lines)</a>}>
        <div className="mb-3 grid gap-2 sm:grid-cols-5">
          <select aria-label="Severity" className="input" value={params.get("severity") ?? ""} onChange={(e) => set("severity", e.target.value)}>
            <option value="">All severities</option>
            <option value="WARN,ERROR,CRITICAL">Problems only</option>
            {SEV.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
          <select aria-label="Category" className="input" value={params.get("category") ?? ""} onChange={(e) => set("category", e.target.value)}>
            <option value="">All categories</option>{CATS.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
          <select aria-label="Type" className="input" value={params.get("label") ?? ""} onChange={(e) => set("label", e.target.value)}>
            <option value="">Records and faults</option><option value="FAULT">Faults only</option><option value="RECORD">Records only</option>
          </select>
          <input aria-label="Search" className="input" placeholder="Search text" defaultValue={params.get("q") ?? ""} onKeyDown={(e) => e.key === "Enter" && set("q", (e.target as HTMLInputElement).value)} />
          <input aria-label="Trace ID" className="input font-mono" placeholder="Trace ID" defaultValue={params.get("trace_id") ?? ""} onKeyDown={(e) => e.key === "Enter" && set("trace_id", (e.target as HTMLInputElement).value)} />
        </div>
        <ErrorBox error={logs.error} />
        {!logs.data ? <Spinner /> : rows.length === 0 ? <p className="text-sm text-muted">No log entries match.</p> : (
          <ul className="divide-y divide-line">
            {rows.map((e) => (
              <li key={e.id} className="py-2">
                <Link to={`/admin/logs/${e.id}`} className="block hover:bg-panel2">
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <SevTag s={e.severity} /><span className="text-muted">{e.category}</span><span className="num text-muted">{new Date(e.ts).toLocaleString(undefined, { hour12: true })}</span>
                    <span className="text-muted">{e.actor}</span>{e.label === "FAULT" && <span className="text-[10px] font-bold text-down">FAULT</span>}
                  </div>
                  <div className="text-sm">{e.summary}</div>
                  {e.reason && <div className="line-clamp-1 text-xs text-muted">{e.reason}</div>}
                </Link>
              </li>
            ))}
          </ul>
        )}
        {next && <button className="mt-2 text-xs text-info" onClick={async () => {
          const p = new URLSearchParams(qs); p.set("before", next);
          const r = await get<{ events: Ev[]; next_before: string | null }>(`/api/logs?${p.toString()}`);
          setOlder((o) => [...o, ...r.events]); setNext(r.next_before);
        }}>Load older</button>}
      </Card>
    </div>
  );
}

const AI_ACTIONS: { id: "analyze" | "troubleshoot" | "explain" | "recreate"; label: string; help: string }[] = [
  { id: "analyze", label: "Analyze", help: "What happened and why, from this entry and related ones" },
  { id: "troubleshoot", label: "Troubleshoot", help: "Step-by-step checks to find the cause" },
  { id: "explain", label: "Explain simply", help: "Plain-English explanation for a non-engineer" },
  { id: "recreate", label: "Recreate", help: "Steps and a test that reproduce it" },
];

export function LogDetail() {
  const { id = "" } = useParams();
  const d = useApi<{ event: Ev; related: Ev[]; links: { file?: string; commit?: string } }>(`/api/logs/${id}`, [id]);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [out, setOut] = useState<Record<string, string>>({});
  const [prompt, setPrompt] = useState<string | null>(null);
  const [fix, setFix] = useState<{ url: string; kind: string } | null>(null);
  if (d.error) return <ErrorBox error={d.error} />;
  if (!d.data) return <Spinner />;
  const e = d.data.event;
  const ai = async (action: string) => {
    setBusy(action); setErr(null);
    try { const r = await post<{ text: string; model: string; cost_usd: number }>(`/api/ai/${action}`, { event_id: e.id }); setOut((o) => ({ ...o, [action]: `${r.text}\n\n— ${r.model}, about $${r.cost_usd.toFixed(3)}` })); }
    catch (x) { setErr((x as Error).message); } finally { setBusy(null); }
  };
  return (
    <div className="space-y-4">
      <Link to="/admin/logs" className="text-sm text-info">← All logs</Link>
      <Card title={<span className="flex flex-wrap items-center gap-2"><SevTag s={e.severity} /> {e.summary}</span>}>
        <dl className="grid gap-x-4 gap-y-1 text-xs sm:grid-cols-[140px_1fr]">
          <dt className="text-muted">When</dt><dd className="num">{new Date(e.ts).toLocaleString(undefined, { hour12: true })} ({ago(e.ts)})</dd>
          <dt className="text-muted">Category / type</dt><dd>{e.category} · {e.label}</dd>
          <dt className="text-muted">Who</dt><dd>{e.actor}</dd>
          {e.reason && <><dt className="text-muted">Reason</dt><dd className="whitespace-pre-wrap">{e.reason}</dd></>}
          {e.fix && <><dt className="text-muted">Suggested fix</dt><dd className="whitespace-pre-wrap">{e.fix}</dd></>}
          {e.next_actions?.length > 0 && <><dt className="text-muted">Next actions</dt><dd>{e.next_actions.join(" · ")}</dd></>}
          <dt className="text-muted">Code</dt><dd className="font-mono">{d.data.links.file ? <a className="text-info" href={d.data.links.file} target="_blank" rel="noreferrer">{e.code_location}</a> : e.code_location || "—"}</dd>
          <dt className="text-muted">Commit</dt><dd className="font-mono">{d.data.links.commit ? <a className="text-info" href={d.data.links.commit} target="_blank" rel="noreferrer">{e.commit.slice(0, 12)}</a> : e.commit || "—"}</dd>
          <dt className="text-muted">Trace</dt><dd className="font-mono">{e.trace_id ? <Link className="text-info" to={`/admin/logs?trace_id=${e.trace_id}`}>{e.trace_id}</Link> : "—"}</dd>
          <dt className="text-muted">Permalink</dt><dd className="font-mono"><span className="select-all">{`${location.origin}/admin/logs/${e.id}`}</span></dd>
        </dl>
        {Object.keys(e.data ?? {}).length > 0 && <pre className="mt-3 max-h-80 overflow-auto rounded bg-panel2 p-2 text-[11px]">{JSON.stringify(e.data, null, 2)}</pre>}
      </Card>
      <Card title="AI help (reads this entry and related logs; never sees keys; can't change anything)">
        <div className="mb-3 flex flex-wrap gap-2">
          {AI_ACTIONS.map((a) => <button key={a.id} title={a.help} className="btn-ghost" disabled={busy !== null} onClick={() => void ai(a.id)}>{busy === a.id ? "Thinking…" : a.label}</button>)}
          <button className="btn-ghost" disabled={busy !== null} title="Opens a GitHub issue for the 'Fix with Claude' workflow; it proposes a pull request you review. It never deploys." onClick={async () => {
            setBusy("fix"); setErr(null);
            try { setFix(await post<{ url: string; kind: string }>("/api/ai/fix", { event_id: e.id })); } catch (x) { setErr((x as Error).message); } finally { setBusy(null); }
          }}>Fix with Claude</button>
          <button className="btn-ghost" disabled={busy !== null} title="Copy a ready-made, redacted prompt to paste into Claude yourself (no API key needed)" onClick={async () => {
            const r = await post<{ prompt: string }>("/api/ai/prompt", { event_id: e.id, action: "troubleshoot" });
            setPrompt(r.prompt);
            try { await navigator.clipboard.writeText(r.prompt); } catch { /* shown below */ }
          }}>Copy prompt</button>
        </div>
        <ErrorBox error={err} />
        {fix && <p className="mb-2 text-sm">{fix.kind === "issue" ? "Issue opened: " : "Open this prefilled issue to start the fix: "}<a className="text-info underline" href={fix.url} target="_blank" rel="noreferrer">{fix.url}</a></p>}
        {prompt && <textarea aria-label="Prompt" className="input mb-2 h-40 font-mono text-[11px]" readOnly value={prompt} />}
        {[...Object.entries(e.ai_analysis ?? {}).map(([k, v]) => [k, `${v.text}\n\n— ${v.model}, ${ago(v.at)}`] as const), ...Object.entries(out)].map(([k, v]) => (
          <div key={k} className="mb-2 rounded-lg border border-line bg-panel2 p-3"><div className="mb-1 text-xs font-semibold capitalize">{k}</div><div className="whitespace-pre-wrap text-sm">{v}</div></div>
        ))}
      </Card>
      {d.data.related.length > 0 && (
        <Card title="Related entries (same trace)">
          <ul className="space-y-1 text-xs">{d.data.related.map((r) => <li key={r.id}><SevTag s={r.severity} /> <Link className="text-info" to={`/admin/logs/${r.id}`}>{r.summary}</Link> <span className="text-muted">{ago(r.ts)}</span></li>)}</ul>
        </Card>
      )}
    </div>
  );
}
