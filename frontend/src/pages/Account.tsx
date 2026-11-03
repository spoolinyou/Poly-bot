import { startRegistration } from "@simplewebauthn/browser";
import QRCode from "qrcode";
import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Card, ErrorBox, Spinner } from "../components/ui";
import { del, post, put } from "../lib/api";
import { useAuth, type User } from "../lib/auth";
import { ago } from "../lib/format";
import { useApi } from "../lib/hooks";

type Sess = { id: string; created_at: string; last_seen: string; ip: string; user_agent: string; current: boolean };
type Passkey = { id: number; name: string; created_at: string; last_used: string | null };

function TwoFactor() {
  const { user, setUser } = useAuth();
  const [params] = useSearchParams();
  const [setup, setSetup] = useState<{ secret: string; qr: string } | null>(null);
  const [code, setCode] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const start = async () => {
    setErr(null);
    try {
      const r = await post<{ secret: string; otpauth_uri: string }>("/api/auth/totp/setup", {});
      setSetup({ secret: r.secret, qr: await QRCode.toDataURL(r.otpauth_uri, { margin: 1, width: 200 }) });
    } catch (e) { setErr((e as Error).message); }
  };
  useEffect(() => { if (params.get("setup2fa") && user && !user.totp_enabled) void start(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);
  const enable = async () => {
    setBusy(true); setErr(null);
    try { const r = await post<{ user: User }>("/api/auth/totp/enable", { code: code.replace(/\s/g, "") }); setUser(r.user); setSetup(null); setCode(""); }
    catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };
  const disable = async () => {
    const c = window.prompt("Enter a current 2FA code to turn 2FA off");
    if (!c) return;
    try { const r = await post<{ user: User }>("/api/auth/totp/disable", { code: c }); setUser(r.user); } catch (e) { setErr((e as Error).message); }
  };
  if (!user) return null;
  return (
    <Card title="Two-factor authentication (2FA)">
      {user.totp_enabled ? (
        <div className="space-y-2 text-sm">
          <p className="text-up">✓ 2FA is on. You'll enter a code from your authenticator app when you sign in and before admin actions.</p>
          {user.role === "member" || user.role === "moderator" ? <button className="btn-ghost text-xs" onClick={() => void disable()}>Turn off 2FA</button> : <p className="text-xs text-muted">Required for owners and admins, so it can't be turned off.</p>}
        </div>
      ) : setup ? (
        <div className="space-y-3 text-sm">
          <ol className="list-decimal space-y-1 pl-5 text-muted">
            <li>Open an authenticator app (Google Authenticator, 1Password, Authy…).</li>
            <li>Scan this QR code, or type the key below.</li>
            <li>Enter the 6-digit code it shows.</li>
          </ol>
          <img src={setup.qr} alt="2FA QR code" className="rounded bg-white p-2" width={200} height={200} />
          <p className="num break-all text-xs">Key: <span className="select-all font-mono">{setup.secret}</span></p>
          <div className="flex gap-2">
            <input aria-label="6-digit code" className="input num w-40 text-center tracking-[0.3em]" inputMode="numeric" autoComplete="one-time-code" maxLength={8} value={code} onChange={(e) => setCode(e.target.value)} />
            <button className="btn-primary" disabled={busy || code.replace(/\D/g, "").length < 6} onClick={() => void enable()}>Turn on 2FA</button>
          </div>
        </div>
      ) : (
        <div className="space-y-2 text-sm">
          <p className="text-muted">{user.needs_2fa_setup ? "Owners and admins must turn on 2FA before using admin tools." : "Protect your account with a code from your phone."}</p>
          <button className="btn-primary" onClick={() => void start()}>Set up 2FA</button>
        </div>
      )}
      <ErrorBox error={err} />
    </Card>
  );
}

function Passkeys() {
  const pk = useApi<{ passkeys: Passkey[] }>("/api/auth/passkeys");
  const [err, setErr] = useState<string | null>(null);
  const add = async () => {
    setErr(null);
    try {
      const optionsJSON = await post<any>("/api/auth/passkey/register/options", {});
      const credential = await startRegistration({ optionsJSON });
      const name = window.prompt("Name this passkey (e.g. 'iPhone')", "Passkey") ?? "Passkey";
      await post("/api/auth/passkey/register/verify", { credential, name });
      pk.reload();
    } catch (e) { setErr((e as Error).message); }
  };
  return (
    <Card title="Passkeys" actions={<button className="btn-ghost px-2 py-1 text-xs" onClick={() => void add()}>Add a passkey</button>}>
      <p className="mb-2 text-xs text-muted">Sign in with Face ID, Touch ID, Windows Hello or a security key — phishing-resistant, and it counts as two factors.</p>
      {!pk.data ? <Spinner /> : pk.data.passkeys.length === 0 ? <p className="text-sm text-muted">No passkeys yet.</p> : (
        <ul className="space-y-1 text-sm">
          {pk.data.passkeys.map((p) => (
            <li key={p.id} className="flex items-center justify-between border-t border-line pt-1">
              <span>{p.name} <span className="text-xs text-muted">added {ago(p.created_at)}{p.last_used ? ` · used ${ago(p.last_used)}` : ""}</span></span>
              <button className="text-xs text-down" onClick={async () => { await del(`/api/auth/passkeys/${p.id}`); pk.reload(); }}>Remove</button>
            </li>
          ))}
        </ul>
      )}
      <ErrorBox error={err} />
    </Card>
  );
}

function Password() {
  const [oldPw, setOld] = useState("");
  const [newPw, setNew] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  return (
    <Card title="Password">
      <form className="grid gap-2 sm:grid-cols-3" onSubmit={async (e) => {
        e.preventDefault(); setErr(null); setMsg(null);
        try { await post("/api/auth/password", { old_password: oldPw, new_password: newPw }); setMsg("Password changed. Your other devices were signed out."); setOld(""); setNew(""); }
        catch (x) { setErr((x as Error).message); }
      }}>
        <input aria-label="Current password" className="input" type="password" autoComplete="current-password" placeholder="Current password" value={oldPw} onChange={(e) => setOld(e.target.value)} required />
        <input aria-label="New password" className="input" type="password" autoComplete="new-password" placeholder="New password (10+ characters)" minLength={10} value={newPw} onChange={(e) => setNew(e.target.value)} required />
        <button className="btn-primary">Change password</button>
      </form>
      {msg && <p className="mt-2 text-sm text-up">{msg}</p>}
      <ErrorBox error={err} />
    </Card>
  );
}

function Sessions() {
  const { logout } = useAuth();
  const nav = useNavigate();
  const s = useApi<{ sessions: Sess[] }>("/api/auth/sessions");
  return (
    <Card title="Where you're signed in" actions={<button className="btn-danger px-2 py-1 text-xs" onClick={async () => { await post("/api/auth/logout-all", {}); await logout(); nav("/login"); }}>Sign out everywhere</button>}>
      {!s.data ? <Spinner /> : (
        <ul className="space-y-1 text-xs">
          {s.data.sessions.map((x) => (
            <li key={x.id} className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-1">
              <span className="min-w-0 flex-1 truncate" title={x.user_agent}>{x.current && <strong className="text-up">This device · </strong>}{x.user_agent || "Unknown browser"}</span>
              <span className="text-muted">{x.ip} · active {ago(x.last_seen)}</span>
              {!x.current && <button className="text-down" onClick={async () => { await del(`/api/auth/sessions/${x.id}`); s.reload(); }}>End</button>}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

export default function AccountPage() {
  const { user, setUser } = useAuth();
  const [name, setName] = useState(user?.display_name ?? "");
  const [msg, setMsg] = useState<string | null>(null);
  if (!user) return null;
  return (
    <div className="space-y-4">
      <h1 className="text-lg font-semibold">Account & security</h1>
      <Card title="Profile">
        <div className="grid gap-3 text-sm sm:grid-cols-2">
          <div>
            <label className="label" htmlFor="dn">Display name (shown in chat)</label>
            <div className="flex gap-2">
              <input id="dn" className="input" value={name} minLength={2} maxLength={40} onChange={(e) => setName(e.target.value)} />
              <button className="btn-ghost" disabled={name.trim() === user.display_name || name.trim().length < 2} onClick={async () => { const r = await put<{ user: User }>("/api/auth/profile", { display_name: name.trim() }); setUser(r.user); setMsg("Saved."); }}>Save</button>
            </div>
          </div>
          <div className="text-xs text-muted">
            <p>{user.email} {user.email_verified ? <span className="text-up">verified</span> : <button className="text-info underline" onClick={async () => { const r = await post<{ message: string }>("/api/auth/verify-email/resend", {}); setMsg(r.message); }}>verify email</button>}</p>
            <p className="mt-1">Role: {user.role} · Plan: {user.plan}</p>
          </div>
        </div>
        {msg && <p className="mt-2 text-xs text-info">{msg}</p>}
      </Card>
      <TwoFactor />
      <Passkeys />
      <Password />
      <Sessions />
    </div>
  );
}
