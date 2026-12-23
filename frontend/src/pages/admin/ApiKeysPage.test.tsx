import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { apiFetch } from "../../api/client";
import { ApiKeysPage } from "./ApiKeysPage";

vi.mock("../../api/client", () => ({ apiFetch: vi.fn() }));
const api = vi.mocked(apiFetch);
const builtin = {
  provider: "openai", display_name: "OpenAI", configured: true, requires_api_key: true, masked_api_key: "********9999",
  base_url: "https://api.example.com", default_model: "built-in", models: ["built-in"], is_custom: false,
};
const custom = {
  ...builtin, provider: "team-ai", display_name: "团队模型", is_custom: true, base_url: "https://team.example.com/v1",
  default_model: "team/fast", models: ["team/long", "team/fast"],
};
const result = { success: true, message: "连接成功", latency_ms: 68 };

beforeEach(() => {
  api.mockReset().mockResolvedValueOnce({ providers: [builtin] });
});
afterEach(cleanup);

function click(name: string) {
  fireEvent.click(screen.getByRole("button", { name }));
}
function change(name: string | RegExp, value: string) {
  fireEvent.change(screen.getByLabelText(name), { target: { value } });
}

it("uses a distinct bundled mark for each built-in platform and the generic icon for a custom platform", async () => {
  const platforms = ["openai", "qwen", "openrouter", "bedrock", "ollama"];
  api.mockReset().mockResolvedValueOnce({ providers: [
    ...platforms.map(provider => ({ ...builtin, provider, display_name: provider })), custom,
  ] });
  render(<ApiKeysPage />);
  const directory = await screen.findByRole("region", { name: "模型平台" });
  const logos = Array.from(directory.querySelectorAll("img"), img => img.getAttribute("src"));
  expect(new Set(logos).size).toBe(5);
  expect(logos.every(src => src && !src.startsWith("http"))).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: /bedrock/ }));
  expect(screen.getByRole("heading", { name: "bedrock" }).closest("header")?.querySelector("img")?.getAttribute("src")).toBe(logos[3]);
  expect(screen.getByRole("button", { name: /团队模型/ }).querySelector("img")).toBeNull();
});

it("warns before admins save keys in an environment without encryption", async () => {
  api.mockReset().mockResolvedValueOnce({ providers: [builtin], key_encryption_enabled: false });
  render(<ApiKeysPage />);
  expect(await screen.findByText(/会明文保存密钥/)).toBeTruthy();
  click("添加第三方平台");
  expect(screen.getByText(/会明文保存密钥/)).toBeTruthy();
});
async function draft() {
  render(<ApiKeysPage />);
  await screen.findByText(builtin.masked_api_key);
  click("添加第三方平台");
  change("平台名称", custom.display_name);
  change("平台标识", "Team-AI");
  change(/接口地址/, custom.base_url);
  change("API 密钥", "test-draft");
  change("模型列表", "team/long， team/fast\nteam/long");
  change("默认模型", "team/fast");
}

it("tests the draft without saving, then saves the same data, selects the new platform and discards its key", async () => {
  api.mockResolvedValueOnce(result).mockResolvedValueOnce(custom).mockResolvedValueOnce({ providers: [builtin, custom] });
  await draft();
  click("测试连接");
  expect(await screen.findByText("连接成功 · 68 ms")).toBeTruthy();
  const payload = {
    provider: custom.provider, is_custom: true, create_only: true, display_name: custom.display_name,
    api_key: "test-draft", base_url: custom.base_url, models: custom.models, default_model: custom.default_model,
  };
  expect(api).toHaveBeenCalledTimes(2);
  expect(api.mock.calls[1][0]).toBe("/api/providers/test");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual(payload);
  click("保存配置");
  await screen.findByText("配置已保存。");
  expect(api.mock.calls[2][0]).toBe("/api/providers");
  expect(JSON.parse(String(api.mock.calls[2][1]?.body))).toEqual(payload);
  expect(screen.getByRole("button", { name: /团队模型/, pressed: true })).toBeTruthy();
  expect((screen.getByLabelText("API 密钥") as HTMLInputElement).value).toBe("");
  expect(screen.queryByLabelText("平台标识")).toBeNull();
});

it("does not overwrite a platform with a duplicate identifier or retain a stale connection result", async () => {
  await draft();
  change("平台标识", "OpenAI");
  click("保存配置");
  expect(screen.getByRole("alert").textContent).toMatch(/标识已存在/);
  expect(api).toHaveBeenCalledTimes(1);
  change("平台标识", "team-ai");
  api.mockResolvedValueOnce({ success: false, message: "认证失败", latency_ms: 51 });
  click("测试连接");
  expect((await screen.findByRole("alert")).textContent).toContain("认证失败");
  change("API 密钥", "updated-test-value");
  expect(screen.queryByRole("alert")).toBeNull();
});

it("preserves a stored key when saving edits but requires a new key before testing a different URL", async () => {
  render(<ApiKeysPage />);
  await screen.findByText(builtin.masked_api_key);
  change("模型列表", "new-model");
  api.mockResolvedValueOnce(builtin).mockResolvedValueOnce({ providers: [builtin] });
  click("保存配置");
  click("移除并保存");
  await screen.findByText("配置已保存。");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({
    provider: builtin.provider, base_url: builtin.base_url, api_key: "", default_model: "new-model", models: ["new-model"],
  });
  change(/接口地址/, "https://another.example.com");
  expect((screen.getByLabelText("API 密钥") as HTMLInputElement).required).toBe(true);
  click("测试连接");
  click("保存配置");
  expect(api).toHaveBeenCalledTimes(3);
});

it("uses the management catalog and sends the selected model without submitting masked keys", async () => {
  api.mockResolvedValueOnce(result);
  render(<ApiKeysPage />);
  await screen.findByText(builtin.masked_api_key);
  expect(api.mock.calls[0][0]).toBe("/api/providers?manage=true");
  click("测试连接");
  await screen.findByText("连接成功 · 68 ms");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({
    provider: builtin.provider, api_key: "", base_url: builtin.base_url, default_model: "built-in", models: ["built-in"],
  });
});

it("adds a local OpenAI-compatible deployment with optional credentials and named models", async () => {
  render(<ApiKeysPage />);
  await screen.findByText(builtin.masked_api_key);
  click("添加企业本地平台");
  change("平台名称", "内部平台");
  change("平台标识", "internal");
  change(/接口地址/, "http://10.20.1.30:8080/v1");
  expect((screen.getByLabelText("API 密钥") as HTMLInputElement).required).toBe(false);
  change("模型 ID", "chat-local");
  click("添加模型");
  expect((screen.getByRole("button", { name: "移除模型 chat-local" }) as HTMLButtonElement).disabled).toBe(true);
  change("模型 ID", "chat-fast");
  click("添加模型");
  change("默认模型", "chat-fast");
  api.mockResolvedValueOnce(result);
  click("测试连接");
  await screen.findByText("连接成功 · 68 ms");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({
    provider: "internal", api_key: "", base_url: "http://10.20.1.30:8080/v1",
    create_only: true, is_custom: true, is_enterprise_local: true, display_name: "内部平台",
    default_model: "chat-fast", models: ["chat-local", "chat-fast"],
  });
});

it("confirms removal of the default model and disables actions for referenced models", async () => {
  const bound = { ...custom, locked_models: { "team/long": "聊天会话正在使用" }, deletion_blocked_reason: "正在使用" };
  api.mockReset().mockResolvedValueOnce({ providers: [bound] });
  render(<ApiKeysPage />);
  await screen.findByText("聊天会话正在使用");
  expect((screen.getByRole("button", { name: "删除平台" }) as HTMLButtonElement).disabled).toBe(true);
  expect((screen.getByRole("button", { name: "移除模型 team/long" }) as HTMLButtonElement).disabled).toBe(true);
  click("移除模型 team/fast");
  expect((screen.getByLabelText("默认模型") as HTMLSelectElement).value).toBe("team/long");
  click("保存配置");
  expect(screen.getByRole("dialog", { name: "确认移除模型" })).toBeTruthy();
  click("取消");
  expect(api).toHaveBeenCalledTimes(1);
  api.mockResolvedValueOnce(bound).mockResolvedValueOnce({ providers: [bound] });
  click("保存配置");
  click("移除并保存");
  await screen.findByText("配置已保存。");
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toMatchObject({ models: ["team/long"], default_model: "team/long" });
  change("模型列表", "team/fast");
  click("保存配置");
  expect(screen.getByRole("alert").textContent).toContain("聊天会话正在使用");
  expect(api).toHaveBeenCalledTimes(3);
});

it("returns to the selected platform on cancel and confirms removal of a custom platform", async () => {
  api.mockReset().mockResolvedValueOnce({ providers: [builtin, custom] });
  render(<ApiKeysPage />);
  fireEvent.click(await screen.findByRole("button", { name: /团队模型/ }));
  click("添加第三方平台");
  change("API 密钥", "unused-test-key");
  click("取消");
  expect(screen.getByRole("button", { name: /团队模型/, pressed: true })).toBeTruthy();
  expect((screen.getByLabelText("API 密钥") as HTMLInputElement).value).toBe("");
  click("删除平台");
  expect(screen.getByRole("dialog", { name: "删除自定义平台" })).toBeTruthy();
  expect(api).toHaveBeenCalledTimes(1);
  api.mockResolvedValueOnce(undefined).mockResolvedValueOnce({ providers: [builtin] });
  click("确认删除");
  await screen.findByText("已删除自定义平台。");
  expect(api).toHaveBeenCalledWith("/api/providers/team-ai", { method: "DELETE" });
  expect(screen.queryByRole("button", { name: /团队模型/ })).toBeNull();
});
