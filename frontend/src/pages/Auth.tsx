import { startAuthentication } from "@simplewebauthn/browser";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ErrorBox, Spinner } from "../components/ui";
import { get, post } from "../lib/api";
import { useAuth, type User } from "../lib/auth";
import { Logo } from "../components/Brand";

type AuthResp = { user: User; mfa_required?: boolean };
type PublicSettings = { app_name: string; open_signup: boolean; email_enabled: boolean };

/** The rising curve behind the sign-in pages: a thin line with three glowing points (decoration). */
function Curve() {
  return (
    <svg aria-hidden className="pointer-events-none absolute inset-0 h-full w-full" viewBox="0 0 1000 1000" preserveAspectRatio="xMidYMid slice">
      <defs>
        <radialGradient id="glow"><stop offset="0" stopColor="var(--color-up)" stopOpacity="0.9" /><stop offset="1" stopColor="var(--color-up)" stopOpacity="0" /></radialGradient>
      </defs>
      <path d="M -20 1040 C 220 900, 260 640, 420 600 S 600 560, 660 380 S 820 150, 1040 60" fill="none" stroke="var(--color-fg)" strokeOpacity="0.16" strokeWidth="1.2" />
      <path d="M 420 600 S 600 560, 660 380" fill="none" stroke="var(--color-fg)" strokeOpacity="0.35" strokeWidth="1.2" strokeDasharray="3 6" />
      {[[420, 600], [660, 380], [880, 170]].map(([x, y], i) => (
        <g key={i}><circle cx={x} cy={y} r={26} fill="url(#glow)" opacity={0.25} /><circle cx={x} cy={y} r={3.5} fill="var(--color-fg)" opacity={0.85} /></g>
      ))}
    </svg>
  );
}

function Shell({ title, children, footer }: { title: string; children: ReactNode; footer?: ReactNode }) {
  return (
    <div className="relative flex min-h-screen flex-col items-center justify-center overflow-hidden px-4 py-10">
      <Curve />
      <div className="relative w-full max-w-sm">
        <Link to="/grid" className="mx-auto mb-8 block w-fit" aria-label="PolyCracker home">
          <Logo kind="polycracker" size={120} className="ring-1 ring-line2 shadow-[0_0_80px_-20px_rgb(143_227_76/0.45)]" />
        </Link>
        <div className="eyebrow mb-2 text-center">PolyCracker · members</div>
        <h1 className="page-title mb-6 text-center">{title}</h1>
        <div className="card bg-panel/90 p-5 backdrop-blur">{children}</div>
        {footer && <div className="mt-5 text-center text-xs text-muted">{footer}</div>}
        <p className="caption mt-8 text-center">
          Not financial advice · <Link className="hover:text-fg" to="/legal/terms">Terms</Link> · <Link className="hover:text-fg" to="/legal/privacy">Privacy</Link>
        </p>
      </div>
    </div>
  );
}

function Field({ id, label, ...rest }: { id: string; label: string } & React.InputHTMLAttributes<HTMLInputElement>) {
  return (
    <div>
      <label className="label" htmlFor={id}>{label}</label>
      <input id={id} name={id} className="input" {...rest} />
    </div>
  );
}

const PASSWORD_HINT = "At least 10 characters. A passphrase of four random words works well.";

function useSubmit<T>(fn: () => Promise<T>, done: (r: T) => void) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const submit = async (e?: FormEvent) => {
    e?.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      done(await fn());
    } catch (x) {
      setErr((x as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return { busy, err, submit, setErr };
}

function safeNext(next: string | null): string {
  return next && next.startsWith("/") && !next.startsWith("//") ? next : "/grid";
}

export function Login() {
  const { setUser, user, mfaPending } = useAuth();
  const nav = useNavigate();
  const [params] = useSearchParams();
  const next = safeNext(params.get("next"));
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [pub, setPub] = useState<PublicSettings | null>(null);
  useEffect(() => { get<PublicSettings>("/api/auth/settings-public").then(setPub).catch(() => undefined); }, []);
  useEffect(() => { if (user && !mfaPending) nav(next, { replace: true }); }, [user, mfaPending, nav, next]);

  const pw = useSubmit(() => post<AuthResp>("/api/auth/login", { email, password }), (r) => {
    setUser(r.user);
    nav(r.mfa_required ? `/mfa?next=${encodeURIComponent(next)}` : next, { replace: true });
  });
  const pk = useSubmit(async () => {
    const optionsJSON = await post<any>("/api/auth/passkey/login/options", {});
    const credential = await startAuthentication({ optionsJSON });
    return post<AuthResp>("/api/auth/passkey/login/verify", { credential });
  }, (r) => { setUser(r.user); nav(next, { replace: true }); });

  return (
    <Shell title="Sign in" footer={<>No account? {pub?.open_signup ? <Link className="text-info" to="/signup">Create one</Link> : "PolyCracker is invite-only — ask the owner for an invite link."}</>}>
      <form className="space-y-3" onSubmit={pw.submit}>
        <Field id="email" label="Email" type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
        <Field id="password" label="Password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
        <ErrorBox error={pw.err || pk.err} />
        <button className="btn-primary w-full" disabled={pw.busy}>{pw.busy ? "Signing in…" : "Sign in"}</button>
      </form>
      <div className="my-3 flex items-center gap-2 text-[11px] text-muted"><span className="h-px flex-1 bg-line" />or<span className="h-px flex-1 bg-line" /></div>
      <button className="btn-ghost w-full" onClick={() => void pk.submit()} disabled={pk.busy}>{pk.busy ? "Waiting for your passkey…" : "Sign in with a passkey"}</button>
      <div className="mt-3 text-center text-xs"><Link className="text-muted underline" to="/reset">Forgot your password?</Link></div>
    </Shell>
  );
}

export function Mfa() {
  const { setUser, user, mfaPending, logout } = useAuth();
  const nav = useNavigate();
  const [params] = useSearchParams();
  const next = safeNext(params.get("next"));
  const [code, setCode] = useState("");
  useEffect(() => { if (user && !mfaPending) nav(next, { replace: true }); }, [user, mfaPending, nav, next]);
  const s = useSubmit(() => post<AuthResp>("/api/auth/mfa", { code: code.replace(/\s/g, "") }), (r) => { setUser(r.user); nav(next, { replace: true }); });
  if (!user) return <Shell title="Two-factor check"><p className="text-sm">Your session ended. <Link className="text-info" to="/login">Sign in again</Link>.</p></Shell>;
  return (
    <Shell title="Two-factor check">
      <form className="space-y-3" onSubmit={s.submit}>
        <p className="text-sm text-muted">Enter the 6-digit code from your authenticator app.</p>
        <Field id="code" label="Code" inputMode="numeric" autoComplete="one-time-code" maxLength={8} autoFocus required value={code} onChange={(e) => setCode(e.target.value)} className="input num text-center text-lg tracking-[0.3em]" />
        <ErrorBox error={s.err} />
        <button className="btn-primary w-full" disabled={s.busy || code.replace(/\D/g, "").length < 6}>Verify</button>
      </form>
      <button className="mt-3 w-full text-xs text-muted underline" onClick={() => void logout().then(() => nav("/login"))}>Use a different account</button>
    </Shell>
  );
}

function Agreement({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="flex items-start gap-2 text-xs text-muted">
      <input type="checkbox" className="mt-0.5" checked={checked} onChange={(e) => onChange(e.target.checked)} required />
      <span>I'm 18 or older and agree to the <Link className="underline" to="/legal/terms" target="_blank">Terms</Link>, <Link className="underline" to="/legal/privacy" target="_blank">Privacy Policy</Link> and <Link className="underline" to="/legal/disclaimer" target="_blank">risk disclaimer</Link>. PolyCracker shares research, not financial advice.</span>
    </label>
  );
}

export function Signup() {
  const { setUser } = useAuth();
  const nav = useNavigate();
  const [params] = useSearchParams();
  const [invite, setInvite] = useState(params.get("invite") ?? "");
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [agree, setAgree] = useState(false);
  const s = useSubmit(() => post<AuthResp>("/api/auth/signup", { email, password, display_name: name, invite }), (r) => {
    setUser(r.user);
    nav("/grid?welcome=1", { replace: true });
  });
  return (
    <Shell title="Create your account" footer={<>Already have one? <Link className="text-info" to="/login">Sign in</Link></>}>
      <form className="space-y-3" onSubmit={s.submit}>
        <Field id="invite" label="Invite code" required value={invite} onChange={(e) => setInvite(e.target.value)} placeholder="From your invite link" />
        <Field id="email" label="Email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        <Field id="name" label="Display name (shown in chat)" required minLength={2} maxLength={40} value={name} onChange={(e) => setName(e.target.value)} />
        <Field id="password" label="Password" type="password" autoComplete="new-password" required minLength={10} value={password} onChange={(e) => setPassword(e.target.value)} />
        <p className="text-[11px] text-muted">{PASSWORD_HINT}</p>
        <Agreement checked={agree} onChange={setAgree} />
        <ErrorBox error={s.err} />
        <button className="btn-primary w-full" disabled={s.busy || !agree}>Create account</button>
      </form>
    </Shell>
  );
}

export function Setup() {
  const { setUser } = useAuth();
  const nav = useNavigate();
  const [params] = useSearchParams();
  const [token, setToken] = useState(params.get("token") ?? "");
  const [name, setName] = useState("Owner");
  const [password, setPassword] = useState("");
  const [password2, setPassword2] = useState("");
  const [agree, setAgree] = useState(false);
  const [status, setStatus] = useState<{ owner_exists: boolean } | null>(null);
  useEffect(() => { get<{ owner_exists: boolean }>("/api/auth/setup-owner/status").then(setStatus).catch(() => setStatus({ owner_exists: false })); }, []);
  const s = useSubmit(async () => {
    if (password !== password2) throw new Error("The two passwords don't match.");
    return post<AuthResp>("/api/auth/setup-owner", { token, password, display_name: name });
  }, (r) => { setUser(r.user); nav("/account?setup2fa=1", { replace: true }); });
  if (!status) return <Shell title="Create the owner account"><Spinner /></Shell>;
  return (
    <Shell title="Create the owner account">
      {status.owner_exists && <p className="mb-3 rounded-md border border-warn/40 bg-warn/10 p-2 text-xs text-warn">An owner account already exists. A new setup link from “2 · Deploy backend” resets the owner's password.</p>}
      <form className="space-y-3" onSubmit={s.submit}>
        {!params.get("token") && <Field id="token" label="Setup code (from the one-time link)" required value={token} onChange={(e) => setToken(e.target.value)} />}
        <Field id="name" label="Display name" required minLength={2} maxLength={40} value={name} onChange={(e) => setName(e.target.value)} />
        <Field id="password" label="Password" type="password" autoComplete="new-password" required minLength={10} value={password} onChange={(e) => setPassword(e.target.value)} />
        <Field id="password2" label="Password again" type="password" autoComplete="new-password" required value={password2} onChange={(e) => setPassword2(e.target.value)} />
        <p className="text-[11px] text-muted">{PASSWORD_HINT} Next you'll turn on 2FA — it's required for the owner.</p>
        <Agreement checked={agree} onChange={setAgree} />
        <ErrorBox error={s.err} />
        <button className="btn-primary w-full" disabled={s.busy || !agree}>Create owner account</button>
      </form>
    </Shell>
  );
}

export function VerifyEmail() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";
  const [state, setState] = useState<"working" | "ok" | string>("working");
  useEffect(() => {
    if (!token) { setState("This link is missing its code."); return; }
    post("/api/auth/verify-email", { token }).then(() => setState("ok")).catch((e) => setState(e.message));
  }, [token]);
  return (
    <Shell title="Verify your email">
      {state === "working" ? <Spinner /> : state === "ok"
        ? <p className="text-sm">Thanks — your email is verified. <Link className="text-info" to="/grid">Open PolyCracker</Link>.</p>
        : <ErrorBox error={state} />}
    </Shell>
  );
}

export function Reset() {
  const [params] = useSearchParams();
  const token = params.get("token");
  const nav = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [sent, setSent] = useState<string | null>(null);
  const req = useSubmit(() => post<{ message: string }>("/api/auth/reset/request", { email }), (r) => setSent(r.message));
  const set = useSubmit(() => post("/api/auth/reset", { token, password }), () => nav("/login?reset=1", { replace: true }));
  if (token) {
    return (
      <Shell title="Choose a new password">
        <form className="space-y-3" onSubmit={set.submit}>
          <Field id="password" label="New password" type="password" autoComplete="new-password" required minLength={10} value={password} onChange={(e) => setPassword(e.target.value)} />
          <p className="text-[11px] text-muted">{PASSWORD_HINT} Every device will be signed out.</p>
          <ErrorBox error={set.err} />
          <button className="btn-primary w-full" disabled={set.busy}>Save password</button>
        </form>
      </Shell>
    );
  }
  return (
    <Shell title="Reset your password" footer={<Link className="text-info" to="/login">Back to sign in</Link>}>
      {sent ? <p className="text-sm">{sent}</p> : (
        <form className="space-y-3" onSubmit={req.submit}>
          <Field id="email" label="Email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          <ErrorBox error={req.err} />
          <button className="btn-primary w-full" disabled={req.busy}>Send reset link</button>
        </form>
      )}
    </Shell>
  );
}
