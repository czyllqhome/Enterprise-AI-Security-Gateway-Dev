import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { apiFetch } from "../../api/client";
import { AuthProvider, useAuth } from "../../state/AuthContext";
import { ApiKeysPage } from "./ApiKeysPage";
import { ConfigurationPage } from "./ConfigurationPage";
import { DashboardPage } from "./DashboardPage";
import { LogsPage } from "./LogsPage";
import { ScannersPage } from "./ScannersPage";
import { TokenUsagePage } from "./TokenUsagePage";

vi.mock("../../api/client", () => ({ apiFetch: vi.fn(), setStoredToken: vi.fn() }));
const api = vi.mocked(apiFetch);
afterEach(cleanup);

function renderDemo(page: ReactElement, responses: Record<string, unknown>) {
  api.mockImplementation(async (path) => {
    if (path === "/api/auth/me") return { id: 8, role: "admin_demo" };
    if (path === "/api/console/scanners/business-sensitive") return responses["/api/console/scanners"];
    if (!(path in responses)) throw new Error("Unexpected API path " + path);
    return responses[path];
  });
  function AuthenticatedPage() {
    return useAuth().bootstrapped ? page : null;
  }
  return render(<AuthProvider><AuthenticatedPage /></AuthProvider>);
}

it("edits credentials and endpoints without viewing or submitting a model", async () => {
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute("open", ""); };
  HTMLDialogElement.prototype.close = function () { this.removeAttribute("open"); };
  const { container } = renderDemo(<ApiKeysPage />, {
    "/api/providers/openrouter": undefined,
    "/api/providers": { providers: [
      { provider: "openai", display_name: "OpenAI", configured: true, requires_api_key: true, masked_api_key: "demo****1234",
        base_url: "", default_model: "private-default", models: ["private-model"] },
      { provider: "openrouter", display_name: "OpenRouter", configured: false, requires_api_key: true,
        base_url: "https://example.com", default_model: "", models: [] },
    ] },
  });
  await screen.findByText("demo****1234");
  expect(screen.getByRole("heading", { name: "模型与密钥" })).toBeTruthy();
  expect(screen.getByPlaceholderText("地址含模型标识，留空可保留现有地址")).toBeTruthy();
  expect(screen.queryByLabelText("默认模型")).toBeNull();
  expect(screen.queryByLabelText("模型列表")).toBeNull();
  expect(screen.getByText(/自动使用平台默认模型/)).toBeTruthy();
  expect(container.innerHTML).not.toContain("private-");
  expect(screen.queryByRole("button", { name: "添加第三方平台" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "清除密钥" }));
  expect(screen.getByRole("dialog", { name: "清除现有密钥" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  fireEvent.click(screen.getByRole("button", { name: /OpenRouter/ }));
  expect(screen.getByDisplayValue("https://example.com")).toBeTruthy();
  fireEvent.change(screen.getByLabelText(/接口地址/), { target: { value: "https://example.com/v1" } });
  fireEvent.change(screen.getByLabelText("API 密钥"), { target: { value: "test-value" } });
  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  await screen.findByText("配置已保存。");
  expect(api).toHaveBeenCalledWith("/api/providers", {
    method: "POST", body: JSON.stringify({ provider: "openrouter", api_key: "test-value", base_url: "https://example.com/v1" }),
  });
  fireEvent.click(screen.getByRole("button", { name: "删除配置" }));
  fireEvent.click(screen.getByRole("button", { name: "确认删除" }));
  await screen.findByText("已删除该提供商的自定义配置。");
  expect(api).toHaveBeenCalledWith("/api/providers/openrouter", { method: "DELETE" });
});

it("edits the same storage settings and paths as an admin", async () => {
  const paths = { windows_storage_path: "D:/files", linux_storage_path: "/srv/files" };
  renderDemo(<ConfigurationPage />, {
    "/api/file-review/settings": { ...paths, active_storage_profile: "linux", max_upload_mb: 15, per_user_subdirectories: true },
  });
  await screen.findByText("/srv/files");
  fireEvent.change(screen.getByLabelText("Linux 存储路径"), { target: { value: "/srv/new" } });
  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  await screen.findByText("文件配置已保存。");
  expect(api).toHaveBeenCalledWith("/api/file-review/settings", {
    method: "PUT",
    body: JSON.stringify({ active_storage_profile: "linux", ...paths, linux_storage_path: "/srv/new", per_user_subdirectories: true }),
  });
});

const rule = { id: "pii", name: "private-engine", enabled: true, available: true, active: true, detail: "private-detail" };
const thresholds = { BUSINESS: "high", HATE: "low", INSULTS: "none", SEXUAL: "high",
  VIOLENCE: "low", MISCONDUCT: "none", PROMPT_ATTACK: "medium" };
const rules = {
  "/api/console/scanners": {
    strict_mode: true, scanners: [rule], enabled_scanners: ["pii"],
    rule_policy: { disabled_pii_types: [], disabled_topics: [], prompt_injection_sensitivity: "medium" },
    pii_config: { engine: "presidio", available: true, threshold: 0.65, models: { "private-pii": "x" } },
    business_sensitive_config: {
      provider: "bedrock", configured: true, model: "private-model", detail: "private-status",
      options: [{ provider: "bedrock", model: "", label: "AWS Bedrock" }, { provider: "openrouter", model: "", label: "OpenRouter" },
        { provider: "enterprise", model: "private-model", label: "企业自定义微调模型" }],
      enterprise: { base_url: "https://private-host.example", has_api_key: true, key_encryption_enabled: true },
    },
  },
  "/api/console/scanners/image-recognition": {
    configured: true, providers: [{ provider: "ollama", models: [] }, { provider: "openrouter", models: [] }],
    config: { mode: "both", provider: "ollama", model: "", thresholds },
  },
};

it("keeps rule switches and business platforms editable but hides the PII configuration even with an older API", async () => {
  const { container } = renderDemo(<ScannersPage />, rules);
  await screen.findByText("识别平台：AWS Bedrock");
  expect(screen.queryByText("PII 识别方案")).toBeNull();
  expect(screen.queryByLabelText("PII 识别平台")).toBeNull();
  expect(screen.queryByText("保存 PII 方案")).toBeNull();
  expect(screen.getByLabelText("电话号码")).toBeTruthy();
  expect(screen.getAllByText(/自动使用平台默认模型/)).toHaveLength(2);
  expect(within(screen.getByLabelText("提供商")).getAllByRole("option").map((o) => o.textContent)).toEqual(["AWS Bedrock", "OpenRouter"]);
  expect(container.innerHTML).not.toMatch(/private-|扫描器|Privacy Filter|spaCy|Microsoft|置信度阈值/);
  expect(screen.queryByLabelText("模型")).toBeNull();
  fireEvent.click(screen.getByLabelText("严格模式"));
  await screen.findByText("严格模式已关闭。");
  expect(api).toHaveBeenCalledWith("/api/console/scanners", {
    method: "PUT", body: JSON.stringify({ enabled_scanners: ["pii"], strict_mode: false }),
  });
  fireEvent.click(screen.getByLabelText("启用个人身份信息检测规则"));
  await screen.findByText("检测规则开关已更新。");
  expect(api).toHaveBeenCalledWith("/api/console/scanners", {
    method: "PUT", body: JSON.stringify({ enabled_scanners: [], strict_mode: true }),
  });
  expect(screen.queryByText("PII 识别方案")).toBeNull();
  fireEvent.change(screen.getByLabelText("提供商"), { target: { value: "openrouter" } });
  fireEvent.click(screen.getByRole("button", { name: "保存平台" }));
  await screen.findByText("商务敏感内容识别平台已更新。");
  expect(api).toHaveBeenCalledWith("/api/console/scanners/business-sensitive", {
    method: "PUT", body: JSON.stringify({ provider: "openrouter" }),
  });
});

it("saves image platform, mode and thresholds without a model and can restore OCR", async () => {
  renderDemo(<ScannersPage />, rules);
  const image = within(await screen.findByRole("region", { name: "图像附件识别与过滤" }));
  await image.findByText(/自动使用平台默认模型/);
  expect(image.queryByLabelText("图像审核模型")).toBeNull();
  expect(image.queryByLabelText("自定义模型名称")).toBeNull();
  expect(within(image.getByLabelText("图像审核提供商")).getAllByRole("option").map((o) => o.textContent)).toEqual(["Ollama", "OpenRouter"]);
  fireEvent.change(image.getByLabelText("图像审核提供商"), { target: { value: "openrouter" } });
  fireEvent.change(image.getByLabelText("识别模式"), { target: { value: "ocr" } });
  fireEvent.change(image.getByLabelText(/仇恨（HATE）/), { target: { value: "high" } });
  fireEvent.click(image.getByRole("button", { name: "保存图像识别配置" }));
  await image.findByText("图像识别配置已保存。");
  expect(api).toHaveBeenCalledWith("/api/console/scanners/image-recognition", {
    method: "PUT", body: JSON.stringify({ mode: "ocr", provider: "openrouter", thresholds: { ...thresholds, HATE: "high" } }),
  });
  fireEvent.click(image.getByRole("button", { name: "恢复原 OCR 审核" }));
  await image.findByText("已恢复原 OCR 审核。");
  expect(api).toHaveBeenCalledWith("/api/console/scanners/image-recognition", { method: "DELETE" });
});

it("hides rule internals but retains incident contents on the dashboard and in drill-downs", async () => {
  const { container } = renderDemo(<DashboardPage />, {
    "/api/console/scanners": { scanners: [rule], pii_config: { engine: "privacy_filter", available: true } },
    "/api/console/dashboard": {
      total_requests: 1, blocked_requests: 1, review_required_requests: 0, pii_requests: 1, business_sensitive_requests: 0,
      confirmed_sensitive_sends: 0, active_users: 1, trend: [], request_windows: [], top_risk_users: [], use_cases: [],
      intervention_types: [], intervention_trend: [],
      governance: { active_scanners: 1, total_scanners: 1, configured_providers: 1, audit_logs: 0, uploaded_files: 1, high_risk_files: 1 },
      incidents: [{ channel: "file", severity: "high", status: "failed", title: "File review: private-file", summary: "private-text", actor: "Ada" }],
    },
  });
  fireEvent.click(await screen.findByRole("button", { name: /个人身份信息/ }));
  expect(screen.getByText("个人信息过滤类别")).toBeTruthy();
  expect(screen.queryByText(/PII · OpenAI/)).toBeNull();
  expect(screen.getByText("服务可用")).toBeTruthy();
  expect(container.innerHTML).not.toMatch(/private-engine|private-detail|扫描器/);
  expect(screen.getByText("文件审核 · private-file")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /文件审核/ }));
  expect(screen.getByText("操作人 Ada")).toBeTruthy();
  expect(within(screen.getByRole("complementary")).getByText("private-text")).toBeTruthy();
});

it("allows searching by platform but never by model", async () => {
  const { container } = renderDemo(<TokenUsagePage />, {
    "/api/console/token-usage": {
      token_limit: 100, total_tokens: 42, total_requests: 1, total_users: 1, over_limit_events: 0, trend: [],
      input_tokens: 42, output_tokens: 0, encoding_name: "private-tokenizer",
      users: [{ username: "Ada", primary_provider: "OpenAI", primary_model: "private-model", request_count: 1,
        input_tokens: 42, output_tokens: 0, max_input_tokens: 42, total_tokens: 42, utilization_percent: 42,
        risk_level: "normal", over_limit_events: 0, latest_activity: null }],
    },
  });
  const table = within(await screen.findByRole("table"));
  expect(table.getByText("OpenAI")).toBeTruthy();
  expect(container.innerHTML).not.toMatch(/private-|模型/);
  const search = screen.getByRole("searchbox", { name: "搜索用户或提供商" });
  fireEvent.change(search, { target: { value: "private-model" } });
  expect(table.queryByText("Ada")).toBeNull();
  fireEvent.change(search, { target: { value: "openai" } });
  expect(table.getByText("Ada")).toBeTruthy();
});

it("keeps prompt contents searchable and displays the PII platform", async () => {
  const { container } = renderDemo(<LogsPage />, {
    "/api/logs": [{ id: 1, username: "Ada", sanitized_content: "private-content", detected_entity_types: ["EMAIL"],
      pii_engine: "presidio", decision: "blocked", created_at: "2026-12-09T02:38:05Z" }],
  });
  await screen.findByText("private-content");
  expect(screen.getByText("Microsoft")).toBeTruthy();
  expect(container.innerHTML).not.toContain("presidio");
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "private-content" } });
  expect(screen.getByText("Ada")).toBeTruthy();
});
