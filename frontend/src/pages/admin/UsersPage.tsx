import { useRef, useState } from "react";
import { RefreshCw, Search, UserPlus } from "lucide-react";
import { AdminPagination, AuthSourceFilter, useAdminPage } from "./AdminPagination";
import { useAuth } from "../../state/AuthContext";
import { apiFetch } from "../../api/client";
import type { User } from "../../api/types";
import { formatDateTime } from "../../utils/format";
import { canViewAdmin, roleLabels } from "../../utils/roles";
import { PageTitle } from "../../components/PageTitle";
import { ActionDialog } from "../../components/ActionDialog";

function RoleOptions() {
  return Object.entries(roleLabels).map(([role, label]) => <option key={role} value={role}>{label}</option>);
}

type DialogAction = { type: "create" } | { type: "reset" | "delete"; user: User };

export function UsersPage() {
  const { user: currentUser, refreshMe } = useAuth();
  const { page, loading, error: loadError, search, setSearch, filters, setFilter, refresh, pager } = useAdminPage<User>(
    "/api/admin/users", { params: { paged: "true" }, errorMessage: "用户加载失败，请刷新重试。" },
  );
  const users = loading || loadError ? [] : page.items;
  const [action, setAction] = useState<DialogAction | null>(null);
  const [authSource, setAuthSource] = useState("local");
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const [updating, setUpdating] = useState<number | null>(null);

  function openDialog(next: DialogAction) {
    setStatus("");
    setError("");
    setAuthSource("local");
    setAction(next);
  }

  async function save(form: FormData) {
    if (!action || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError("");
    const field = (name: string) => String(form.get(name) || "");
    try {
      if (action.type === "delete") {
        await apiFetch<void>(`/api/admin/users/${action.user.id}`, { method: "DELETE" });
        setStatus("用户已删除，历史日志和业务数据已保留。");
      } else if (action.type === "reset") {
        await apiFetch<User>(`/api/admin/users/${action.user.id}/reset-password`, {
          method: "POST",
          body: JSON.stringify({ new_password: field("password") }),
        });
        setStatus("密码已重置。");
      } else {
        const microsoft = authSource === "microsoft";
        const account = microsoft
          ? { tenant_id: field("tenant_id").trim(), object_id: field("object_id").trim(), display_name: field("display_name").trim() }
          : { username: field("username"), password: field("password"), display_name: field("display_name") || null };
        await apiFetch<User>(microsoft ? "/api/admin/users/microsoft" : "/api/admin/users", {
          method: "POST",
          body: JSON.stringify({ ...account, role: field("role"), is_active: true }),
        });
        setStatus("用户已创建。");
      }
      setAction(null);
      if (action.type !== "reset") refresh();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "操作失败，请重试。");
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  async function patchUser(user: User, payload: Partial<User>) {
    setStatus("");
    setUpdating(user.id);
    try {
      await apiFetch<User>(`/api/admin/users/${user.id}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      if (user.id === currentUser?.id && !canViewAdmin(await refreshMe())) return;
      refresh();
    } catch (exc) {
      setStatus(exc instanceof Error ? exc.message : "用户信息更新失败。");
    } finally {
      setUpdating(null);
    }
  }

  const microsoft = authSource === "microsoft";
  const dialogProps = { busy, error, onClose: () => setAction(null), onConfirm: save };

  return (
    <>
      <PageTitle title="用户管理" subtitle="管理本地与 Microsoft 账号的角色和访问权限">
        <button className="primary-btn" onClick={() => openDialog({ type: "create" })}>
          <UserPlus size={16} />创建用户
        </button>
      </PageTitle>
      {status && <div className="status-line" role="status">{status}</div>}
      <section className="panel admin-data-panel">
        <h2>用户列表 {!loading && !loadError && <small>{page.total} 人</small>}</h2>
        <div className="log-toolbar">
          <label className="audit-search">
            <Search size={16} aria-hidden="true" />
            <input type="search" aria-label="搜索用户" placeholder="按用户名或显示名称搜索" maxLength={128}
              value={search} onChange={(event) => setSearch(event.target.value)} />
          </label>
          <AuthSourceFilter value={filters.auth_source} onChange={(value) => setFilter("auth_source", value)} />
          <button className="secondary-btn" onClick={refresh} disabled={loading}><RefreshCw size={15} /> 刷新</button>
        </div>
        <div className="audit-table-scroll">
          <table className="audit-table users-table" aria-label="用户列表">
            <thead><tr>
              <th>用户</th><th>账号来源</th><th>角色</th><th>启用状态</th><th>上次登录</th><th>操作</th>
            </tr></thead>
            <tbody>
              {users.map((user) => (
                <tr key={user.id}>
                  <td>
                    <div className="user-identity">
                      <span aria-hidden="true">{(user.display_name || user.username).slice(0, 1).toUpperCase()}</span>
                      <div><strong>{user.display_name || user.username}</strong><small>{user.username}</small></div>
                    </div>
                  </td>
                  <td>{user.auth_source === "microsoft" ? <details>
                    <summary>Microsoft</summary>
                    <small>租户 ID<br />{user.tenant_id}</small>
                    <small>对象 ID<br />{user.object_id}</small>
                  </details> : "本地账号"}</td>
                  <td>
                    <select aria-label={`${user.username} 的角色`} value={user.role} disabled={updating !== null}
                      onChange={(event) => patchUser(user, { role: event.target.value as User["role"] })}>
                      <RoleOptions />
                    </select>
                  </td>
                  <td>
                    <label className="admin-toggle">
                      <input aria-label={`启用 ${user.username}`} type="checkbox" checked={user.is_active} disabled={updating !== null}
                        onChange={(event) => patchUser(user, { is_active: event.target.checked })} />
                      {user.is_active ? "已启用" : "已停用"}
                    </label>
                  </td>
                  <td>{formatDateTime(user.last_login_at)}</td>
                  <td>
                    <div className="admin-row-actions">
                      {user.auth_source !== "microsoft" && <button onClick={() => openDialog({ type: "reset", user })}>重置密码</button>}
                      <button className="danger-text" disabled={user.id === currentUser?.id}
                        title={user.id === currentUser?.id ? "不能删除当前登录管理员" : "删除用户"}
                        onClick={() => openDialog({ type: "delete", user })}>删除</button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {loading ? <p role="status" className="empty-copy">正在加载用户…</p>
          : loadError ? <p role="alert" className="empty-copy">{loadError}</p>
          : !users.length && <p className="empty-copy">{search || filters.auth_source ? "没有符合当前筛选条件的用户。" : "暂无用户。"}</p>}
        <AdminPagination {...pager} />
      </section>
      {action?.type === "create" && (
        <ActionDialog {...dialogProps} title="创建用户" confirm={busy ? "创建中…" : "创建用户"}>
          <label>账号类型
            <select value={authSource} onChange={(event) => setAuthSource(event.target.value)}>
              <option value="local">本地账号</option><option value="microsoft">Microsoft 账号</option>
            </select>
          </label>
          {microsoft ? <div className="form-stack" key="microsoft">
            <label>租户 ID<input name="tenant_id" placeholder="Tenant ID" required /></label>
            <label>对象 ID<input name="object_id" placeholder="Object ID" required /></label>
          </div> : <div className="form-stack" key="local">
            <label>用户名<input name="username" autoComplete="off" required /></label>
            <label>初始密码<input name="password" type="password" autoComplete="new-password" required /></label>
          </div>}
          <label>显示名称<input name="display_name" required={microsoft} placeholder={microsoft ? "请输入显示名称" : "选填"} /></label>
          <label>角色<select name="role" defaultValue="user"><RoleOptions /></select></label>
          <small className="muted">Admin (Demo) 拥有管理员权限。选择平台后自动使用默认模型，界面隐藏具体模型名称。</small>
        </ActionDialog>
      )}
      {action?.type === "reset" && (
        <ActionDialog {...dialogProps} title="重置密码" confirm={busy ? "重置中…" : "确认重置"}>
          <p>{action.user.display_name}（{action.user.username}）</p>
          <label>新密码<input name="password" type="password" autoComplete="new-password" required /></label>
        </ActionDialog>
      )}
      {action?.type === "delete" && (
        <ActionDialog {...dialogProps} title="删除用户" danger confirm={busy ? "删除中…" : "确认删除"}>
          <p>{action.user.display_name}（{action.user.username}）</p>
          <p>删除后无法登录，历史日志和业务数据保留。</p>
        </ActionDialog>
      )}
    </>
  );
}
