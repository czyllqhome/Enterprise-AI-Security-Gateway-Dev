import { useEffect, useState } from "react";
import { RefreshCw, Search } from "lucide-react";
import { apiFetch } from "../../api/client";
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
const pageSize = 25;

export function UserManagementLogs() {
  const [data, setData] = useState<UserManagementLogPage>({ items: [], total: 0 });
  const [keyword, setKeyword] = useState("");
  const [action, setAction] = useState("");
  const [result, setResult] = useState("");
  const [offset, setOffset] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    const query = new URLSearchParams({ keyword, limit: String(pageSize), offset: String(offset) });
    if (action) query.set("action", action);
    if (result) query.set("result", result);
    apiFetch<UserManagementLogPage>(`/api/logs/user-management?${query}`).then((page) => {
      if (active) setData(page);
    }).catch((err) => {
      if (active) setError(err instanceof Error ? err.message : "日志加载失败。");
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [keyword, action, result, offset, refresh]);
  return <section className="panel admin-data-panel" aria-label="用户管理日志">
    <div className="log-toolbar">
      <label className="audit-search">
        <Search size={16} aria-hidden="true" />
        <input type="search" aria-label="搜索用户管理日志" placeholder="按操作者或目标用户搜索"
          value={keyword} onChange={(e) => { setKeyword(e.target.value); setOffset(0); }} />
      </label>
      <select aria-label="操作类型" value={action} onChange={(e) => { setAction(e.target.value); setOffset(0); }}>
        <option value="">全部操作</option>{Object.entries(actions).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
      <select aria-label="操作结果" value={result} onChange={(e) => { setResult(e.target.value); setOffset(0); }}>
        <option value="">全部结果</option><option value="success">成功</option><option value="failure">失败</option>
      </select>
      <button className="secondary-btn" onClick={() => setRefresh((value) => value + 1)} disabled={loading}><RefreshCw size={15} /> 刷新</button>
    </div>
    {loading ? <p role="status" className="empty-copy">正在加载日志…</p> : error ? <p role="alert" className="empty-copy">{error}</p> : <>
      <div className="audit-table-scroll"><table className="audit-table">
        <thead><tr>{["时间", "操作", "结果", "操作者", "目标用户", "账号来源", "说明"].map((label) => <th key={label}>{label}</th>)}</tr></thead>
        <tbody>{data.items.map((log) => <tr key={log.id}>
          <td>{formatDateTime(log.created_at)}</td><td>{actions[log.action]}</td>
          <td><span className={`audit-result ${log.result}`}>{log.result === "success" ? "成功" : "失败"}</span></td>
          <td>{log.actor_display_name}<small>{log.actor_username}</small></td>
          <td>{log.target_display_name}<small>{log.target_username}</small></td>
          <td>{log.auth_source === "microsoft" ? "Microsoft SSO" : log.auth_source === "local" ? "账密登录" : "登录方式未知"}</td><td>{reasons[log.reason] || "操作失败"}</td>
        </tr>)}</tbody>
      </table></div>
      {!data.items.length && <p className="empty-copy">没有符合当前筛选条件的日志。</p>}
    </>}
    <div className="audit-pagination">
      <button className="secondary-btn" disabled={loading || offset === 0} onClick={() => setOffset(Math.max(0, offset - pageSize))}>上一页</button>
      <span>第 {Math.floor(offset / pageSize) + 1} 页 · 共 {data.total} 条</span>
      <button className="secondary-btn" disabled={loading || !!error || offset + pageSize >= data.total} onClick={() => setOffset(offset + pageSize)}>下一页</button>
    </div>
  </section>;
}
