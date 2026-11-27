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
      className={clsx("flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs", ok ? "border-up/40 text-up" : "border-warn/50 text-warn")}>
      <span className={clsx("h-2 w-2 rounded-full", ok ? "bg-up" : "bg-warn animate-pulse")} />
      <Fit widest={["reconnecting", "8 feeds stale"]}>{ws !== "open" ? "reconnecting" : ok ? "live" : `${bad.length} feed${bad.length === 1 ? "" : "s"} stale`}</Fit>
    </Link>
  );
}

function Bell() {
  const { data, reload } = useApi<{ notifications: Notif[]; unread: number }>("/api/notifications");
  const [open, setOpen] = useState(false);
  useEffect(() => { live.subscribe(["notice"]); return live.on("notice", () => reload()); }, [reload]);
  return (
    <div className="relative">
      <button className="btn-ghost relative px-2 py-1" aria-label="Notifications" onClick={() => setOpen(!open)}>
        🔔{data && data.unread > 0 && <span className="absolute -right-1 -top-1 rounded-full bg-down px-1 text-[10px] text-ink">{data.unread}</span>}
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-2 w-80 max-w-[90vw] card p-2">
          <div className="mb-2 flex items-center justify-between px-1">
            <span className="text-xs font-semibold">Notifications</span>
            <button className="text-xs text-info" onClick={async () => { await post("/api/notifications/read", {}); reload(); }}>Mark all read</button>
          </div>
          <ul className="max-h-80 space-y-1 overflow-auto">
            {(data?.notifications ?? []).length === 0 && <li className="p-2 text-xs text-muted">No notifications.</li>}
            {(data?.notifications ?? []).map((n) => (
              <li key={n.id} className={clsx("rounded-md p-2 text-xs", !n.read && "bg-panel2")}>
                <div className="font-medium">{n.title}</div>
                {n.body && <div className="text-muted">{n.body}</div>}
                {n.link && <Link className="text-info" to={n.link} onClick={() => setOpen(false)}>Open</Link>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

export function Layout({ children }: { children: ReactNode }) {
  const { user, can, logout } = useAuth();
  const loc = useLocation();
  const [menu, setMenu] = useState(false);
  const [dark, setDark] = useState(() => localStorageGet("theme") !== "light");
  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
    localStorageSet("theme", dark ? "dark" : "light");
  }, [dark]);
  useEffect(() => setMenu(false), [loc.pathname]);
  const nav = NAV.filter((n) => !n.role || can(n.role));
  return (
    <div className="min-h-screen">
      <header className="sticky top-0 z-30 border-b border-line bg-ink/90 backdrop-blur">
        <div className="mx-auto flex max-w-7xl items-center gap-3 px-3 py-2">
          <Link to="/grid" aria-label="PolyCracker home"><Wordmark size={30} /></Link>
          <nav className="hidden gap-1 md:flex" aria-label="Main">
            {nav.map((n) => (
              <NavLink key={n.to} to={n.to} className={({ isActive }) => clsx("rounded-md px-3 py-1.5 text-sm", isActive ? "bg-panel2 text-fg" : "text-muted hover:text-fg")}>
                {n.label}
              </NavLink>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-2">
            <FeedPill />
            <Bell />
            <button className="btn-ghost hidden px-2 py-1 sm:inline-flex" aria-label="Toggle dark mode" onClick={() => setDark(!dark)}>{dark ? "☀︎" : "☾"}</button>
            <div className="relative">
              <button className="btn-ghost px-2 py-1" onClick={() => setMenu(!menu)} aria-label="Account menu">
                <span className="max-w-24 truncate">{user?.display_name}</span>{user?.staff_badge && <span title="Verified staff" className="text-info">✔</span>}
              </button>
              {menu && (
                <div className="absolute right-0 z-40 mt-2 w-56 card p-2 text-sm">
                  <div className="px-2 pb-2 text-xs text-muted">{user?.email} · {user?.role}</div>
                  <div className="md:hidden">
                    {nav.map((n) => <Link key={n.to} to={n.to} className="block rounded px-2 py-1.5 hover:bg-panel2">{n.label}</Link>)}
                    <hr className="my-1 border-line" />
                  </div>
                  <Link to="/account" className="block rounded px-2 py-1.5 hover:bg-panel2">Account & security</Link>
                  <Link to="/plans" className="block rounded px-2 py-1.5 hover:bg-panel2">Plans</Link>
                  <button className="block w-full rounded px-2 py-1.5 text-left hover:bg-panel2 sm:hidden" onClick={() => setDark(!dark)}>{dark ? "Light mode" : "Dark mode"}</button>
                  <button className="block w-full rounded px-2 py-1.5 text-left text-down hover:bg-panel2" onClick={() => void logout()}>Sign out</button>
                </div>
              )}
            </div>
          </div>
        </div>
        {user?.needs_2fa_setup && (
          <div className="bg-warn/15 px-3 py-1.5 text-center text-xs text-warn">
            Owners and admins must turn on 2FA. <Link className="underline" to="/account">Set it up now</Link>.
          </div>
        )}
      </header>
      <main className="mx-auto max-w-7xl px-2 py-3 sm:px-4 sm:py-4">{children}</main>
      <footer className="mx-auto max-w-7xl px-4 pb-8 pt-4 text-xs text-muted">
        Not financial advice; past performance doesn't guarantee results. PolyCracker never trades members' money.{" "}
        <Link className="underline" to="/legal/terms">Terms</Link> · <Link className="underline" to="/legal/privacy">Privacy</Link> ·{" "}
        <Link className="underline" to="/legal/disclaimer">Disclaimer</Link>
      </footer>
    </div>
  );
}

function localStorageGet(k: string): string | null {
  try { return window.localStorage.getItem(k); } catch { return null; }
}
function localStorageSet(k: string, v: string) {
  try { window.localStorage.setItem(k, v); } catch { /* private mode */ }
}
