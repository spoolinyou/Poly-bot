import { lazy, Suspense, type ReactNode } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { Layout } from "./components/Layout";
import { Spinner } from "./components/ui";
import { useAuth, type User } from "./lib/auth";
import { Login, Mfa, Reset, Setup, Signup, VerifyEmail } from "./pages/Auth";
import { Legal } from "./pages/Legal";

const Grid = lazy(() => import("./pages/Grid"));
const Board = lazy(() => import("./pages/Board"));
const Market = lazy(() => import("./pages/Market"));
const Bot = lazy(() => import("./pages/Bot"));
const Owner = lazy(() => import("./pages/Owner"));
const Strategies = lazy(() => import("./pages/Strategies"));
const Calls = lazy(() => import("./pages/Calls"));
const Review = lazy(() => import("./pages/Review"));
const Backtest = lazy(() => import("./pages/Backtest"));
const Squawk = lazy(() => import("./pages/Squawk"));
const Settings = lazy(() => import("./pages/Settings"));
const Performance = lazy(() => import("./pages/Performance"));
const Chat = lazy(() => import("./pages/Chat"));
const Account = lazy(() => import("./pages/Account"));
const Plans = lazy(() => import("./pages/Plans"));
const Admin = lazy(() => import("./pages/admin/Admin"));

function Guard({ children, role }: { children: ReactNode; role?: User["role"] }) {
  const { user, loading, mfaPending, can } = useAuth();
  const loc = useLocation();
  if (loading) return <div className="flex h-screen items-center justify-center"><Spinner /></div>;
  if (!user) return <Navigate to={`/login?next=${encodeURIComponent(loc.pathname)}`} replace />;
  if (mfaPending) return <Navigate to="/mfa" replace />;
  if (role && !can(role)) return <Layout><div className="card text-sm">You don't have access to this page.</div></Layout>;
  return <Layout><Suspense fallback={<Spinner />}>{children}</Suspense></Layout>;
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/signup" element={<Signup />} />
      <Route path="/setup" element={<Setup />} />
      <Route path="/mfa" element={<Mfa />} />
      <Route path="/verify-email" element={<VerifyEmail />} />
      <Route path="/reset" element={<Reset />} />
      <Route path="/legal/:page" element={<Legal />} />
      <Route path="/grid" element={<Guard><Grid /></Guard>} />
      <Route path="/board" element={<Guard><Board /></Guard>} />
      <Route path="/market/:slug" element={<Guard><Market /></Guard>} />
      <Route path="/performance" element={<Guard><Performance /></Guard>} />
      <Route path="/strategies" element={<Guard><Strategies /></Guard>} />
      <Route path="/squawk" element={<Guard><Squawk /></Guard>} />
      <Route path="/calls" element={<Guard><Calls /></Guard>} />
      <Route path="/review" element={<Guard><Review /></Guard>} />
      <Route path="/backtest" element={<Guard role="admin"><Backtest /></Guard>} />
      <Route path="/chat" element={<Guard><Chat /></Guard>} />
      <Route path="/chat/:channel" element={<Guard><Chat /></Guard>} />
      <Route path="/account" element={<Guard><Account /></Guard>} />
      <Route path="/plans" element={<Guard><Plans /></Guard>} />
      <Route path="/bot" element={<Guard role="admin"><Bot /></Guard>} />
      <Route path="/owner" element={<Guard role="admin"><Owner /></Guard>} />
      <Route path="/settings" element={<Guard role="admin"><Settings /></Guard>} />
      <Route path="/admin/*" element={<Guard role="moderator"><Admin /></Guard>} />
      <Route path="*" element={<Navigate to="/grid" replace />} />
    </Routes>
  );
}
