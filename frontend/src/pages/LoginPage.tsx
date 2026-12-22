import { FormEvent, useEffect, useState } from "react";
import { apiBaseUrl, apiFetch } from "../api/client";
import { Navigate, useNavigate } from "react-router-dom";
import { ArrowRight, Eye, EyeOff } from "lucide-react";
import { AuthLayout } from "../components/Brand";
import { useAuth } from "../state/AuthContext";
import { homePath } from "../utils/roles";

export function LoginPage() {
  const { user, login } = useAuth();
  const navigate = useNavigate();
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [visible, setVisible] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [microsoftEnabled, setMicrosoftEnabled] = useState(false);
  useEffect(() => {
    apiFetch<{ microsoft: boolean }>("/api/auth/methods")
      .then((methods) => setMicrosoftEnabled(methods.microsoft)).catch(() => setMicrosoftEnabled(false));
  }, []);

  if (user) {
    return <Navigate to={homePath(user)} replace />;
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setError("");
    setLoading(true);
    try {
      const currentUser = await login(username.trim(), password);
      navigate(homePath(currentUser), { replace: true });
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "登录失败，请检查账号和密码。");
    } finally {
      setLoading(false);
    }
  }

  return (
    <AuthLayout>
        <h2>登录工作台</h2>
        <p className="muted">使用企业账号继续</p>
        <form className="form-stack" onSubmit={handleSubmit}>
          <label>
            账号
            <input value={username} onChange={(event) => setUsername(event.target.value)} autoComplete="username" placeholder="请输入账号" required />
          </label>
          <div className="password-field">
            <label>密码
              <input required value={password} placeholder="请输入密码" onChange={(event) => setPassword(event.target.value)}
                type={visible ? "text" : "password"} autoComplete="current-password" />
            </label>
            <button type="button" className="icon-btn" aria-label={visible ? "隐藏密码" : "显示密码"} onClick={() => setVisible(!visible)}>
              {visible ? <EyeOff size={17} /> : <Eye size={17} />}
            </button>
          </div>
          {error ? <div className="error-text" role="alert">{error}</div> : null}
          <button className="primary-btn" type="submit" disabled={loading}>
            {loading ? "登录中…" : "登录"} <ArrowRight size={17} />
          </button>
        </form>
        {microsoftEnabled && <button className="secondary-btn" disabled={loading} onClick={() => {
          setLoading(true);
          window.location.assign(`${apiBaseUrl}/api/auth/microsoft/login`);
        }}><svg width="16" height="16" viewBox="0 0 21 21" aria-hidden="true">
          <path fill="#f25022" d="M0 0h10v10H0z" /><path fill="#7fba00" d="M11 0h10v10H11z" />
          <path fill="#00a4ef" d="M0 11h10v10H0z" /><path fill="#ffb900" d="M11 11h10v10H11z" />
        </svg>使用 Microsoft 登录</button>}
    </AuthLayout>
  );
}
