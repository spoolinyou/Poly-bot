import clsx from "clsx";
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ErrorBox, Modal, Spinner } from "../components/ui";
import { api, del, get, post, put } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useApi } from "../lib/hooks";
import { live } from "../lib/ws";

type Author = { id: number; name: string; role: string; staff_badge: boolean };
export type Msg = {
  id: number; channel: string; user: Author; body: string; created_at: string; edited_at: string | null; deleted: boolean;
  reply_to: { id: number; user: string; body: string } | null; reactions: { emoji: string; count: number; me: boolean }[];
  pinned: boolean; attachments: { id: string; url: string; w: number; h: number }[]; links: { url: string; safe: boolean }[];
};
type Channel = { slug: string; name: string; description: string; read_only: boolean; slowmode_s: number; unread: number; can_post: boolean };
type ChatEvent = { channel: string; event: "message" | "edit" | "delete" | "react" | "pin"; message: Msg };

const EMOJI = ["👍", "🔥", "🎯", "😂", "👀", "❤️"];
const URL_RE = /(https?:\/\/[^\s<>"')]+)/g;

/** Text → React nodes. Never injects HTML: links and mentions are built as elements. */
export function Body({ m, me }: { m: Msg; me: string }) {
  const safe = new Map(m.links.map((l) => [l.url, l.safe]));
  const parts: ReactNode[] = [];
  m.body.split(URL_RE).forEach((chunk, i) => {
    if (i % 2 === 1) {
      parts.push(safe.get(chunk) === false
        ? <span key={i} className="rounded bg-down/15 px-1 text-down" title="Blocked: this link looks unsafe">[link removed]</span>
        : <a key={i} href={chunk} target="_blank" rel="noopener noreferrer nofollow ugc" className="text-info underline">{chunk}</a>);
    } else {
      chunk.split(/(@[\w.-]{2,40})/g).forEach((t, j) => parts.push(t.startsWith("@")
        ? <span key={`${i}-${j}`} className={clsx("rounded px-0.5", t.slice(1).toLowerCase() === me.toLowerCase() ? "bg-warn/20 text-warn" : "text-info")}>{t}</span>
        : <span key={`${i}-${j}`}>{t}</span>));
    }
  });
  return <div className="whitespace-pre-wrap break-words text-sm">{parts}</div>;
}

function RoleTag({ a }: { a: Author }) {
  if (a.role === "member") return null;
  return <span className={clsx("rounded px-1 text-[10px] font-bold uppercase", a.role === "owner" ? "bg-lock/20 text-lock" : a.role === "admin" ? "bg-down/15 text-down" : "bg-info/15 text-info")}>{a.role}</span>;
}

function ModTools({ m, onClose }: { m: Msg; onClose: () => void }) {
  const [minutes, setMinutes] = useState(60);
  const [reason, setReason] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const act = async (action: "mute" | "kick" | "ban") => {
    setErr(null);
    try { await post(`/api/mod/users/${m.user.id}/${action}`, { minutes, reason, message_id: m.id }); setDone(`${m.user.name}: ${action} applied.`); }
    catch (e) { setErr((e as Error).message); }
  };
  return (
    <Modal open title={`Moderate ${m.user.name}`} onClose={onClose}>
      <div className="space-y-3 text-sm">
        <div><label className="label" htmlFor="mod-reason">Reason (shown in the mod log)</label><input id="mod-reason" className="input" value={reason} onChange={(e) => setReason(e.target.value)} /></div>
        <div><label className="label" htmlFor="mod-min">Duration for mute (minutes)</label><input id="mod-min" type="number" className="input num" value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} /></div>
        <ErrorBox error={err} />
        {done && <p className="text-up">{done}</p>}
        <div className="flex flex-wrap gap-2">
          <button className="btn-ghost" onClick={() => void act("mute")}>Mute</button>
          <button className="btn-ghost" onClick={() => void act("kick")}>Kick (sign out)</button>
          <button className="btn-danger" onClick={() => void act("ban")}>Ban</button>
        </div>
      </div>
    </Modal>
  );
}

export default function ChatPage() {
  const { channel } = useParams();
  const nav = useNavigate();
  const { user, can } = useAuth();
  const mod = can("moderator");
  const chans = useApi<{ channels: Channel[] }>("/api/chat/channels");
  const current = channel ?? chans.data?.channels[0]?.slug ?? null;
  const ch = chans.data?.channels.find((c) => c.slug === current) ?? null;
  const [msgs, setMsgs] = useState<Msg[] | null>(null);
  const [pins, setPins] = useState<Msg[]>([]);
  const [more, setMore] = useState(false);
  const [text, setText] = useState("");
  const [reply, setReply] = useState<Msg | null>(null);
  const [editing, setEditing] = useState<Msg | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [cooldown, setCooldown] = useState(0);
  const [modFor, setModFor] = useState<Msg | null>(null);
  const [showPins, setShowPins] = useState(false);
  const bottom = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const load = useCallback(async (before?: number) => {
    if (!current) return;
    const r = await get<{ messages: Msg[]; pins: Msg[]; has_more: boolean }>(`/api/chat/${current}/messages?limit=50${before ? `&before=${before}` : ""}`);
    setMsgs((old) => (before && old ? [...r.messages, ...old] : r.messages));
    setPins(r.pins);
    setMore(r.has_more);
    if (!before) { requestAnimationFrame(() => bottom.current?.scrollIntoView()); if (r.messages.length) void post(`/api/chat/${current}/read`, { last_id: r.messages[r.messages.length - 1].id }).catch(() => undefined); }
  }, [current]);

  useEffect(() => {
    if (!channel && current) nav(`/chat/${current}`, { replace: true });
  }, [channel, current, nav]);

  useEffect(() => {
    if (!current) return;
    setMsgs(null); setReply(null); setEditing(null); setErr(null);
    void load().catch((e) => setErr(e.message));
    const topic = `chat:${current}`;
    live.subscribe([topic]);
    const off = live.on("chat", (d: ChatEvent) => {
      if (d.channel !== current) return;
      setMsgs((old) => {
        if (!old) return old;
        if (d.event === "message") {
          if (old.some((x) => x.id === d.message.id)) return old;
          requestAnimationFrame(() => bottom.current?.scrollIntoView({ behavior: "smooth" }));
          return [...old, d.message];
        }
        return old.map((x) => (x.id === d.message.id ? d.message : x));
      });
      if (d.event === "pin") setPins((p) => (d.message.pinned ? [d.message, ...p.filter((x) => x.id !== d.message.id)] : p.filter((x) => x.id !== d.message.id)));
    });
    return () => { off(); live.unsubscribe([topic]); };
  }, [current, load]);

  useEffect(() => { if (cooldown <= 0) return; const t = window.setTimeout(() => setCooldown((c) => c - 1), 1000); return () => window.clearTimeout(t); }, [cooldown]);

  const send = async () => {
    const body = text.trim();
    if (!body || !current) return;
    setErr(null);
    try {
      if (editing) {
        const m = await put<Msg>(`/api/chat/messages/${editing.id}`, { body });
        setMsgs((old) => old?.map((x) => (x.id === m.id ? m : x)) ?? old);
        setEditing(null);
      } else {
        // Show the server's copy at once; the live event for it is de-duplicated by id.
        const m = await post<Msg>(`/api/chat/${current}/messages`, { body, reply_to: reply?.id ?? null });
        setMsgs((old) => (old && !old.some((x) => x.id === m.id) ? [...old, m] : old));
        requestAnimationFrame(() => bottom.current?.scrollIntoView({ behavior: "smooth" }));
        setReply(null);
        if (ch?.slowmode_s && !mod) setCooldown(ch.slowmode_s);
      }
      setText("");
    } catch (e) { setErr((e as Error).message); }
  };
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void send(); } if (e.key === "Escape") { setReply(null); setEditing(null); } };
  const upload = async (f: File) => {
    if (!current) return;
    setErr(null);
    const form = new FormData(); form.append("file", f);
    try {
      const up = await api<{ id: string }>("/api/chat/uploads", { form });
      const m = await post<Msg>(`/api/chat/${current}/messages`, { body: text.trim() || "(image)", reply_to: reply?.id ?? null, upload_id: up.id });
      setMsgs((old) => (old && !old.some((x) => x.id === m.id) ? [...old, m] : old));
      setText(""); setReply(null);
    }
    catch (e) { setErr((e as Error).message); }
  };
  const canPost = !!ch && ch.can_post && cooldown <= 0;
  const grouped = useMemo(() => msgs ?? [], [msgs]);

  return (
    <div className="grid h-[calc(100vh-9rem)] gap-3 md:grid-cols-[200px_1fr]">
      <aside className="hidden flex-col gap-1 overflow-auto md:flex" aria-label="Channels">
        {(chans.data?.channels ?? []).map((c) => (
          <Link key={c.slug} to={`/chat/${c.slug}`} className={clsx("flex items-center justify-between rounded-md px-2 py-1.5 text-sm", c.slug === current ? "bg-panel2 text-fg" : "text-muted hover:text-fg")}>
            <span># {c.name}</span>{c.unread > 0 && c.slug !== current && <span className="rounded-full bg-info px-1.5 text-[10px] text-ink">{c.unread}</span>}
          </Link>
        ))}
        <p className="mt-auto p-2 text-[11px] text-muted">Staff will never message you asking for passwords, seed phrases, private keys or payments. Report anyone who does.</p>
      </aside>
      <section className="card flex min-h-0 flex-col p-0">
        <header className="flex items-center gap-2 border-b border-line px-3 py-2">
          <select aria-label="Channel" className="input w-auto md:hidden" value={current ?? ""} onChange={(e) => nav(`/chat/${e.target.value}`)}>
            {(chans.data?.channels ?? []).map((c) => <option key={c.slug} value={c.slug}># {c.name}</option>)}
          </select>
          <div className="hidden md:block"><div className="font-semibold"># {ch?.name}</div><div className="text-xs text-muted">{ch?.description}</div></div>
          <div className="ml-auto flex items-center gap-2 text-xs text-muted">
            {ch?.slowmode_s ? <span title="Slow mode">🐢 {ch.slowmode_s}s</span> : null}
            <button className="btn-ghost px-2 py-1 text-xs" onClick={() => setShowPins(true)}>📌 {pins.length}</button>
          </div>
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto px-3 py-2" aria-live="polite">
          {err && <ErrorBox error={err} />}
          {!msgs ? <div className="flex justify-center p-6"><Spinner /></div> : (
            <>
              {more && <button className="mx-auto mb-2 block text-xs text-info" onClick={() => void load(msgs[0]?.id)}>Load earlier messages</button>}
              {grouped.length === 0 && <p className="p-6 text-center text-sm text-muted">No messages yet. Say hi 👋</p>}
              <ul className="space-y-3">
                {grouped.map((m) => (
                  <li key={m.id} tabIndex={0} aria-label={`Message from ${m.user.name}`}
                    className={clsx("group relative rounded-md px-2 py-1 outline-none hover:bg-panel2 focus-within:bg-panel2", m.pinned && "border-l-2 border-warn")}>
                    {m.reply_to && <div className="mb-0.5 truncate text-[11px] text-muted">↪ {m.reply_to.user}: {m.reply_to.body}</div>}
                    <div className="flex items-baseline gap-2">
                      {(m.user.role === "bot" || m.user.role === "owner") && (
                        <img src={m.user.role === "bot" ? "/brand/crackerbot-256.webp" : "/brand/captain-polly-256.webp"} alt="" width={20} height={20}
                             className="h-5 w-5 self-center rounded" loading="lazy" />
                      )}
                      <span className={clsx("text-sm font-semibold", m.user.role === "bot" && "text-cyan", m.user.role === "owner" && "text-gold")}>{m.user.name}</span>
                      {m.user.staff_badge && <span title="Verified PolyCracker staff" className="text-info">✔</span>}
                      <RoleTag a={m.user} />
                      <span className="text-[11px] text-muted">{new Date(m.created_at).toLocaleString(undefined, { hour12: true })}{m.edited_at && " (edited)"}</span>
                    </div>
                    {m.deleted ? <div className="text-sm italic text-muted">message deleted</div> : <Body m={m} me={user?.display_name ?? ""} />}
                    {m.attachments.map((a) => <img key={a.id} src={a.url} alt="Uploaded image" loading="lazy" width={a.w} height={a.h} className="mt-1 max-h-72 w-auto max-w-full rounded-md border border-line" />)}
                    {m.reactions.length > 0 && (
                      <div className="mt-1 flex flex-wrap gap-1">
                        {m.reactions.map((r) => <button key={r.emoji} onClick={() => void post(`/api/chat/messages/${m.id}/react`, { emoji: r.emoji })} className={clsx("rounded-full border px-1.5 text-xs", r.me ? "border-info bg-info/10" : "border-line")}>{r.emoji} {r.count}</button>)}
                      </div>
                    )}
                    {!m.deleted && (
                      <div className="absolute -top-3 right-2 hidden gap-0.5 rounded-md border border-line bg-panel p-0.5 text-xs shadow group-hover:flex group-focus-within:flex">
                        {EMOJI.slice(0, 3).map((e) => <button key={e} className="px-1" aria-label={`React ${e}`} onClick={() => void post(`/api/chat/messages/${m.id}/react`, { emoji: e })}>{e}</button>)}
                        <button className="px-1" onClick={() => { setReply(m); setEditing(null); }}>Reply</button>
                        {m.user.id === user?.id && <button className="px-1" onClick={() => { setEditing(m); setReply(null); setText(m.body); }}>Edit</button>}
                        {(m.user.id === user?.id || mod) && <button className="px-1 text-down" onClick={async () => { await del(`/api/chat/messages/${m.id}`); setMsgs((old) => old?.map((x) => (x.id === m.id ? { ...x, deleted: true, body: "" } : x)) ?? old); }}>Delete</button>}
                        {mod && <button className="px-1" onClick={() => void post(`/api/chat/messages/${m.id}/pin`, {})}>{m.pinned ? "Unpin" : "Pin"}</button>}
                        {mod && m.user.id !== user?.id && <button className="px-1" onClick={() => setModFor(m)}>Mod</button>}
                        {m.user.id !== user?.id && <button className="px-1" onClick={async () => { const reason = window.prompt("Why are you reporting this message?") ?? ""; if (reason) await post(`/api/chat/messages/${m.id}/report`, { reason }); }}>Report</button>}
                      </div>
                    )}
                  </li>
                ))}
              </ul>
              <div ref={bottom} />
            </>
          )}
        </div>
        <footer className="border-t border-line p-2">
          {(reply || editing) && (
            <div className="mb-1 flex items-center justify-between rounded bg-panel2 px-2 py-1 text-xs text-muted">
              <span className="truncate">{editing ? "Editing your message" : `Replying to ${reply!.user.name}: ${reply!.body}`}</span>
              <button aria-label="Cancel" onClick={() => { setReply(null); setEditing(null); setText(""); }}>✕</button>
            </div>
          )}
          {ch && !ch.can_post ? <p className="p-2 text-center text-xs text-muted">{ch.read_only ? "Only staff can post here." : "You can't post right now."}</p> : (
            <div className="flex items-end gap-2">
              <button className="btn-ghost px-2" aria-label="Attach image" onClick={() => fileRef.current?.click()} disabled={!canPost}>🖼</button>
              <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/webp,image/gif" className="hidden" onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) void upload(f); }} />
              <textarea aria-label="Message" className="input max-h-40 min-h-[40px] flex-1 resize-y" rows={1} maxLength={2000} value={text} onChange={(e) => setText(e.target.value)} onKeyDown={onKey}
                placeholder={cooldown > 0 ? `Slow mode: wait ${cooldown}s` : `Message #${ch?.name ?? ""}`} disabled={!canPost} />
              <button className="btn-primary" onClick={() => void send()} disabled={!canPost || !text.trim()}>Send</button>
            </div>
          )}
        </footer>
      </section>
      {modFor && <ModTools m={modFor} onClose={() => setModFor(null)} />}
      <Modal open={showPins} title="Pinned messages" onClose={() => setShowPins(false)}>
        {pins.length === 0 ? <p className="text-sm text-muted">Nothing pinned.</p> : <ul className="space-y-2">{pins.map((m) => <li key={m.id} className="rounded border border-line p-2"><div className="text-xs font-semibold">{m.user.name}</div><Body m={m} me={user?.display_name ?? ""} /></li>)}</ul>}
      </Modal>
    </div>
  );
}
