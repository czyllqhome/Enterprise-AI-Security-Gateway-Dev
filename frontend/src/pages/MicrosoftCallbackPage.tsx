import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { apiFetch, setStoredToken } from "../api/client";
import { useAuth } from "../state/AuthContext";
import { homePath } from "../utils/roles";
import { AuthLayout } from "../components/Brand";

const errors: Record<string, string> = {
  unavailable: "Microsoft 登录暂不可用，请使用账号密码登录。",
  invalid_flow: "登录已过期或已处理，请重新登录。",
  cancelled: "已取消 Microsoft 登录。",
  not_authorized: "此 Microsoft 账号未获授权或已被禁用，请联系管理员。",
  authentication_failed: "Microsoft 身份验证失败，请重新登录。",
};

export function MicrosoftCallbackPage() {
  const { completeLogin, logout, bootstrapped } = useAuth();
  const navigate = useNavigate();
  const started = useRef(false);
  const [error, setError] = useState("");
  useEffect(() => {
    // Wait for initial /me so it cannot erase the newly exchanged token.
    if (!bootstrapped || started.current) return;
    started.current = true;
    const params = new URLSearchParams(window.location.hash.slice(1));
    window.history.replaceState(null, "", window.location.pathname);
    const code = params.get("code");
    logout();
    if (params.has("error") || !code) {
      setError(errors[params.get("error") || "invalid_flow"] || errors.authentication_failed);
      return;
    }
    apiFetch<{ access_token: string }>("/api/auth/microsoft/exchange", {
      method: "POST", credentials: "include", body: JSON.stringify({ code }),
    }).then((token) => completeLogin(token.access_token)).then((user) => {
      navigate(homePath(user), { replace: true });
    }).catch((exc) => {
      setStoredToken(null);
      setError(exc instanceof Error ? exc.message : errors.authentication_failed);
    });
  }, [bootstrapped, completeLogin, logout, navigate]);
  return <AuthLayout>
    <h2>Microsoft 登录</h2>
    {error ? <><p role="alert" className="error-text">{error}</p><Link className="secondary-btn" to="/login">返回登录</Link></> :
      <p role="status">正在验证登录信息…</p>}
  </AuthLayout>;
}
