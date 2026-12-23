import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { UsersPage } from "./UsersPage";
import { LogsPage } from "./LogsPage";
import { apiFetch } from "../../api/client";

vi.mock("../../api/client", () => ({ apiFetch: vi.fn() }));
const auth = vi.hoisted(() => ({ role: "admin" }));
vi.mock("../../state/AuthContext", () => ({
  useAuth: () => ({ user: { id: 1, role: auth.role } }),
  useDemoAdmin: () => auth.role === "admin_demo",
}));
const admin = { id: 1, username: "admin", display_name: "Admin", role: "admin", auth_source: "local", is_active: true };
const alice = { id: 2, username: "alice", display_name: "Alice", role: "user", auth_source: "local", is_active: true };
const api = vi.mocked(apiFetch);
const event = { id: 1, action: "user_deleted", result: "success", actor_username: "admin", actor_display_name: "Admin",
  target_username: "alice", target_display_name: "Alice", auth_source: "local", reason: "completed", created_at: "2026-09-21T10:00:00Z" };

beforeEach(() => {
  auth.role = "admin";
  api.mockReset();
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute("open", ""); };
  HTMLDialogElement.prototype.close = function () { this.removeAttribute("open"); };
});
afterEach(cleanup);

it("offers Admin (Demo) for existing accounts and new users", async () => {
  api.mockResolvedValue([admin, alice]);
  render(<UsersPage />);
  const role = await screen.findByRole("combobox", { name: "alice 的角色" });
  expect(within(role).getByRole("option", { name: "Admin (Demo)" })).toBeTruthy();
  fireEvent.change(role, { target: { value: "admin_demo" } });
  await waitFor(() => expect(api).toHaveBeenCalledWith("/api/admin/users/2", {
    method: "PATCH", body: JSON.stringify({ role: "admin_demo" }),
  }));
  fireEvent.click(screen.getByRole("button", { name: "创建用户" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByRole("option", { name: "Admin (Demo)" })).toBeTruthy();
  fireEvent.change(dialog.getByLabelText("账号类型"), { target: { value: "microsoft" } });
  expect(dialog.getByRole("option", { name: "Admin (Demo)" })).toBeTruthy();
});

it("gives demo admins the same account management controls", async () => {
  auth.role = "admin_demo";
  api.mockResolvedValue([{ ...admin, role: auth.role }, { ...alice, auth_source: "microsoft", tenant_id: "hidden-id" }]);
  render(<UsersPage />);
  await screen.findByText("Alice");
  expect(screen.getByText("Microsoft")).toBeTruthy();
  expect(screen.getByText(/hidden-id/)).toBeTruthy();
  expect(screen.getByRole("button", {name: "创建用户"})).toBeTruthy();
  expect(screen.getByRole("checkbox", {name: "启用 alice"})).toBeTruthy();
  fireEvent.change(screen.getByRole("combobox", {name: "alice 的角色"}), { target: { value: "admin" } });
  await waitFor(() => expect(api).toHaveBeenCalledWith("/api/admin/users/2", {
    method: "PATCH", body: JSON.stringify({ role: "admin" }),
  }));
});

async function openDelete() {
  render(<UsersPage />);
  await screen.findByText("Alice");
  const buttons = screen.getAllByRole("button", { name: "删除" });
  expect((buttons[0] as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(buttons[1]);
  return screen.getByRole("dialog");
}

describe("User deletion", () => {
  it("confirms identity and allows cancellation without sending a request", async () => {
    api.mockResolvedValue([admin, alice]);
    const dialog = await openDelete();
    expect(within(dialog).getByText("Alice（alice）")).toBeTruthy();
    expect(within(dialog).getByText("删除后无法登录，历史日志和业务数据保留。")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(api.mock.calls.some(([, options]) => options?.method === "DELETE")).toBe(false);
  });

  it("prevents repeated deletion and refreshes after success", async () => {
    let complete!: () => void;
    let deleted = false;
    api.mockImplementation(async (_path, options) => {
      if (options?.method === "DELETE") {
        await new Promise<void>((resolve) => { complete = resolve; });
        deleted = true;
        return undefined;
      }
      return deleted ? [admin] : [admin, alice];
    });
    const dialog = await openDelete();
    fireEvent.click(within(dialog).getByRole("button", { name: "确认删除" }));
    const pending = within(dialog).getByRole("button", { name: "删除中…" });
    expect((pending as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(pending);
    expect(api.mock.calls.filter(([, options]) => options?.method === "DELETE")).toHaveLength(1);
    complete();
    await screen.findByText("用户已删除，历史日志和业务数据已保留。");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText("Alice")).toBeNull();
  });

  it("keeps the dialog and displays deletion errors", async () => {
    api.mockImplementation(async (_path, options) => {
      if (options?.method === "DELETE") throw new Error("删除失败，请重试。");
      return [admin, alice];
    });
    const dialog = await openDelete();
    fireEvent.click(within(dialog).getByRole("button", { name: "确认删除" }));
    expect((await screen.findByRole("alert")).textContent).toBe("删除失败，请重试。");
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(screen.getByText("Alice")).toBeTruthy();
  });
});

it("pages the user directory, handles a disappearing final page and searches by login method", async () => {
  const sso = { ...alice, username: "ms_example", display_name: "SSO member", auth_source: "microsoft" };
  api.mockResolvedValueOnce({ items: [admin], total: 21 })
    .mockResolvedValueOnce({ items: [alice], total: 21 })
    .mockResolvedValueOnce({ items: [], total: 20 })
    .mockResolvedValueOnce({ items: [admin], total: 20 })
    .mockResolvedValueOnce({ items: [sso], total: 1 })
    .mockResolvedValueOnce({ items: [], total: 0 });
  render(<UsersPage />);
  await screen.findByText("21 人");
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  await screen.findByText("Alice");
  expect(api).toHaveBeenLastCalledWith("/api/admin/users?limit=20&offset=20&paged=true");
  fireEvent.click(screen.getByRole("button", { name: "刷新" }));
  await screen.findByText("20 人");
  expect(api).toHaveBeenLastCalledWith("/api/admin/users?limit=20&offset=0&paged=true");
  fireEvent.change(screen.getByLabelText("按登录方式筛选"), { target: { value: "microsoft" } });
  await screen.findByText("SSO member");
  expect(api).toHaveBeenLastCalledWith("/api/admin/users?limit=20&offset=0&paged=true&auth_source=microsoft");
  fireEvent.change(screen.getByLabelText("搜索用户"), { target: { value: " nobody " } });
  await screen.findByText("没有符合当前筛选条件的用户。");
  const [url, request] = api.mock.calls[api.mock.calls.length - 1];
  expect(url).toBe("/api/admin/users/search?limit=20&offset=0");
  expect(request?.method).toBe("POST");
  expect(JSON.parse(String(request?.body))).toEqual({ keyword: "nobody", auth_source: "microsoft" });
});

describe("User management logs", () => {
  it("defaults to Prompt logs, then filters, paginates and refreshes user logs", async () => {
    api.mockImplementation(async (path) => path.startsWith("/api/logs/user-management") ? { items: [event], total: 30 } : []);
    render(<LogsPage />);
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/logs?limit=20&offset=0&paged=true"));
    fireEvent.click(screen.getByRole("button", { name: "用户管理日志" }));
    await screen.findByText("Alice");
    fireEvent.change(screen.getByLabelText("操作类型"), { target: { value: "login" } });
    await waitFor(() => expect(api.mock.calls[api.mock.calls.length - 1]?.[0]).toContain("action=login"));
    fireEvent.change(screen.getByLabelText("操作结果"), { target: { value: "failure" } });
    await waitFor(() => expect(api.mock.calls[api.mock.calls.length - 1]?.[0]).toContain("result=failure"));
    fireEvent.change(screen.getByLabelText("按登录方式筛选"), { target: { value: "local" } });
    await waitFor(() => expect(api.mock.calls[api.mock.calls.length - 1]?.[0]).toContain("auth_source=local"));
    fireEvent.change(screen.getByLabelText("搜索用户管理日志"), { target: { value: "alice" } });
    await waitFor(() => expect(api.mock.calls[api.mock.calls.length - 1]?.[0]).toBe("/api/logs/user-management/search?limit=20&offset=0"));
    await waitFor(() => expect((screen.getByRole("button", { name: "下一页" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "下一页" }));
    await waitFor(() => {
      const [url, request] = api.mock.calls[api.mock.calls.length - 1];
      expect(url).toBe("/api/logs/user-management/search?limit=20&offset=20");
      expect(request?.method).toBe("POST");
      expect(JSON.parse(String(request?.body))).toEqual({
        keyword: "alice", action: "login", result: "failure", auth_source: "local",
      });
    });
    await waitFor(() => expect((screen.getByRole("button", { name: "刷新" }) as HTMLButtonElement).disabled).toBe(false));
    const calls = api.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "刷新" }));
    await waitFor(() => expect(api.mock.calls.length).toBe(calls + 1));
    fireEvent.click(screen.getByRole("button", { name: "Prompt 日志" }));
    await screen.findByRole("searchbox", { name: "搜索 Prompt 日志" });
  });

  it("shows load errors and supports retry", async () => {
    let failed = true;
    api.mockImplementation(async (path) => {
      if (!path.startsWith("/api/logs/user-management")) return [];
      if (failed) throw new Error("无法加载日志");
      return { items: [], total: 0 };
    });
    render(<LogsPage />);
    fireEvent.click(screen.getByRole("button", { name: "用户管理日志" }));
    expect((await screen.findByRole("alert")).textContent).toBe("无法加载日志");
    failed = false;
    fireEvent.click(screen.getByRole("button", { name: "刷新" }));
    await screen.findByText("没有符合当前筛选条件的日志。");
  });
});
