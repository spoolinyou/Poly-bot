import clsx from "clsx";
import { useEffect, useState, type ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import { post } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useApi, useLive, useWsStatus } from "../lib/hooks";
import { live } from "../lib/ws";
import { Wordmark } from "./Brand";
import { Fit } from "./ui";

type Feeds = { feeds: { feed: string; status: string; required: boolean; age_ms: number | null; latency_ms: number | null }[] };
type Notif = { id: number; ts: string; kind: string; title: string; body: string; link: string; read: boolean };

const NAV: { to: string; label: string; role?: "moderator" | "admin" }[] = [
  { to: "/grid", label: "Live" },
  { to: "/calls", label: "Calls" },
  { to: "/review", label: "Review" },
  { to: "/board", label: "My board" },
  { to: "/performance", label: "Performance" },
  { to: "/strategies", label: "Strategies" },
  { to: "/squawk", label: "SquawkBot" },
  { to: "/chat", label: "Chat" },
  { to: "/bot", label: "Bot", role: "admin" },
  { to: "/settings", label: "Settings", role: "admin" },
  { to: "/owner", label: "Owner", role: "admin" },
  { to: "/backtest", label: "Backtest", role: "admin" },
  { to: "/admin", label: "Admin", role: "moderator" },
];

function FeedPill() {
  const feeds = useLive<Feeds>("feeds", "feeds", "/api/live/feeds");
  const ws = useWsStatus();
  const required = (feeds?.feeds ?? []).filter((f) => f.required);
  const bad = required.filter((f) => f.status !== "ok");
  const ok = ws === "open" && required.length > 0 && bad.length === 0;
  return (
    <Link to="/grid#feeds" title={bad.length ? `Stale: ${bad.map((f) => f.feed).join(", ")}` : "All required feeds live"}
      className={clsx("flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[10px] uppercase tracking-[0.08em]", ok ? "border-up/30 text-up" : "border-warn/40 text-warn")}>
      <span className={clsx("relative h-1.5 w-1.5 rounded-full", ok ? "bg-up" : "bg-warn animate-pulse")}>
        {ok && <span className="absolute inset-0 animate-ping rounded-full bg-up/60" />}
      </span>
      <span className="hidden sm:inline"><Fit widest={["reconnecting", "8 feeds stale"]}>{ws !== "open" ? "reconnecting" : ok ? "live" : `${bad.length} feed${bad.length === 1 ? "" : "s"} stale`}</Fit></span>
      <span className="sm:hidden"><Fit widest={["offline", "8 stale"]}>{ws !== "open" ? "offline" : ok ? "live" : `${bad.length} stale`}</Fit></span>
    </Link>
  );
}

function Bell() {
  const { data, reload } = useApi<{ notifications: Notif[]; unread: number }>("/api/notifications");
  const [open, setOpen] = useState(false);
  useEffect(() => { live.subscribe(["notice"]); return live.on("notice", () => reload()); }, [reload]);
  return (
    <div className="relative">
      <button className="icon-btn relative" aria-label="Notifications" onClick={() => setOpen(!open)}>
        <Icon d="M6 8a6 6 0 1 1 12 0c0 7 3 8 3 8H3s3-1 3-8M10.3 21a1.94 1.94 0 0 0 3.4 0" />
        {data && data.unread > 0 && <span className="num absolute -right-0.5 -top-0.5 min-w-4 rounded-full bg-down px-1 text-center text-[9px] leading-4 text-white">{data.unread}</span>}
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-2 w-80 max-w-[90vw] card bg-panel p-2 shadow-2xl shadow-black/50">
          <div className="mb-2 flex items-center justify-between px-1">
            <span className="eyebrow">Notifications</span>
            <button className="font-mono text-[10px] uppercase tracking-[0.08em] text-muted hover:text-fg" onClick={async () => { await post("/api/notifications/read", {}); reload(); }}>Mark all read</button>
          </div>
          <ul className="max-h-80 space-y-1 overflow-auto">
            {(data?.notifications ?? []).length === 0 && <li className="p-2 text-xs text-muted">No notifications.</li>}
            {(data?.notifications ?? []).map((n) => (
              <li key={n.id} className={clsx("rounded-md p-2 text-xs", !n.read && "bg-panel2")}>
                <div className="font-medium">{n.title}</div>
                {n.body && <div className="text-muted">{n.body}</div>}
                {n.link && <Link className="text-fg underline underline-offset-2" to={n.link} onClick={() => setOpen(false)}>Open</Link>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/** A 24-px line icon (stroke follows the text colour). */
export function Icon({ d, size = 16 }: { d: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.6}
         strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d={d} /></svg>
  );
}
const SUN = "M12 3v1.5M12 19.5V21M4.2 4.2l1 1M18.8 18.8l1 1M3 12h1.5M19.5 12H21M4.2 19.8l1-1M18.8 5.2l1-1M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0";
const MOON = "M20.5 14.5A8.5 8.5 0 1 1 9.5 3.5a7 7 0 0 0 11 11Z";

export function Layout({ children }: { children: ReactNode }) {
  const { user, can, logout } = useAuth();
  const loc = useLocation();
  const [menu, setMenu] = useState(false);       // account menu (desktop)
  const [sheet, setSheet] = useState(false);     // full-screen menu (phones)
  const [staff, setStaff] = useState(false);     // staff pages menu (desktop)
  const [dark, setDark] = useState(() => localStorageGet("theme") !== "light");
  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
    localStorageSet("theme", dark ? "dark" : "light");
  }, [dark]);
  useEffect(() => { setMenu(false); setSheet(false); setStaff(false); }, [loc.pathname]);
  useEffect(() => {
    document.body.style.overflow = sheet ? "hidden" : "";
    return () => { document.body.style.overflow = ""; };
  }, [sheet]);
  const nav = NAV.filter((n) => !n.role || can(n.role));
  const initials = (user?.display_name ?? "?").trim().slice(0, 1).toUpperCase();
  return (
    <div className="min-h-screen">
      <header className="sticky top-0 z-30 border-b border-line bg-ink/75 backdrop-blur-xl">
        <div className="mx-auto flex h-14 max-w-7xl items-center gap-3 px-3 sm:px-4 xl:gap-4">
          <Link to="/grid" aria-label="PolyCracker home" className="shrink-0"><Wordmark size={24} /></Link>
          <nav className="hidden items-center gap-0.5 xl:flex" aria-label="Main">
            {nav.filter((n) => !n.role).map((n) => (
              <NavLink key={n.to} to={n.to} className={({ isActive }) => clsx(
                "flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-1 font-mono text-[10.5px] uppercase tracking-[0.08em] transition xl:px-2.5",
                isActive ? "text-fg" : "text-muted hover:text-fg")}>
                {({ isActive }) => <><span aria-hidden className={clsx("h-1 w-1 rounded-full", isActive ? "bg-up" : "bg-transparent")} />{n.label}</>}
              </NavLink>
            ))}
            {nav.some((n) => n.role) && (
              <div className="relative">
                <button className={clsx("flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-1 font-mono text-[10.5px] uppercase tracking-[0.08em]",
                                        nav.some((n) => n.role && loc.pathname.startsWith(n.to)) ? "text-fg" : "text-muted hover:text-fg")}
                        onClick={() => setStaff(!staff)} aria-expanded={staff} aria-label="Staff pages">
                  <span aria-hidden className={clsx("h-1 w-1 rounded-full", nav.some((n) => n.role && loc.pathname.startsWith(n.to)) ? "bg-up" : "bg-transparent")} />
                  Staff <span aria-hidden className="text-faint">▾</span>
                </button>
                {staff && (
                  <div className="absolute left-0 z-40 mt-2 w-48 card bg-panel p-1.5 shadow-2xl shadow-black/50">
                    {nav.filter((n) => n.role).map((n) => <MenuLink key={n.to} to={n.to}>{n.label}</MenuLink>)}
                  </div>
                )}
              </div>
            )}
          </nav>
          <div className="ml-auto flex shrink-0 items-center gap-1.5 sm:gap-2">
            <FeedPill />
            <Bell />
            <button className="icon-btn hidden sm:inline-flex" aria-label="Toggle dark mode" onClick={() => setDark(!dark)}><Icon d={dark ? SUN : MOON} /></button>
            <div className="relative hidden xl:block">
              <button className="flex items-center gap-2 rounded-full border border-line2 py-0.5 pl-0.5 pr-3 text-[13px] hover:border-fg/40" onClick={() => setMenu(!menu)} aria-label="Account menu">
                <span className="grid h-7 w-7 place-items-center rounded-full bg-fg text-[12px] font-semibold text-ink">{initials}</span>
                <span className="max-w-24 truncate">{user?.display_name}</span>{user?.staff_badge && <span title="Verified staff" className="text-info">✔</span>}
              </button>
              {menu && (
                <div className="absolute right-0 z-40 mt-2 w-60 card bg-panel p-1.5 text-sm shadow-2xl shadow-black/50">
                  <div className="px-2.5 pb-2 pt-1.5"><div className="truncate text-[13px]">{user?.email}</div><div className="eyebrow mt-0.5">{user?.role}</div></div>
                  <div className="h-px bg-line" />
                  <MenuLink to="/account">Account & security</MenuLink>
                  <MenuLink to="/plans">Plans</MenuLink>
                  <button className="block w-full rounded-md px-2.5 py-2 text-left text-down hover:bg-panel2" onClick={() => void logout()}>Sign out</button>
                </div>
              )}
            </div>
            <button className="flex items-center gap-2 rounded-full border border-line2 px-3 py-1.5 font-mono text-[10.5px] uppercase tracking-[0.08em] xl:hidden"
                    onClick={() => setSheet(true)} aria-label="Open menu" aria-expanded={sheet}>
              Menu <span aria-hidden className="flex flex-col gap-[3px]"><span className="h-px w-3 bg-fg" /><span className="h-px w-3 bg-fg" /></span>
            </button>
          </div>
        </div>
        {user?.needs_2fa_setup && (
          <div className="border-t border-warn/20 bg-warn/[0.07] px-3 py-1.5 text-center text-xs text-warn">
            Owners and admins must turn on 2FA. <Link className="underline" to="/account">Set it up now</Link>.
          </div>
        )}
      </header>
      {sheet && (
        <div className="fixed inset-0 z-50 flex flex-col bg-ink/95 backdrop-blur-xl xl:hidden" role="dialog" aria-modal="true" aria-label="Menu">
          <div className="flex h-14 items-center justify-between border-b border-line px-4">
            <Wordmark size={26} />
            <button className="flex items-center gap-2 rounded-full border border-line2 px-3 py-1.5 font-mono text-[10.5px] uppercase tracking-[0.08em]" onClick={() => setSheet(false)} aria-label="Close menu">
              Close <span aria-hidden>✕</span>
            </button>
          </div>
          <nav className="flex-1 overflow-auto px-4 py-4" aria-label="Main">
            {nav.map((n, i) => (
              <NavLink key={n.to} to={n.to} className={({ isActive }) => clsx(
                "flex items-baseline gap-4 border-b border-line py-3 text-[26px] font-medium tracking-[-0.02em]",
                isActive ? "text-fg" : "text-muted")}>
                <span className="num w-6 text-[11px] text-faint">{String(i + 1).padStart(2, "0")}</span>{n.label}
              </NavLink>
            ))}
            <div className="mt-6 grid grid-cols-2 gap-2 text-sm">
              <Link to="/account" className="btn-ghost justify-start">Account</Link>
              <Link to="/plans" className="btn-ghost justify-start">Plans</Link>
              <button className="btn-ghost justify-start" onClick={() => setDark(!dark)}><Icon d={dark ? SUN : MOON} />{dark ? "Light mode" : "Dark mode"}</button>
              <button className="btn-ghost justify-start text-down" onClick={() => void logout()}>Sign out</button>
            </div>
            <p className="eyebrow mt-6 truncate">{user?.email} · {user?.role}</p>
          </nav>
        </div>
      )}
      <main className="mx-auto max-w-7xl px-3 py-4 sm:px-4 sm:py-6">{children}</main>
      <footer className="mx-auto mt-6 flex max-w-7xl flex-wrap items-center justify-between gap-2 border-t border-line px-4 pb-10 pt-5">
        <span className="caption">Not financial advice · past performance doesn't guarantee results · PolyCracker never trades members' money</span>
        <span className="flex gap-4 font-mono text-[10px] uppercase tracking-[0.08em] text-muted">
          <Link className="hover:text-fg" to="/legal/terms">Terms</Link><Link className="hover:text-fg" to="/legal/privacy">Privacy</Link>
          <Link className="hover:text-fg" to="/legal/disclaimer">Disclaimer</Link>
        </span>
      </footer>
    </div>
  );
}

function MenuLink({ to, children }: { to: string; children: ReactNode }) {
  return <Link to={to} className="block rounded-md px-2.5 py-2 hover:bg-panel2">{children}</Link>;
}

function localStorageGet(k: string): string | null {
  try { return window.localStorage.getItem(k); } catch { return null; }
}
function localStorageSet(k: string, v: string) {
  try { window.localStorage.setItem(k, v); } catch { /* private mode */ }
}
