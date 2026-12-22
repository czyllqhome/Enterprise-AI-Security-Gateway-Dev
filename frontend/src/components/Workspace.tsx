import { useEffect, useRef, useState, type ReactNode } from "react";
import { LogOut, PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../state/AuthContext";
import { roleLabels } from "../utils/roles";
import { Brand } from "./Brand";

type WorkspaceProps = {
  mode: "chat" | "admin";
  navigation: ReactNode;
  children: ReactNode;
};

export function Workspace({ mode, navigation, children }: WorkspaceProps) {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [collapsed, setCollapsed] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const closer = useRef<HTMLButtonElement>(null);
  const username = user?.display_name || user?.username || "";

  useEffect(() => {
    if (window.scrollY) window.scrollTo(0, 0);
  }, [pathname]);

  useEffect(() => {
    const media = window.matchMedia?.("(max-width: 860px)");
    const reset = () => setDrawerOpen(false);
    media?.addEventListener("change", reset);
    return () => media?.removeEventListener("change", reset);
  }, []);

  useEffect(() => {
    if (!drawerOpen) return;
    closer.current?.focus();
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") closeDrawer();
    };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [drawerOpen]);

  function closeDrawer() {
    setDrawerOpen(false);
    opener.current?.focus();
  }

  return (
    <main className={`workspace ${mode}-shell${collapsed ? " is-collapsed" : ""}${drawerOpen ? " drawer-open" : ""}`}>
      <div className="workspace-reveal" inert={drawerOpen}>
        <button className="icon-btn" title="展开侧栏" aria-label="展开侧栏" ref={opener} onClick={() => {
          if (window.matchMedia?.("(max-width: 860px)").matches) setDrawerOpen(true);
          else setCollapsed(false);
        }}><PanelLeftOpen size={19} /></button>
        {mode === "admin" && <Brand />}
      </div>
      {drawerOpen && <div className="drawer-shade" onClick={closeDrawer} />}
      <aside className="sidebar" aria-label={mode === "chat" ? "聊天侧栏" : "管理导航"}>
        <div className="sidebar-head">
          <Brand />
          <button type="button" className="icon-btn" title="收起侧栏" aria-label="收起侧栏" ref={closer}
            onClick={() => drawerOpen ? closeDrawer() : setCollapsed(true)}>
            <PanelLeftClose size={18} />
          </button>
        </div>
        <div className="sidebar-content" onClick={(event) => {
          if (drawerOpen && (event.target as Element).closest("a, button")) closeDrawer();
        }}>{navigation}</div>
        <div className="sidebar-account">
          <span className="user-avatar" aria-hidden="true">{Array.from(username)[0]?.toUpperCase()}</span>
          <div><strong title={username}>{username}</strong><small>{user && user.role !== "user" ? roleLabels[user.role] : "企业用户"}</small></div>
          <button className="icon-btn" title="退出登录" aria-label="退出登录" onClick={() => { logout(); navigate("/login"); }}>
            <LogOut size={17} />
          </button>
        </div>
      </aside>
      <div className="workspace-body" inert={drawerOpen}>{children}</div>
    </main>
  );
}
