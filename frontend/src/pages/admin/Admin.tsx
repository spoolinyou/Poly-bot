import clsx from "clsx";
import { NavLink, Navigate, Route, Routes } from "react-router-dom";
import { useAuth } from "../../lib/auth";
import { Billing } from "./Billing";
import { Invites } from "./Invites";
import { LogDetail, Logs } from "./Logs";
import { Moderation } from "./Moderation";
import { Ops } from "./Ops";
import { Users } from "./Users";

const TABS: { to: string; label: string; admin?: boolean }[] = [
  { to: "moderation", label: "Moderation" },
  { to: "users", label: "Users", admin: true },
  { to: "invites", label: "Invites", admin: true },
  { to: "logs", label: "Logs", admin: true },
  { to: "ops", label: "Setup & Ops", admin: true },
  { to: "billing", label: "Billing", admin: true },
];

export default function Admin() {
  const { can } = useAuth();
  const admin = can("admin");
  const tabs = TABS.filter((t) => !t.admin || admin);
  return (
    <div className="space-y-4">
      <nav className="flex flex-wrap gap-1" aria-label="Admin sections">
        {tabs.map((t) => (
          <NavLink key={t.to} to={`/admin/${t.to}`} className={({ isActive }) => clsx("rounded-md px-3 py-1.5 text-sm", isActive ? "bg-panel2 text-fg" : "text-muted hover:text-fg")}>{t.label}</NavLink>
        ))}
      </nav>
      <Routes>
        <Route index element={<Navigate to={admin ? "logs" : "moderation"} replace />} />
        <Route path="moderation" element={<Moderation />} />
        {admin && <>
          <Route path="users" element={<Users />} />
          <Route path="invites" element={<Invites />} />
          <Route path="logs" element={<Logs />} />
          <Route path="logs/:id" element={<LogDetail />} />
          <Route path="ops" element={<Ops />} />
          <Route path="billing" element={<Billing />} />
        </>}
        <Route path="*" element={<div className="card text-sm">You don't have access to this section.</div>} />
      </Routes>
    </div>
  );
}
