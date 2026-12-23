import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Link, MemoryRouter, useLocation } from "react-router-dom";
import type { LogEntry } from "../../api/types";
import { apiFetch } from "../../api/client";
import { LogsPage } from "./LogsPage";

vi.mock("../../api/client", () => ({ apiFetch: vi.fn() }));
vi.mock("../../state/AuthContext", () => ({ useDemoAdmin: () => false }));
const api = vi.mocked(apiFetch);
const base: LogEntry = {
  id: 1, session_id: 1, message_id: null, scan_event_id: null,
  username: "ms_c86fad7983c44359aaeba2a40c7f1f6f", display_name: "Erik Z Chen", auth_source: "microsoft",
  decision: "blocked", sanitized_content: "SSO user prompt", detected_entity_types: [], created_at: "2026-12-09T02:38:05Z",
};
const logs: LogEntry[] = [
  base,
  { ...base, id: 2, username: "admin", display_name: "Administrator", auth_source: "local", sanitized_content: "Local user prompt" },
  { ...base, id: 3, username: "ms_legacy", display_name: null, auth_source: null, sanitized_content: "Legacy prompt" },
];

beforeEach(() => { api.mockReset(); api.mockResolvedValue(logs); });
afterEach(cleanup);

it("shows readable names and explicit login methods with a fallback for historical users", async () => {
  render(<LogsPage />);
  const microsoftName = await screen.findByText("Erik Z Chen");
  const microsoftRow = microsoftName.closest(".log-row") as HTMLElement;
  expect(within(microsoftRow).getByText("Microsoft SSO")).toBeTruthy();
  expect(within(microsoftRow).queryByText(base.username)).toBeNull();
  expect(screen.getByTitle(base.username).textContent).toContain("Erik Z Chen");
  const localRow = screen.getByText("Administrator").closest(".log-row") as HTMLElement;
  expect(within(localRow).getByText("账密登录")).toBeTruthy();
  const legacyRow = screen.getByText("ms_legacy").closest(".log-row") as HTMLElement;
  expect(within(legacyRow).getByText("登录方式未知")).toBeTruthy();
});

it.each([
  ["erik", "SSO user prompt"],
  [base.username, "SSO user prompt"],
  ["microsoft sso", "SSO user prompt"],
  ["账密登录", "Local user prompt"],
  ["登录方式未知", "Legacy prompt"],
])("filters by display name, original username or login method: %s", async (keyword, prompt) => {
  render(<LogsPage />);
  await screen.findByText("Erik Z Chen");
  fireEvent.change(screen.getByLabelText("搜索 Prompt 日志"), { target: { value: keyword } });
  expect(screen.getByText(prompt)).toBeTruthy();
  for (const log of logs.filter((log) => log.sanitized_content !== prompt)) {
    expect(screen.queryByText(log.sanitized_content)).toBeNull();
  }
});

it("accepts older API responses without identity fields", async () => {
  const { display_name: _name, auth_source: _source, ...legacy } = base;
  api.mockResolvedValue([legacy]);
  render(<LogsPage />);
  expect(await screen.findByText(base.username)).toBeTruthy();
  expect(screen.getByText("登录方式未知")).toBeTruthy();
});

it("lets admins reopen a batch from the prompt log list", async () => {
  api.mockResolvedValue([{ ...base, session_id: 17 }, logs[1]]);
  render(<LogsPage />);
  const link = await screen.findByRole("link", { name: "会话 #17" });
  expect(link.getAttribute("href")).toBe("/admin/logs?session_id=17");
  fireEvent.change(screen.getByLabelText("搜索 Prompt 日志"), { target: { value: "#17" } });
  expect(screen.getByText(base.sanitized_content)).toBeTruthy();
  expect(screen.queryByText("Local user prompt")).toBeNull();
});

it("shows topic names and supports searching readable names or original codes", async () => {
  const codes = ["BAN_TOPIC:politics", "BAN_TOPIC:drugs", "BAN_TOPIC:future-topic", "PERSON"];
  api.mockResolvedValue([{ ...base, detected_entity_types: codes }, logs[1]]);
  render(<LogsPage />);
  const hit = await screen.findByText("政治话题、毒品相关、BAN_TOPIC:future-topic、PERSON");
  expect(hit.title).toBe(codes.join("、"));
  for (const keyword of ["政治话题", "毒品", "BAN_TOPIC:drugs", "BAN_TOPIC:politics"]) {
    fireEvent.change(screen.getByLabelText("搜索 Prompt 日志"), { target: { value: keyword } });
    expect(screen.getByText(base.sanitized_content)).toBeTruthy();
    expect(screen.queryByText(logs[1].sanitized_content)).toBeNull();
  }
});

it("scopes log requests to the linked session, including decision filters, and can return to all logs", async () => {
  api.mockResolvedValueOnce([base]).mockResolvedValueOnce([base]);
  render(<MemoryRouter initialEntries={["/admin/logs?session_id=123"]}><LogsPage /></MemoryRouter>);
  expect(await screen.findByText("会话 #123")).toBeTruthy();
  await screen.findByText(base.sanitized_content);
  expect(api).toHaveBeenLastCalledWith("/api/logs?session_id=123");
  fireEvent.change(screen.getByLabelText("按处理结果筛选"), { target: { value: "blocked" } });
  await screen.findByText(base.sanitized_content);
  expect(api).toHaveBeenLastCalledWith("/api/logs?session_id=123&decision=blocked");
  fireEvent.click(screen.getByRole("link", { name: "返回全部日志" }));
  await screen.findByText(logs[1].sanitized_content);
  expect(api).toHaveBeenLastCalledWith("/api/logs");
  expect(screen.queryByText("会话 #123")).toBeNull();
});

it("does not silently fetch all logs for an invalid session link", async () => {
  render(<MemoryRouter initialEntries={["/admin/logs?session_id=-3"]}><LogsPage /></MemoryRouter>);
  expect(screen.getByRole("alert").textContent).toContain("会话编号无效");
  expect(api).not.toHaveBeenCalled();
});

const attachment = {
  id: 62, extension: ".pdf", uploaded_by: "test", display_name: "测试账号", status: "deleted",
  decision: "block", created_at: base.created_at, duration_ms: 1250,
  findings: [
    { type: "custom:内部项目代号", location: "第 2 页" },
    { type: "EMAIL_ADDRESS", location: "第 3 页" },
    { type: "image:BUSINESS", location: "图片" },
    { type: "safety:prompt_injection", location: "第 4 页" },
  ],
};

it("opens a direct attachment audit link and distinguishes revoked files from blocked reviews", async () => {
  api.mockResolvedValue({ items: [attachment], total: 1 });
  render(<MemoryRouter initialEntries={["/admin/logs?tab=attachments"]}><LogsPage /></MemoryRouter>);
  const row = within((await screen.findByText("附件 #62")).closest("tr")!);
  expect(api).toHaveBeenCalledTimes(1);
  expect(api).toHaveBeenCalledWith("/api/logs/attachments?limit=25&offset=0");
  for (const value of ["已拦截", "已移除", "测试账号", "PDF", "1.25 秒", "电子邮箱", "自定义商务 · 内部项目代号", "第 2 页"]) {
    expect(row.getByText(value)).toBeTruthy();
  }
  fireEvent.click(row.getByText("其他 2 类"));
  expect(row.getByText("图像 · 商务敏感")).toBeTruthy();
  expect(row.getByText("提示词注入")).toBeTruthy();
  api.mockResolvedValue(logs);
  fireEvent.click(screen.getByRole("button", { name: "Prompt 日志" }));
  expect(await screen.findByText("SSO user prompt")).toBeTruthy();
});

it("filters the first attachment request by linked uploader and keeps edits out of the URL", async () => {
  const query = "?tab=attachments&uploader=uat_dec23";
  function CurrentQuery() {
    return <output>{useLocation().search}</output>;
  }
  api.mockResolvedValue({ items: [attachment], total: 1 });
  render(<MemoryRouter initialEntries={["/admin/logs" + query]}><CurrentQuery /><LogsPage /></MemoryRouter>);
  const search = screen.getByLabelText("搜索附件审核日志") as HTMLInputElement;
  expect(search.value).toBe("uat_dec23");
  await screen.findByText("附件 #62");
  expect(api).toHaveBeenCalledExactlyOnceWith("/api/logs/attachments?limit=25&offset=0&keyword=uat_dec23");
  fireEvent.change(search, { target: { value: "other user" } });
  await waitFor(() => expect(api).toHaveBeenLastCalledWith("/api/logs/attachments?limit=25&offset=0&keyword=other+user"));
  expect(screen.getByText(query)).toBeTruthy();
  fireEvent.change(search, { target: { value: "" } });
  await waitFor(() => expect(api).toHaveBeenLastCalledWith("/api/logs/attachments?limit=25&offset=0"));
  expect(screen.getByText(query)).toBeTruthy();
});

it("applies another uploader link on the same attachment tab without carrying over pagination", async () => {
  api.mockResolvedValue({ items: [attachment], total: 28 });
  render(<MemoryRouter initialEntries={["/admin/logs?tab=attachments&uploader=uat_dec23"]}>
    <Link to="/admin/logs?tab=attachments&uploader=%20qa%2Bteam%40example.com%20">另一批附件</Link>
    <LogsPage />
  </MemoryRouter>);
  await screen.findByText("附件 #62");
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  await screen.findByText("附件 #62");
  expect(api).toHaveBeenLastCalledWith("/api/logs/attachments?limit=25&offset=25&keyword=uat_dec23");
  fireEvent.click(screen.getByRole("link", { name: "另一批附件" }));
  await screen.findByText("附件 #62");
  expect(screen.getByDisplayValue("qa+team@example.com")).toBeTruthy();
  expect(api).toHaveBeenLastCalledWith("/api/logs/attachments?limit=25&offset=0&keyword=qa%2Bteam%40example.com");
});

it("paginates and filters attachment history on the server, restarting at page one", async () => {
  api.mockResolvedValue({ items: [{ ...attachment, findings: [], duration_ms: null }], total: 26 });
  render(<LogsPage />);
  fireEvent.click(screen.getByRole("button", { name: "附件审核日志" }));
  await screen.findByText("附件 #62");
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  await screen.findByText("附件 #62");
  expect(api).toHaveBeenLastCalledWith("/api/logs/attachments?limit=25&offset=25");
  fireEvent.change(screen.getByLabelText("按审核结果筛选"), { target: { value: "block" } });
  await screen.findByText("附件 #62");
  expect(api).toHaveBeenLastCalledWith("/api/logs/attachments?limit=25&offset=0&decision=block");
  fireEvent.change(screen.getByLabelText("搜索附件审核日志"), { target: { value: "#62" } });
  await waitFor(() => expect(api).toHaveBeenLastCalledWith("/api/logs/attachments?limit=25&offset=0&keyword=%2362&decision=block"));
});

it("does not expose internal errors in the attachment audit", async () => {
  api.mockRejectedValue(new Error("private model name"));
  render(<MemoryRouter initialEntries={["/admin/logs?tab=attachments"]}><LogsPage /></MemoryRouter>);
  expect((await screen.findByRole("alert")).textContent).toBe("附件审核日志加载失败，请刷新重试。");
});
