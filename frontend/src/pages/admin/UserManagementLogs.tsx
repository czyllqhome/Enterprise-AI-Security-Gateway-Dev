import { RefreshCw, Search } from "lucide-react";
import { AdminPagination, AuthSourceFilter, useAdminPage } from "./AdminPagination";
import { useDemoAdmin } from "../../state/AuthContext";
import type { UserManagementLogPage, UserAuditAction } from "../../api/types";
import { formatDateTime } from "../../utils/format";

const actions: Record<UserAuditAction, string> = {
  login: "登录", user_created: "用户创建", user_deleted: "用户删除",
  password_reset: "管理员重置密码", password_changed: "用户修改密码",
};
const reasons: Record<string, string> = {
  completed: "操作成功", invalid_credentials: "账号或密码无效", unavailable: "登录服务不可用",
  invalid_flow: "登录已过期或无效", cancelled: "用户取消登录",
  not_authorized: "账号未授权或已禁用", authentication_failed: "身份验证失败",
};

export function UserManagementLogs() {
  const demo = useDemoAdmin();
  const { page, search, setSearch, filters, setFilter, loading, error, refresh, pager } =
    useAdminPage<UserManagementLogPage["items"][number]>("/api/logs/user-management", {
      errorMessage: demo ? "日志加载失败。" : undefined,
    });
  return <section className="panel admin-data-panel" aria-label="用户管理日志">
    <div className="log-toolbar">
      <label className="audit-search">
        <Search size={16} aria-hidden="true" />
        <input type="search" aria-label="搜索用户管理日志" placeholder="按操作者或目标用户搜索"
          maxLength={128} value={search} onChange={(e) => setSearch(e.target.value)} />
      </label>
      <select aria-label="操作类型" value={filters.action || ""} onChange={(e) => setFilter("action", e.target.value)}>
        <option value="">全部操作</option>{Object.entries(actions).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
      <select aria-label="操作结果" value={filters.result || ""} onChange={(e) => setFilter("result", e.target.value)}>
        <option value="">全部结果</option><option value="success">成功</option><option value="failure">失败</option>
      </select>
      <AuthSourceFilter value={filters.auth_source} onChange={(value) => setFilter("auth_source", value)} />
      <button className="secondary-btn" onClick={refresh} disabled={loading}><RefreshCw size={15} /> 刷新</button>
    </div>
    {loading ? <p role="status" className="empty-copy">正在加载日志…</p> : error ? <p role="alert" className="empty-copy">{error}</p> : <>
      <div className="audit-table-scroll"><table className="audit-table">
        <thead><tr>{["时间", "操作", "结果", "操作者", "目标用户", "账号来源", "说明"].map((label) => <th key={label}>{label}</th>)}</tr></thead>
        <tbody>{page.items.map((log) => <tr key={log.id}>
          <td>{formatDateTime(log.created_at)}</td><td>{actions[log.action]}</td>
          <td><span className={`audit-result ${log.result}`}>{log.result === "success" ? "成功" : "失败"}</span></td>
          <td>{log.actor_display_name}<small>{log.actor_username}</small></td>
          <td>{log.target_display_name}<small>{log.target_username}</small></td>
          <td>{log.auth_source === "microsoft" ? "Microsoft SSO" : log.auth_source === "local" ? "账密登录" : "登录方式未知"}</td><td>{reasons[log.reason] || "操作失败"}</td>
        </tr>)}</tbody>
      </table></div>
      {!page.items.length && <p className="empty-copy">没有符合当前筛选条件的日志。</p>}
    </>}
    <AdminPagination {...pager} />
  </section>;
}
