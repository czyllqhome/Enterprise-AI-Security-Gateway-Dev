import { FormEvent, useEffect, useRef, useState } from "react";
import { useAuth } from "../../state/AuthContext";
import { apiFetch } from "../../api/client";
import type { User } from "../../api/types";
import { formatDateTime } from "../../utils/format";
import { PageTitle } from "./DashboardPage";

export function UsersPage() {
  const { user: currentUser } = useAuth();
  const [deleteTarget, setDeleteTarget] = useState<User | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const deleteDialog = useRef<HTMLDialogElement>(null);
  const deleteInFlight = useRef(false);
  useEffect(() => {
    if (deleteTarget) deleteDialog.current?.showModal();
    else deleteDialog.current?.close();
  }, [deleteTarget]);

  async function deleteUser() {
    if (!deleteTarget || deleteInFlight.current) return;
    deleteInFlight.current = true;
    setDeleting(true);
    setDeleteError("");
    try {
      await apiFetch<void>(`/api/admin/users/${deleteTarget.id}`, { method: "DELETE" });
      setUsers((items) => items.filter((item) => item.id !== deleteTarget.id));
      setDeleteTarget(null);
      setStatus("用户已删除，历史日志和业务数据已保留。");
      try { await loadUsers(); } catch { setStatus("用户已删除，但列表刷新失败，请刷新页面。"); }
    } catch (error) {
      setDeleteError(error instanceof Error ? error.message : "删除失败，请重试。");
    } finally {
      deleteInFlight.current = false;
      setDeleting(false);
    }
  }

  const [users, setUsers] = useState<User[]>([]);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [role, setRole] = useState<"user" | "admin">("user");
  const [status, setStatus] = useState("");
  const [authSource, setAuthSource] = useState("local");
  const [tenantId, setTenantId] = useState("");
  const [objectId, setObjectId] = useState("");

  useEffect(() => {
    loadUsers();
  }, []);

  async function loadUsers() {
    setUsers(await apiFetch<User[]>("/api/admin/users"));
  }

  async function createUser(event: FormEvent) {
    event.preventDefault();
    setStatus("");
    try {
      await apiFetch<User>(authSource === "microsoft" ? "/api/admin/users/microsoft" : "/api/admin/users", {
        method: "POST",
        body: JSON.stringify(authSource === "microsoft"
          ? { tenant_id: tenantId.trim(), object_id: objectId.trim(), display_name: displayName.trim(), role, is_active: true }
          : { username, password, display_name: displayName || null, role, is_active: true }),
      });
      setUsername("");
      setPassword("");
      setDisplayName("");
      setTenantId("");
      setObjectId("");
      await loadUsers();
      setStatus("用户已创建。");
    } catch (exc) {
      setStatus(exc instanceof Error ? exc.message : "创建失败。");
    }
  }

  async function patchUser(user: User, payload: Partial<User>) {
    await apiFetch<User>(`/api/admin/users/${user.id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
    await loadUsers();
  }

  async function resetPassword(user: User) {
    const nextPassword = window.prompt(`为 ${user.username} 设置新密码`);
    if (!nextPassword) {
      return;
    }
    await apiFetch<User>(`/api/admin/users/${user.id}/reset-password`, {
      method: "POST",
      body: JSON.stringify({ new_password: nextPassword }),
    });
    setStatus("密码已重置。");
  }

  return (
    <>
      <PageTitle title="Users" subtitle="创建、禁用、删除和调整用户角色" />
      <form className="panel form-grid" onSubmit={createUser}>
        <select aria-label="账号类型" value={authSource} onChange={(event) => { setAuthSource(event.target.value); setPassword(""); }}>
          <option value="local">本地账号</option><option value="microsoft">Microsoft 账号</option>
        </select>
        {authSource === "microsoft" ? <>
          <input aria-label="Tenant ID" placeholder="Tenant ID" required value={tenantId} onChange={(event) => setTenantId(event.target.value)} />
          <input aria-label="Object ID" placeholder="Object ID" required value={objectId} onChange={(event) => setObjectId(event.target.value)} />
        </> : <>
          <input placeholder="username" required value={username} onChange={(event) => setUsername(event.target.value)} />
          <input placeholder="password" required type="password" value={password} onChange={(event) => setPassword(event.target.value)} />
        </>}
        <input placeholder="display name" required={authSource === "microsoft"} value={displayName} onChange={(event) => setDisplayName(event.target.value)} />
        <select value={role} onChange={(event) => setRole(event.target.value as "user" | "admin")}>
          <option value="user">user</option>
          <option value="admin">admin</option>
        </select>
        <button className="primary-btn">创建用户</button>
      </form>
      <section className="panel">
        <div className="table-like">
          {users.map((user) => (
            <div className="table-row user-row" key={user.id}>
              <span><strong>{user.display_name}</strong><small>{user.auth_source === "microsoft" ? "Microsoft" : "本地账号"} · {user.username}</small>
                {user.auth_source === "microsoft" && <small>Tenant ID: {user.tenant_id}<br />Object ID: {user.object_id}</small>}
              </span>
              <select value={user.role} onChange={(event) => patchUser(user, { role: event.target.value as User["role"] })}>
                <option value="user">user</option>
                <option value="admin">admin</option>
              </select>
              <label className="inline-toggle">
                <input type="checkbox" checked={user.is_active} onChange={(event) => patchUser(user, { is_active: event.target.checked })} />
                active
              </label>
              <span>{formatDateTime(user.last_login_at)}</span>
              <div className="user-actions">{user.auth_source !== "microsoft" && <button className="secondary-btn" onClick={() => resetPassword(user)}>重置密码</button>}
              <button className="secondary-btn danger-text" disabled={user.id === currentUser?.id}
                title={user.id === currentUser?.id ? "不能删除当前登录管理员" : "删除用户"}
                onClick={() => { setDeleteError(""); setDeleteTarget(user); }}>删除</button></div>
            </div>
          ))}
        </div>
      </section>
      <dialog ref={deleteDialog} className="user-delete-dialog" aria-labelledby="delete-user-title"
        onCancel={(event) => { event.preventDefault(); if (!deleteInFlight.current) setDeleteTarget(null); }}>
        <h2 id="delete-user-title">删除用户</h2>
        <p>{deleteTarget?.display_name}（{deleteTarget?.username}）</p>
        <p>删除后无法登录，历史日志和业务数据保留。</p>
        {deleteError && <p role="alert">{deleteError}</p>}
        <div className="user-actions">
          <button className="secondary-btn" disabled={deleting} onClick={() => setDeleteTarget(null)}>取消</button>
          <button className="primary-btn" disabled={deleting} onClick={deleteUser}>{deleting ? "删除中…" : "确认删除"}</button>
        </div>
      </dialog>
      <div className="status-line">{status}</div>
    </>
  );
}
