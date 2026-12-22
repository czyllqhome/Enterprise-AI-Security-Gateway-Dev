import React from "react";
import ReactDOM from "react-dom/client";
import { Navigate, RouterProvider, createBrowserRouter } from "react-router-dom";
import { AuthProvider, useAuth } from "./state/AuthContext";
import { canViewAdmin, homePath } from "./utils/roles";
import { LoginPage } from "./pages/LoginPage";
import { MicrosoftCallbackPage } from "./pages/MicrosoftCallbackPage";
import { ChatPage } from "./pages/ChatPage";
import { AdminLayout } from "./pages/admin/AdminLayout";
import { DashboardPage } from "./pages/admin/DashboardPage";
import { UsersPage } from "./pages/admin/UsersPage";
import { ApiKeysPage } from "./pages/admin/ApiKeysPage";
import { ScannersPage } from "./pages/admin/ScannersPage";
import { LogsPage } from "./pages/admin/LogsPage";
import { TokenUsagePage } from "./pages/admin/TokenUsagePage";
import { ConfigurationPage } from "./pages/admin/ConfigurationPage";
import "./styles.css";
import "./chat.css";
import "./admin-pages.css";
import "./insights.css";

function RootRedirect() {
  const { user, bootstrapped } = useAuth();
  if (!bootstrapped) {
    return <div className="screen-loader" role="status">正在加载工作台…</div>;
  }
  if (!user) {
    return <Navigate to="/login" replace />;
  }
  return <Navigate to={homePath(user)} replace />;
}

function RequireAuth({ children }: { children: React.ReactNode }) {
  const { user, bootstrapped } = useAuth();
  if (!bootstrapped) {
    return <div className="screen-loader" role="status">正在加载工作台…</div>;
  }
  if (!user) {
    return <Navigate to="/login" replace />;
  }
  return <>{children}</>;
}

function RequireAdmin({ children }: { children: React.ReactNode }) {
  const { user, bootstrapped } = useAuth();
  if (!bootstrapped) {
    return <div className="screen-loader" role="status">正在加载工作台…</div>;
  }
  if (!user) {
    return <Navigate to="/login" replace />;
  }
  if (!canViewAdmin(user)) {
    return <Navigate to="/app/chat" replace />;
  }
  return <>{children}</>;
}

const router = createBrowserRouter([
  { path: "/", element: <RootRedirect /> },
  { path: "/login", element: <LoginPage /> },
  { path: "/auth/microsoft/callback", element: <MicrosoftCallbackPage /> },
  {
    path: "/app/chat",
    element: (
      <RequireAuth>
        <ChatPage />
      </RequireAuth>
    ),
  },
  {
    path: "/admin",
    element: (
      <RequireAdmin>
        <AdminLayout />
      </RequireAdmin>
    ),
    children: [
      { index: true, element: <DashboardPage /> },
      { path: "users", element: <UsersPage /> },
      { path: "api-keys", element: <ApiKeysPage /> },
      { path: "scanners", element: <ScannersPage /> },
      { path: "configuration", element: <ConfigurationPage /> },
      { path: "token-usage", element: <TokenUsagePage /> },
      { path: "logs", element: <LogsPage /> },
    ],
  },
  { path: "*", element: <Navigate to="/" replace /> },
]);

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <AuthProvider>
      <RouterProvider router={router} />
    </AuthProvider>
  </React.StrictMode>,
);
