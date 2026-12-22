import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { apiFetch, setStoredToken } from "../api/client";
import type { User } from "../api/types";

type AuthContextValue = {
  user: User | null;
  bootstrapped: boolean;
  login: (username: string, password: string) => Promise<User>;
  completeLogin: (token: string) => Promise<User>;
  logout: () => void;
  refreshMe: () => Promise<User | null>;
};

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [bootstrapped, setBootstrapped] = useState(false);
  const authVersion = useRef(0);

  async function refreshMe() {
    const version = authVersion.current;
    try {
      const currentUser = await apiFetch<User>("/api/auth/me");
      if (version === authVersion.current) setUser(currentUser);
      return currentUser;
    } catch {
      if (version === authVersion.current) {
        setStoredToken(null);
        setUser(null);
      }
      return null;
    } finally {
      setBootstrapped(true);
    }
  }

  async function login(username: string, password: string) {
    const token = await apiFetch<{ access_token: string }>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
    return completeLogin(token.access_token);
  }

  async function completeLogin(token: string) {
    const version = ++authVersion.current;
    setStoredToken(token);
    try {
      const currentUser = await apiFetch<User>("/api/auth/me");
      if (version !== authVersion.current) throw new Error("登录状态已改变，请重新登录。");
      setUser(currentUser);
      return currentUser;
    } catch (error) {
      if (version === authVersion.current) {
        setStoredToken(null);
        setUser(null);
      }
      throw error;
    }
  }

  function logout() {
    authVersion.current += 1;
    setStoredToken(null);
    setUser(null);
  }

  useEffect(() => {
    refreshMe();
  }, []);

  const value = useMemo(
    () => ({ user, bootstrapped, login, completeLogin, logout, refreshMe }),
    [user, bootstrapped],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used within AuthProvider");
  }
  return context;
}

export function useDemoAdmin() {
  return useAuth().user?.role === "admin_demo";
}
