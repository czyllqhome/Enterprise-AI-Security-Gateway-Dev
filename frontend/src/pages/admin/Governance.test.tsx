import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { apiFetch } from "../../api/client";
import type { ConsoleScannersResponse, RulePolicy } from "../../api/types";
import { DashboardPage } from "./DashboardPage";
import { ScannersPage } from "./ScannersPage";

vi.mock("../../api/client", () => ({ apiFetch: vi.fn() }));
vi.mock("../../state/AuthContext", () => ({ useDemoAdmin: () => false }));
vi.mock("./ImageRecognitionPanel", () => ({ ImageRecognitionPanel: () => null }));
const api = vi.mocked(apiFetch);
const enabled = ["bancode", "prompt_injection", "ban_topics", "pii", "business_sensitive", "custom_regex"];
const dashboard = {
  total_requests: 0, blocked_requests: 0, review_required_requests: 0, pii_requests: 0, business_sensitive_requests: 0,
  confirmed_sensitive_sends: 0, active_users: 0, trend: [], request_windows: [], top_risk_users: [], use_cases: [],
  intervention_types: [], intervention_trend: [], incidents: [],
  governance: { active_scanners: 6, total_scanners: 6, configured_providers: 1, audit_logs: 0, uploaded_files: 0, high_risk_files: 0 },
};
let config: ConsoleScannersResponse;
let policy: RulePolicy;
beforeEach(() => {
  policy = { prompt_injection_sensitivity: "medium", disabled_pii_types: [], disabled_topics: [] };
  config = {
    enabled_scanners: enabled, strict_mode: true, rule_policy: policy,
    scanners: enabled.map((id) => ({ id, name: id === "pii" ? "PII · Presidio" : id, active: true, enabled: true, available: true, detail: "运行正常" })),
    pii_config: { engine: "presidio", threshold: 0.5, models: {}, available: true },
  };
  api.mockReset().mockImplementation(async (path, options) => {
    if (path === "/api/console/dashboard") return dashboard;
    if (path === "/api/console/scanners" && options?.method === "PUT") {
      const incoming = JSON.parse(String(options.body));
      config = { ...config, ...incoming, rule_policy: { ...config.rule_policy, ...incoming.rule_policy } };
    }
    if (path === "/api/console/scanners/pii" && options?.method === "PUT") {
      config = { ...config, pii_config: { ...config.pii_config, ...JSON.parse(String(options.body)) } };
    }
    return config;
  });
});
afterEach(cleanup);

it("shows the current scope of all six cards, including excluded items, on hover, focus or click", async () => {
  policy.disabled_topics = ["harassment"];
  policy.disabled_pii_types = ["email"];
  render(<DashboardPage />);
  expect(await screen.findByRole("heading", { name: "AI 治理总览" })).toBeTruthy();
  const region = within(await screen.findByRole("region", { name: "检测规则运行状态" }));
  const cards = region.getAllByRole("button");
  expect(cards).toHaveLength(6);
  const panel = () => within(region.getByRole("complementary"));
  fireEvent.mouseEnter(cards[2]);
  expect(panel().getAllByRole("listitem")).toHaveLength(10);
  expect(panel().getByText("政治话题")).toBeTruthy();
  expect(panel().getByText("毒品相关")).toBeTruthy();
  expect(panel().getByText(/地缘政治/)).toBeTruthy();
  expect(panel().getByText(/戒毒求助/)).toBeTruthy();
  expect(panel().getByText("招聘与职场歧视")).toBeTruthy();
  expect(panel().getByText("已关闭 · 骚扰与威胁")).toBeTruthy();
  expect(panel().queryByText("骚扰与威胁")).toBeNull();
  fireEvent.mouseLeave(cards[2]);
  await waitFor(() => expect(region.queryByRole("complementary")).toBeNull());
  fireEvent.focus(cards[0]);
  expect(panel().getByText("函数与类声明")).toBeTruthy();
  fireEvent.mouseEnter(cards[1]);
  expect(panel().getByText("识别强度 · 中")).toBeTruthy();
  expect(panel().getByText("伪造系统消息")).toBeTruthy();
  fireEvent.click(cards[3]);
  expect(panel().getByText("IP 地址")).toBeTruthy();
  expect(panel().queryByText("私人网址")).toBeNull();
  expect(panel().getByText("已关闭 · 电子邮箱")).toBeTruthy();
  fireEvent.keyDown(window, { key: "Escape" });
  expect(region.queryByRole("complementary")).toBeNull();
  fireEvent.mouseEnter(cards[4]);
  expect(panel().getByText("合同条款")).toBeTruthy();
  fireEvent.click(cards[5]);
  expect(panel().getByText("API 密钥")).toBeTruthy();
  expect(panel().queryByText("电子邮箱")).toBeNull();
  fireEvent.click(panel().getByRole("button", { name: "关闭详情" }));
  expect(region.queryByRole("complementary")).toBeNull();
});

it.each([
  ["politics", "政治话题", "毒品相关", /地缘政治/],
  ["drugs", "毒品相关", "政治话题", /戒毒求助/],
] as const)("saves %s independently and shows its exclusion in the overview", async (id, label, other, scope) => {
  const settings = render(<ScannersPage />);
  const panel = within(await screen.findByRole("region", { name: "内容安全 · 违规主题" }));
  expect(panel.getByText("已选 11 / 11")).toBeTruthy();
  fireEvent.click(panel.getByLabelText(label));
  expect(panel.getByText("已选 10 / 11")).toBeTruthy();
  expect((panel.getByLabelText(other) as HTMLInputElement).checked).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "保存过滤策略" }));
  await screen.findByText("文本过滤策略已保存。");
  expect(config.rule_policy?.disabled_topics).toEqual([id]);
  settings.unmount();
  render(<DashboardPage />);
  fireEvent.click(await screen.findByRole("button", { name: /内容安全.*10 类主题/ }));
  const detail = within(screen.getByRole("complementary", { name: "内容安全识别范围" }));
  expect(detail.getByText("已关闭 · " + label)).toBeTruthy();
  expect(detail.getByText(other)).toBeTruthy();
  expect(detail.queryByText(scope)).toBeNull();
});

it("saves changed policy fields only, retains unsaved edits across rule switches and restores defaults explicitly", async () => {
  render(<ScannersPage />);
  const panel = within(await screen.findByRole("region", { name: "文本过滤策略" }));
  const injection = within(panel.getByRole("group", { name: "提示词注入检测强度" }));
  const save = panel.getByRole("button", { name: "保存过滤策略" }) as HTMLButtonElement;
  expect(save.disabled).toBe(true);
  fireEvent.click(injection.getByLabelText("高"));
  fireEvent.click(panel.getByLabelText("电子邮箱"));
  fireEvent.click(panel.getByLabelText("招聘与职场歧视"));
  expect(panel.getByText(/原文发送给对话模型/)).toBeTruthy();
  fireEvent.click(screen.getByLabelText("严格模式"));
  await screen.findByText("严格模式已关闭。");
  expect((panel.getByLabelText("电子邮箱") as HTMLInputElement).checked).toBe(false);
  fireEvent.click(save);
  await panel.findByText("文本过滤策略已保存。");
  expect(JSON.parse(String(api.mock.lastCall?.[1]?.body))).toEqual({ rule_policy: {
    prompt_injection_sensitivity: "high", disabled_pii_types: ["email"], disabled_topics: ["workplace_discrimination"],
  } });
  expect(save.disabled).toBe(true);
  fireEvent.click(injection.getByLabelText("低"));
  fireEvent.click(save);
  await panel.findByText("文本过滤策略已保存。");
  expect(JSON.parse(String(api.mock.lastCall?.[1]?.body))).toEqual({ rule_policy: { prompt_injection_sensitivity: "low" } });
  fireEvent.click(panel.getByText("恢复默认"));
  expect((panel.getByLabelText("电子邮箱") as HTMLInputElement).checked).toBe(true);
  expect(config.rule_policy?.disabled_pii_types).toEqual(["email"]);
  fireEvent.click(save);
  await panel.findByText("文本过滤策略已保存。");
  expect(config.rule_policy).toEqual(policy);
  expect(config.strict_mode).toBe(false);
});

it("keeps the draft on failure and allows undo without changing the server", async () => {
  render(<ScannersPage />);
  const panel = within(await screen.findByRole("region", { name: "文本过滤策略" }));
  const phone = panel.getByLabelText("电话号码") as HTMLInputElement;
  fireEvent.click(phone);
  api.mockRejectedValueOnce(new Error("策略保存失败"));
  fireEvent.click(panel.getByText("保存过滤策略"));
  await panel.findByRole("alert");
  expect(phone.checked).toBe(false);
  fireEvent.click(panel.getByText("撤销修改"));
  expect(phone.checked).toBe(true);
  expect(panel.queryByRole("alert")).toBeNull();
});

it("saves, edits, disables and removes business rules without resetting unrelated policies", async () => {
  policy.disabled_topics = ["politics"];
  const view = render(<ScannersPage />);
  const panel = within(await screen.findByRole("region", { name: "商务敏感规则" }));
  const save = panel.getByRole("button", { name: "保存商务规则" }) as HTMLButtonElement;
  const submit = async () => {
    fireEvent.click(save);
    await panel.findByText("商务敏感规则已保存。");
  };
  fireEvent.click(panel.getByText("新增规则"));
  expect(save.disabled).toBe(true);
  fireEvent.change(panel.getByLabelText("规则名称"), { target: { value: "内部项目代号" } });
  fireEvent.change(panel.getByLabelText(/关键词（/), { target: { value: "星舟蓝图\n  Pilot.X  " } });
  fireEvent.click(panel.getByLabelText("价格与折扣"));
  await submit();
  expect(config.rule_policy?.custom_business_rules).toEqual([
    { name: "内部项目代号", keywords: ["星舟蓝图", "Pilot.X"], enabled: true },
  ]);
  expect(config.rule_policy?.disabled_business_categories).toEqual(["pricing"]);
  expect(config.rule_policy?.disabled_topics).toEqual(["politics"]);
  expect(panel.queryByLabelText("规则名称")).toBeNull();
  fireEvent.click(panel.getByLabelText("启用规则 内部项目代号"));
  fireEvent.click(panel.getByRole("button", { name: "编辑规则 内部项目代号", expanded: false }));
  fireEvent.change(panel.getByLabelText("规则名称"), { target: { value: "项目代号" } });
  await submit();
  expect(config.rule_policy?.custom_business_rules?.[0].enabled).toBe(false);
  expect(Object.keys(JSON.parse(String(api.mock.lastCall?.[1]?.body)).rule_policy)).toEqual(["custom_business_rules"]);
  view.unmount();
  const dashboardView = render(<DashboardPage />);
  fireEvent.click(await screen.findByRole("button", { name: /商务敏感内容/ }));
  expect(screen.getByText("已关闭 · 价格与折扣、自定义 · 项目代号")).toBeTruthy();
  dashboardView.unmount();
  render(<ScannersPage />);
  fireEvent.click(await screen.findByLabelText("删除规则 项目代号"));
  fireEvent.click(screen.getByRole("button", { name: "保存商务规则" }));
  await screen.findByText("商务敏感规则已保存。");
  expect(config.rule_policy?.custom_business_rules).toEqual([]);
});

it("pages and filters 30 rules while saving edits by their original positions", async () => {
  policy.custom_business_rules = Array.from({ length: 30 }, (_, i) => ({
    name: "规则" + (i + 1), keywords: ["Pilot-" + (i + 1)], enabled: i !== 26,
  }));
  render(<ScannersPage />);
  const panel = within(await screen.findByRole("region", { name: "商务敏感规则" }));
  const search = () => panel.getByRole("searchbox", { name: "搜索规则名称或关键词" });
  expect(panel.getAllByLabelText(/编辑规则 /)).toHaveLength(5);
  expect(panel.getByText("1 / 6")).toBeTruthy();
  expect(panel.getByText<HTMLButtonElement>("新增规则").disabled).toBe(true);
  fireEvent.click(panel.getByLabelText("下一页"));
  fireEvent.click(panel.getByLabelText("启用规则 规则6"));
  fireEvent.change(search(), { target: { value: "ｐｉｌｏｔ-27" } });
  expect(panel.getAllByLabelText(/编辑规则 /)).toHaveLength(1);
  fireEvent.click(panel.getByLabelText("编辑规则 规则27"));
  fireEvent.change(panel.getByLabelText(/关键词（/), { target: { value: "新代号" } });
  fireEvent.click(panel.getByText("完成编辑"));
  fireEvent.click(panel.getByText("清空筛选"));
  fireEvent.change(panel.getByLabelText("规则状态"), { target: { value: "disabled" } });
  expect(panel.getAllByLabelText(/编辑规则 /)).toHaveLength(2);
  fireEvent.click(panel.getByLabelText("删除规则 规则6"));
  fireEvent.click(panel.getByText("新增规则"));
  expect(panel.getByText("6 / 6")).toBeTruthy();
  fireEvent.change(panel.getByLabelText("规则名称"), { target: { value: "新项目" } });
  fireEvent.click(panel.getByLabelText("上一页"));
  expect(panel.getByText<HTMLButtonElement>("保存商务规则").disabled).toBe(true);
  fireEvent.click(panel.getByText("定位规则"));
  expect(panel.getByLabelText<HTMLInputElement>("规则名称").value).toBe("新项目");
  fireEvent.change(panel.getByLabelText(/关键词（/), { target: { value: "内部" } });
  fireEvent.click(panel.getByText("保存商务规则"));
  await panel.findByText("商务敏感规则已保存。");
  const saved = config.rule_policy?.custom_business_rules;
  expect(saved).toHaveLength(30);
  expect(saved?.[5].name).toBe("规则7");
  expect(saved?.[25]).toEqual({ name: "规则27", keywords: ["新代号"], enabled: false });
  expect(saved?.[29].name).toBe("新项目");
});

it("submits enterprise credentials only on model save and clears the password on success or provider change", async () => {
  const url = "https://company.example/v1";
  const provider = "enterprise";
  const model = "private-classifier";
  const enterprise = { base_url: "", has_api_key: false, key_encryption_enabled: false };
  const options = [
    { provider: "ollama" as const, model: "local", label: "Ollama", description: "" },
    { provider: "enterprise" as const, model: "", label: "企业自定义微调模型", description: "" },
  ];
  const business = { provider: "ollama" as const, model: "local", configured: true, detail: "", options, enterprise };
  config.business_sensitive_config = business;
  render(<ScannersPage />);
  const panel = within(await screen.findByRole("region", { name: "商务敏感内容识别" }));
  const switchTo = (value: string) => fireEvent.change(panel.getByLabelText("提供商"), { target: { value } });
  switchTo(provider);
  expect(panel.getByText(/明文保存密钥/)).toBeTruthy();
  const button = panel.getByText<HTMLButtonElement>("保存模型");
  const key = panel.getByLabelText<HTMLInputElement>("API 密钥");
  expect(key.type).toBe("password");
  fireEvent.change(panel.getByLabelText("模型 ID"), { target: { value: model } });
  fireEvent.change(panel.getByLabelText(/Base URL/), { target: { value: url + "/" } });
  expect(button.disabled).toBe(true);
  fireEvent.change(key, { target: { value: "test-key" } });
  api.mockResolvedValueOnce({ ...config, business_sensitive_config: {
    ...business, provider, model, enterprise: { ...enterprise, has_api_key: true, base_url: url },
  } });
  fireEvent.click(button);
  await panel.findByText("商务敏感内容识别模型已更新。");
  expect(api.mock.lastCall?.[0]).toBe("/api/console/scanners/business-sensitive");
  expect(JSON.parse(String(api.mock.lastCall?.[1]?.body))).toEqual({ provider, model, base_url: url, api_key: "test-key" });
  expect(key.value).toBe("");
  expect(button.disabled).toBe(false);
  fireEvent.change(panel.getByLabelText(/Base URL/), { target: { value: url + "/new" } });
  expect(button.disabled).toBe(true);
  fireEvent.change(key, { target: { value: "discard-key" } });
  switchTo("ollama");
  expect(panel.queryByLabelText("API 密钥")).toBeNull();
  switchTo(provider);
  expect(panel.getByLabelText<HTMLInputElement>("API 密钥").value).toBe("");
  expect(panel.getByLabelText<HTMLInputElement>(/Base URL/).value).toBe(url);
  fireEvent.click(panel.getByText("保存模型"));
  await panel.findByText("商务敏感内容识别模型已更新。");
  expect(JSON.parse(String(api.mock.lastCall?.[1]?.body))).toEqual({ provider, model, base_url: url });
});

it("edits only the expanded rule, merges local keyword lists, and keeps model changes separate", async () => {
  policy.custom_business_rules = [
    { name: "代号", keywords: ["Pilot"], enabled: true },
    { name: "报价", keywords: ["报价单"], enabled: false },
  ];
  config.business_sensitive_config = {
    provider: "ollama", model: "local", configured: true, detail: "已就绪",
    options: [{ provider: "ollama", model: "local", label: "Ollama", description: "" }],
  };
  render(<ScannersPage />);
  const section = within(await screen.findByRole("region", { name: "商务敏感规则" }));
  expect(section.getByRole("region", { name: "商务敏感内容识别" })).toBeTruthy();
  expect(screen.queryByText("主题专项评估")).toBeNull();
  expect(section.queryByLabelText("规则名称")).toBeNull();
  fireEvent.click(section.getByRole("button", { name: "编辑规则 报价" }));
  fireEvent.click(section.getByRole("button", { name: "编辑规则 代号" }));
  expect(section.getByLabelText<HTMLInputElement>("规则名称").value).toBe("代号");
  const upload = (name: string, content: string) => fireEvent.change(section.getByLabelText("选择关键词文件"), {
    target: { files: [new File([content], name)] },
  });
  upload("list.TXT", "\uFEFFＰＩＬＯＴ\r\n 星舟蓝图 \r\n\r\n星舟蓝图");
  await section.findByText("已追加 1 个关键词，跳过 2 个重复项。");
  upload("more.csv", '星舟蓝图,"采购,计划"，财务\n"产品""A"""');
  await section.findByText("已追加 3 个关键词，跳过 1 个重复项。");
  const expected = ["Pilot", "星舟蓝图", "采购,计划", "财务", '产品"A"'];
  expect(section.getByLabelText<HTMLTextAreaElement>(/关键词（/).value).toBe(expected.join("\n"));
  expect(api).toHaveBeenCalledTimes(1);
  fireEvent.click(section.getByText("完成编辑"));
  expect(section.getByText("5 个关键词")).toBeTruthy();
  expect(section.queryByLabelText("规则名称")).toBeNull();
  fireEvent.click(section.getByText("保存模型"));
  await section.findByText(/识别模型已更新/);
  expect(section.getByText("5 个关键词")).toBeTruthy();
  fireEvent.click(section.getByText("保存商务规则"));
  await section.findByText("商务敏感规则已保存。");
  expect(config.rule_policy?.custom_business_rules).toEqual([
    { name: "代号", enabled: true, keywords: expected }, policy.custom_business_rules[1],
  ]);
});

it("preserves the draft on invalid imports or a failed save and collapses it on undo", async () => {
  policy.custom_business_rules = [{ name: "代号", keywords: ["Pilot"], enabled: true }];
  render(<ScannersPage />);
  const section = within(await screen.findByRole("region", { name: "商务敏感规则" }));
  fireEvent.click(section.getByText("代号"));
  const textarea = section.getByLabelText<HTMLTextAreaElement>(/关键词（/);
  fireEvent.change(textarea, { target: { value: "Pilot\n草稿" } });
  for (const [file, problem] of [
    [new File([""], "empty.txt"), /没有关键词/],
    [new File(["x"], "wrong.xlsx"), /请选择 TXT/],
    [new File(['"bad'], "wrong.csv"), /CSV 格式/],
    [new File([new Uint8Array([0xff])], "bad.txt"), /UTF-8 编码/],
    [new File(["字".repeat(65)], "long.txt"), /最多 64 字/],
    [new File([Array.from({ length: 11 }, (_, i) => i).join(",")], "many.csv"), /合并后共 13/],
    [new File(["x".repeat(65537)], "large.txt"), /64 KB/],
  ] as const) {
    fireEvent.change(section.getByLabelText("选择关键词文件"), { target: { files: [file] } });
    await waitFor(() => expect(section.getByRole("alert").textContent).toMatch(problem));
    expect(textarea.value).toBe("Pilot\n草稿");
  }
  api.mockRejectedValueOnce(new Error("未保存"));
  fireEvent.click(section.getByText("保存商务规则"));
  await section.findByText("未保存");
  expect(section.getByLabelText<HTMLTextAreaElement>(/关键词（/).value).toBe("Pilot\n草稿");
  fireEvent.click(section.getByText("撤销修改"));
  expect(section.getByText("1 个关键词")).toBeTruthy();
  expect(section.queryByLabelText("规则名称")).toBeNull();
});

it("applies lower confidence thresholds for higher PII sensitivity and hides unsupported options", async () => {
  render(<ScannersPage />);
  const level = within(await screen.findByRole("group", { name: "PII 识别强度" }));
  for (const [label, threshold] of [["高", 0.3], ["低", 0.8], ["中", 0.5]] as const) {
    fireEvent.click(level.getByLabelText(label));
    fireEvent.click(screen.getByText("保存 PII 方案"));
    await screen.findByText(/PII 方案已更新/);
    expect(config.pii_config?.threshold).toBe(threshold);
  }
  fireEvent.change(screen.getByLabelText("全局 PII 引擎"), { target: { value: "privacy_filter" } });
  expect(screen.queryByRole("group", { name: "PII 识别强度" })).toBeNull();
  expect(screen.getByText(/不支持置信度调节/)).toBeTruthy();
});
