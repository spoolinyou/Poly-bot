import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { ApiError, get, post, setCsrf } from "./api";
import { live } from "./ws";

export type User = {
  id: number;
  email: string;
  display_name: string;
  role: "owner" | "admin" | "moderator" | "member";
  plan: string;
  email_verified: boolean;
  totp_enabled: boolean;
  staff_badge: boolean;
  mfa_verified: boolean;
  csrf_token: string | null;
  needs_2fa_setup: boolean;
};

type Ctx = {
  user: User | null;
  loading: boolean;
  mfaPending: boolean;
  refresh: () => Promise<void>;
  setUser: (u: User | null) => void;
  logout: () => Promise<void>;
  can: (role: User["role"]) => boolean;
};

const AuthCtx = createContext<Ctx | null>(null);
const RANK = { member: 0, moderator: 1, admin: 2, owner: 3 } as const;

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUserState] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);

  const setUser = useCallback((u: User | null) => {
    setUserState(u);
    setCsrf(u?.csrf_token ?? null);
    if (u && (!u.totp_enabled || u.mfa_verified)) live.connect();
    else live.disconnect();
  }, []);

  const refresh = useCallback(async () => {
    try {
      const r = await get<{ user: User }>("/api/auth/me");
      setUser(r.user);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) setUser(null);
    } finally {
      setLoading(false);
    }
  }, [setUser]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const logout = useCallback(async () => {
    try {
      await post("/api/auth/logout");
    } finally {
      setUser(null);
    }
  }, [setUser]);

  const can = useCallback((role: User["role"]) => !!user && RANK[user.role] >= RANK[role], [user]);
  const mfaPending = !!user && user.totp_enabled && !user.mfa_verified;
  return <AuthCtx.Provider value={{ user, loading, mfaPending, refresh, setUser, logout, can }}>{children}</AuthCtx.Provider>;
}

export function useAuth(): Ctx {
  const c = useContext(AuthCtx);
  if (!c) throw new Error("AuthProvider missing");
  return c;
}
