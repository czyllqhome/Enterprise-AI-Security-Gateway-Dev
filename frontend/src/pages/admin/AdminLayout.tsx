import { Link, NavLink, Outlet } from "react-router-dom";
import { Activity, ChartNoAxesCombined, FileClock, FolderCog, KeyRound, MessagesSquare, ScanLine, Users } from "lucide-react";
import { Workspace } from "../../components/Workspace";

export function AdminLayout() {
  return (
    <Workspace mode="admin" navigation={<>
      <Link className="sidebar-action" to="/app/chat"><MessagesSquare size={17} />进入聊天</Link>
      <nav className="nav-stack" aria-label="管理平台">
        <h2>监控与审计</h2>
        <NavLink to="/admin" end><ChartNoAxesCombined />AI 治理总览</NavLink>
        <NavLink to="/admin/token-usage"><Activity />Token 用量</NavLink>
        <NavLink to="/admin/logs"><FileClock />审计日志</NavLink>
        <h2>管理与配置</h2>
        <NavLink to="/admin/users"><Users />用户管理</NavLink>
        <NavLink to="/admin/api-keys"><KeyRound />模型与密钥</NavLink>
        <NavLink to="/admin/scanners"><ScanLine />检测规则</NavLink>
        <NavLink to="/admin/configuration"><FolderCog />文件配置</NavLink>
      </nav>
    </>}>
      <section className="admin-content"><Outlet /></section>
    </Workspace>
  );
}
