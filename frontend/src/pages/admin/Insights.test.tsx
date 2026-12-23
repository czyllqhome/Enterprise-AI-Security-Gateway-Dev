import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { apiFetch } from "../../api/client";
import { DashboardPage } from "./DashboardPage";
import { TokenUsagePage } from "./TokenUsagePage";

vi.mock("../../api/client", () => ({ apiFetch: vi.fn() }));
vi.mock("../../state/AuthContext", () => ({ useDemoAdmin: () => false }));
const api = vi.mocked(apiFetch);
beforeEach(() => { api.mockReset(); });
afterEach(cleanup);

it("retains the active PII engine, request windows and drill-downs on sparse data", async () => {
  const summary = { total: 0, needs_review: 0, blocked: 0, risk_count: 0, requests_per_minute: 0, sparkline: [] };
  api.mockResolvedValueOnce({
    total_requests: 7, blocked_requests: 0, review_required_requests: 0, pii_requests: 0, business_sensitive_requests: 0,
    confirmed_sensitive_sends: 0, active_users: 1,
    trend: [{ ...summary, label: "05-23" }],
    request_windows: [{ ...summary, key: "24h" }, { ...summary, key: "7d", total: 7 }],
    governance: { active_scanners: 1, total_scanners: 1, configured_providers: 1, audit_logs: 0, uploaded_files: 0, high_risk_files: 0 },
    top_risk_users: [], use_cases: [], incidents: [], intervention_types: [], intervention_trend: [],
  }).mockResolvedValueOnce({
    scanners: [{ id: "pii", name: "PII · Presidio", enabled: true, available: true, active: true, detail: "已载入" }],
  });
  render(<DashboardPage />);
  const scanner = await screen.findByRole("button", { name: /PII · Presidio/ });
  fireEvent.click(scanner);
  expect(screen.getByText("已载入")).toBeTruthy();
  fireEvent.keyDown(window, { key: "Escape" });
  expect(screen.queryByText("已载入")).toBeNull();
  const week = screen.getByRole("button", { name: "7 天" });
  fireEvent.click(week);
  expect(week.getAttribute("aria-pressed")).toBe("true");
  expect(screen.getByText(/共 7 次请求/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /05-23 请求/ }));
  expect(screen.getByText("拦截比例 —")).toBeTruthy();
  expect(screen.getByText("暂无风险命中记录")).toBeTruthy();
});

it("explains user totals, scanned inputs, replies and the configured threshold on hover, focus or tap", async () => {
  api.mockResolvedValueOnce({
    token_limit: 8000, total_tokens: 0, total_requests: 0, total_users: 0, over_limit_events: 0,
    input_tokens: 0, output_tokens: 0, encoding_name: "test", trend: [], users: [],
  });
  render(<TokenUsagePage />);
  const table = within(await screen.findByRole("table"));
  const total = table.getByRole("columnheader", { name: "总量" });
  fireEvent.mouseEnter(total);
  expect(screen.getByRole("tooltip").textContent).toContain("累计输入 Token + 累计输出 Token");
  fireEvent.mouseLeave(total);
  expect(screen.queryByRole("tooltip")).toBeNull();
  const pair = table.getByRole("button", { name: "输入 / 输出" });
  fireEvent.focus(pair);
  const tip = screen.getByRole("tooltip");
  expect(pair.getAttribute("aria-describedby")).toBe(tip.id);
  expect(tip.textContent).toMatch(/原文.*脱敏文本.*拦截.*原始回复.*计 0/);
  fireEvent.keyDown(window, { key: "Escape" });
  expect(screen.queryByRole("tooltip")).toBeNull();
  fireEvent.click(table.getByRole("button", { name: "最大单次输入 / 阈值" }));
  expect(screen.getByRole("tooltip").textContent).toContain("达到或超过 8,000 Token");
  fireEvent.scroll(window);
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("retries usage loading, filters by model and distinguishes approaching from hitting the limit", async () => {
  const base = {
    primary_provider: "local", latest_activity: null, request_count: 1, input_tokens: 95, max_input_tokens: 95,
    output_tokens: 0, total_tokens: 95, utilization_percent: 95, risk_level: "limit", over_limit_events: 0,
  };
  api.mockRejectedValueOnce(new Error("加载失败")).mockResolvedValueOnce({
    token_limit: 100, total_tokens: 195, total_requests: 2, total_users: 2, over_limit_events: 1,
    input_tokens: 195, output_tokens: 0, encoding_name: "test", trend: [{ label: "05-23", input_tokens: 195, output_tokens: 0 }],
    users: [
      { ...base, username: "Ada", primary_model: "alpha", max_input_tokens: 100, total_tokens: 100, input_tokens: 100, over_limit_events: 1, utilization_percent: 100 },
      { ...base, username: "Kai", primary_model: "beta" },
    ],
  });
  render(<TokenUsagePage />);
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "刷新" }));
  const table = within(await screen.findByRole("table"));
  expect(screen.getByRole("img", { name: /05-23 .*总量 195/ })).toBeTruthy();
  expect(table.getByText("1 次达限")).toBeTruthy();
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "BETA" } });
  expect(table.queryByText("Ada")).toBeNull();
  expect(table.getByText("Kai")).toBeTruthy();
  expect(table.getByText("接近阈值")).toBeTruthy();
});
