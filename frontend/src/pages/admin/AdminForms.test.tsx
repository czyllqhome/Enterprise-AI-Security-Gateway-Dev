import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { apiFetch } from "../../api/client";
import { UsersPage } from "./UsersPage";
import { ApiKeysPage } from "./ApiKeysPage";
import { ConfigurationPage } from "./ConfigurationPage";
import { ScannersPage } from "./ScannersPage";

vi.mock("../../api/client", () => ({ apiFetch: vi.fn() }));
vi.mock("../../state/AuthContext", () => ({ useAuth: () => ({ user: { id: 1, role: "admin" } }), useDemoAdmin: () => false }));
const api = vi.mocked(apiFetch);
const catalog = { providers: [{
  provider: "openai", display_name: "OpenAI", requires_api_key: true, masked_api_key: "demo****1234",
  base_url: "https://example.com", default_model: "example", models: ["example"],
}] };

beforeEach(() => {
  api.mockReset();
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute("open", ""); };
  HTMLDialogElement.prototype.close = function () { this.removeAttribute("open"); };
});
afterEach(cleanup);

it("submits Microsoft identity fields without a previously entered local password", async () => {
  api.mockResolvedValue([]);
  render(<UsersPage />);
  await screen.findByText("暂无用户。");
  fireEvent.click(screen.getByRole("button", { name: "创建用户" }));
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.change(dialog.getByLabelText("初始密码"), { target: { value: "local-only" } });
  fireEvent.change(dialog.getByLabelText("账号类型"), { target: { value: "microsoft" } });
  expect(dialog.queryByLabelText("初始密码")).toBeNull();
  fireEvent.change(dialog.getByLabelText("租户 ID"), { target: { value: "tenant" } });
  fireEvent.change(dialog.getByLabelText("对象 ID"), { target: { value: "object" } });
  fireEvent.change(dialog.getByLabelText("显示名称"), { target: { value: "Alice" } });
  fireEvent.change(dialog.getByLabelText("角色"), { target: { value: "admin" } });
  fireEvent.click(dialog.getByRole("button", { name: "创建用户" }));
  expect(await screen.findByText("用户已创建。")).toBeTruthy();
  expect(api).toHaveBeenCalledWith("/api/admin/users/microsoft", {
    method: "POST",
    body: JSON.stringify({ tenant_id: "tenant", object_id: "object", display_name: "Alice", role: "admin", is_active: true }),
  });
});

it("resets a local account password using the selected user's id and a masked field", async () => {
  api.mockResolvedValue([{ id: 7, username: "alice", display_name: "Alice", role: "user", auth_source: "local", is_active: true }]);
  render(<UsersPage />);
  fireEvent.click(await screen.findByRole("button", { name: "重置密码" }));
  const input = screen.getByLabelText("新密码") as HTMLInputElement;
  expect(input.type).toBe("password");
  fireEvent.change(input, { target: { value: "new-test-value" } });
  fireEvent.click(screen.getByRole("button", { name: "确认重置" }));
  expect(await screen.findByText("密码已重置。")).toBeTruthy();
  expect(api).toHaveBeenCalledWith("/api/admin/users/7/reset-password", {
    method: "POST", body: JSON.stringify({ new_password: "new-test-value" }),
  });
});

it("clears a stored provider key only after explicit confirmation", async () => {
  api.mockResolvedValue(catalog);
  render(<ApiKeysPage />);
  await screen.findByText("demo****1234");
  fireEvent.click(screen.getByRole("button", { name: "清除密钥" }));
  expect(screen.getByRole("dialog", { name: "清除现有密钥" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  expect(api.mock.calls.some(([, options]) => options?.method === "POST")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "清除密钥" }));
  fireEvent.click(screen.getByRole("button", { name: "清除并保存" }));
  expect(await screen.findByText("已清除密钥并保存配置。")).toBeTruthy();
  expect(api).toHaveBeenCalledWith("/api/providers", {
    method: "POST",
    body: JSON.stringify({ provider: "openai", api_key: "", base_url: "https://example.com", clear_api_key: true, default_model: "example", models: ["example"] }),
  });
});

it("masks and discards a newly submitted key, preserving model list parsing", async () => {
  api.mockResolvedValue(catalog);
  render(<ApiKeysPage />);
  await screen.findByText("demo****1234");
  const key = screen.getByLabelText("API 密钥") as HTMLInputElement;
  expect(key.type).toBe("password");
  fireEvent.change(key, { target: { value: "example-test-key" } });
  fireEvent.change(screen.getByLabelText("模型列表"), { target: { value: "example, second\nthird " } });
  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  expect(await screen.findByText("配置已保存。")).toBeTruthy();
  expect(key.value).toBe("");
  expect(api).toHaveBeenCalledWith("/api/providers", {
    method: "POST",
    body: JSON.stringify({
      provider: "openai", api_key: "example-test-key", base_url: "https://example.com",
      default_model: "example", models: ["example", "second", "third"],
    }),
  });
});

it("previews and saves the selected storage profile without discarding the other path", async () => {
  const paths = { windows_storage_path: "D:/files", linux_storage_path: "/var/files" };
  api.mockResolvedValue({ ...paths, active_storage_profile: "windows", max_upload_mb: 12, per_user_subdirectories: true });
  render(<ConfigurationPage />);
  await screen.findByText("D:/files");
  fireEvent.change(screen.getByLabelText("运行环境"), { target: { value: "linux" } });
  expect(screen.getByText("/var/files")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("按用户名创建独立的存储目录"));
  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  expect(await screen.findByText("文件配置已保存。")).toBeTruthy();
  expect(api).toHaveBeenCalledWith("/api/file-review/settings", {
    method: "PUT", body: JSON.stringify({ active_storage_profile: "linux", ...paths, per_user_subdirectories: false }),
  });
});

it("keeps the enabled scanners and strict mode in sync while switching the business model", async () => {
  const data = {
    enabled_scanners: ["pii"], strict_mode: true,
    scanners: [{ id: "pii", name: "PII", enabled: true, available: true, active: true, detail: "Local" }],
    business_sensitive_config: {
      provider: "ollama", model: "local", configured: true, detail: "Local",
      options: [
        { provider: "ollama", model: "local", label: "Ollama" },
        { provider: "qwen", model: "remote", label: "Qwen" },
      ],
    },
  };
  api.mockImplementation(async (path, options) => {
    if (path.endsWith("/image-recognition")) throw new Error("测试环境未配置图片审核");
    if (options?.method === "PUT") {
      const payload = JSON.parse(String(options.body));
      if (path.endsWith("/business-sensitive")) Object.assign(data.business_sensitive_config, payload);
      else Object.assign(data, payload);
    }
    return { ...data };
  });
  render(<ScannersPage />);
  fireEvent.change(await screen.findByLabelText("提供商"), { target: { value: "qwen" } });
  fireEvent.click(screen.getByLabelText("严格模式"));
  await screen.findByText("严格模式已关闭。");
  expect(api).toHaveBeenCalledWith("/api/console/scanners", {
    method: "PUT", body: JSON.stringify({ enabled_scanners: ["pii"], strict_mode: false }),
  });
  fireEvent.click(screen.getByLabelText("启用个人身份信息检测规则"));
  await screen.findByText("检测规则开关已更新。");
  expect(api).toHaveBeenCalledWith("/api/console/scanners", {
    method: "PUT", body: JSON.stringify({ enabled_scanners: [], strict_mode: false }),
  });
  fireEvent.click(screen.getByRole("button", { name: "保存模型" }));
  await screen.findByText("商务敏感内容识别模型已更新。");
  expect(api).toHaveBeenCalledWith("/api/console/scanners/business-sensitive", {
    method: "PUT", body: JSON.stringify({ provider: "qwen", model: "remote" }),
  });
});
