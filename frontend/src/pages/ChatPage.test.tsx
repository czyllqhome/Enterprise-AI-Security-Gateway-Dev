import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { apiFetch, apiStream } from "../api/client";
import type { ChatPreview, UploadedFile } from "../api/types";
import { ChatPage } from "./ChatPage";

vi.mock("../api/client", () => ({ apiFetch: vi.fn(), apiStream: vi.fn() }));
const auth = vi.hoisted(() => ({ role: "user" }));
vi.mock("../state/AuthContext", () => ({
  useAuth: () => ({ user: { username: "test", display_name: "测试用户", role: auth.role } }),
  useDemoAdmin: () => auth.role === "admin_demo",
}));

const api = vi.mocked(apiFetch);
const stream = vi.mocked(apiStream);
const session = {
  id: 12, title: "续约计划", provider: "ollama", model: "local",
  attachment_mime_types: ["application/pdf"],
  created_at: "2026-10-01T09:00:00Z", updated_at: "2026-10-01T09:00:00Z",
};
const clean: ChatPreview = {
  session_id: session.id, scan_event_id: 8, snapshot_id: "clean-snapshot", scan_proof: "clean-proof",
  attachment_file_id: null, proof_expires_at: null, status: "clean", blocked_reason: null,
  original_message: "整理会议纪要", sanitized_message: "整理会议纪要",
  has_sensitive_data: false, detected_entities: [], entity_types: [],
  privacy_filter_hit_count: 0, custom_regex_hit_count: 0, scan_duration_ms: 35,
  scanners: ["pii"], enabled_scanners: ["pii"], degraded_scanners: [],
  business_sensitive_result: { contains_business_sensitive: false, risk_level: "low" },
  business_sensitive_findings: [],
};
const pii: ChatPreview = {
  ...clean, status: "needs_confirmation", has_sensitive_data: true, pii_engine: "presidio", pii_hit_count: 1,
  scan_event_id: 7, snapshot_id: "pii-snapshot", scan_proof: "pii-proof",
  original_message: "联系 lin@example.com", sanitized_message: "联系 [EMAIL_1]",
  entity_types: ["EMAIL_ADDRESS"],
  detected_entities: [{
    type: "EMAIL_ADDRESS", original: "lin@example.com", masked: "l**@example.com", replacement: "[EMAIL_1]",
    source: "presidio", start: 3, end: 18,
  }],
};
const business = { contains_business_sensitive: true, risk_level: "medium", summary: "包含未公开的报价" };
const blockedFile: NonNullable<UploadedFile["review_result"]> = {
  review_decision: "block", contains_business_sensitive: false, risk_level: "high", summary: "含有个人信息",
  total_chunks: 1, reviewed_chunks: 1, failed_locations: [],
  pii_result: { status: "blocked", engine: "presidio", hit_count: 1, failed_locations: [], findings: [
    { type: "EMAIL_ADDRESS", masked: "l**@example.com", location: "Page 1", start: 0, end: 15, source: "presidio" },
  ] },
};
const passedPii = { status: "passed" as const, engine: "presidio", hit_count: 0, failed_locations: [], findings: [] };
const approved = {
  ...blockedFile, review_decision: "allow" as const, risk_level: "low", summary: "审核通过", pii_result: passedPii,
};
const preview = vi.fn<() => ChatPreview>();

beforeEach(() => {
  auth.role = "user";
  preview.mockReset().mockReturnValue(clean);
  api.mockReset().mockImplementation(async (path) => {
    if (path === "/api/providers") return { providers: [{
      provider: session.provider, display_name: "Ollama", requires_api_key: false,
      default_model: session.model, models: [session.model],
    }] };
    if (path === "/api/sessions") return [session];
    if (path === "/api/sessions/12") return { ...session, messages: [] };
    if (path === "/api/chat/preview") return preview();
    throw new Error("Unexpected endpoint: " + path);
  });
  stream.mockReset().mockImplementation(async (_, options, emit) => {
    const body = JSON.parse(String(options.body));
    await emit({ event: "accepted", scan_event_id: body.scan_event_id });
    await emit({ event: "delta", text: "已整理" });
    await emit({ event: "completed", response: {
      session_id: session.id, session_title: session.title,
      user_message: { id: 1, role: "user", used_content: body.sanitized_message, created_at: session.updated_at },
      assistant_message: { id: 2, role: "assistant", used_content: "已整理完毕。", created_at: session.updated_at },
    } });
  });
});
afterEach(cleanup);

async function openChat(text: string) {
  render(<MemoryRouter><ChatPage /></MemoryRouter>);
  await screen.findByRole("heading", { name: session.title });
  const input = screen.getByRole("textbox", { name: "输入消息" }) as HTMLTextAreaElement;
  fireEvent.change(input, { target: { value: text } });
  return input;
}
function send() {
  fireEvent.click(screen.getByRole("button", { name: "发送消息" }));
}
function lastPreviewBody() {
  const requests = api.mock.calls.filter(([path]) => path === "/api/chat/preview");
  return JSON.parse(String(requests[requests.length - 1][1]?.body));
}
function uploadFile(review: UploadedFile["review_result"], id = 2, name = "contacts.pdf", mime = "application/pdf") {
  api.mockResolvedValueOnce({
    id, original_filename: name, status: "completed", content_type: mime, size_bytes: 100,
    review_result: review, review_fingerprint: "file-" + id + "-review",
  });
  const file = new File(["test"], name, { type: mime });
  fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [file] } });
  expect(api).toHaveBeenCalledWith("/api/file-review/files/upload", { method: "POST", body: expect.any(FormData) });
}

const otherSession = { ...session, id: 13, title: "新项目讨论" };

async function openTwoSessions() {
  const original = api.getMockImplementation()!;
  api.mockImplementation(async (path, options) => {
    if (path === "/api/sessions") return [session, otherSession];
    if (path === "/api/sessions/13") return { ...otherSession, messages: [] };
    return original(path, options);
  });
  return openChat("第一份草稿");
}

async function switchTo(target: typeof session) {
  fireEvent.click(screen.getByRole("button", { name: target.title }));
  await screen.findByRole("heading", { name: target.title });
}

it("isolates approved attachments and text drafts when navigating between sessions", async () => {
  const input = await openTwoSessions();
  uploadFile(approved);
  await screen.findByText("发送时将包含原文件。");
  await switchTo(otherSession);
  expect(input.value).toBe("");
  expect(screen.queryByText("contacts.pdf")).toBeNull();
  fireEvent.keyDown(input, { key: "Enter" });
  expect(preview).not.toHaveBeenCalled();
  fireEvent.change(input, { target: { value: "第二份草稿" } });
  await switchTo(session);
  expect(input.value).toBe("第一份草稿");
  expect(screen.getByText("contacts.pdf")).toBeTruthy();
  await switchTo(otherSession);
  expect(input.value).toBe("第二份草稿");
  send();
  await waitFor(() => expect(preview).toHaveBeenCalledOnce());
  expect(lastPreviewBody()).toEqual({ session_id: otherSession.id, message: "第二份草稿", attachment_file_id: null });
});

it("requires a new acknowledgement when restoring a session with a medium-risk attachment", async () => {
  await openTwoSessions();
  uploadFile({ ...approved, ...business, review_decision: "needs_confirmation" });
  fireEvent.click(await screen.findByRole("button", { name: "确认附件风险" }));
  await switchTo(otherSession);
  expect(screen.queryByText("contacts.pdf")).toBeNull();
  await switchTo(session);
  expect(await screen.findByRole("button", { name: "确认附件风险" })).toBeTruthy();
  expect(preview).not.toHaveBeenCalled();
});

it("starts a new conversation without reusing the previous draft or file", async () => {
  const input = await openChat("当前会话的草稿");
  uploadFile(approved);
  await screen.findByText("发送时将包含原文件。");
  api.mockResolvedValueOnce(otherSession).mockResolvedValueOnce([otherSession, session])
    .mockResolvedValueOnce({ ...otherSession, messages: [] });
  fireEvent.click(screen.getByRole("button", { name: "新建会话" }));
  await screen.findByRole("heading", { name: otherSession.title });
  expect(input.value).toBe("");
  expect(screen.queryByText("contacts.pdf")).toBeNull();
  expect((screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement).disabled).toBe(true);
  await switchTo(session);
  expect(input.value).toBe("当前会话的草稿");
  expect(screen.getByText("contacts.pdf")).toBeTruthy();
});

it("keeps the unsent first attachment when implicit session creation leads to review", async () => {
  api.mockResolvedValueOnce({ providers: [{
    provider: session.provider, display_name: "Ollama", models: [session.model], default_model: session.model,
    attachment_mime_types_by_model: { [session.model]: ["application/pdf"] },
  }] }).mockResolvedValueOnce([]);
  render(<MemoryRouter><ChatPage /></MemoryRouter>);
  await screen.findByText("暂无历史会话");
  const input = screen.getByRole("textbox", { name: "输入消息" }) as HTMLTextAreaElement;
  fireEvent.change(input, { target: { value: pii.original_message } });
  uploadFile(approved);
  await screen.findByText("发送时将包含原文件。");
  api.mockResolvedValueOnce(session);
  preview.mockReturnValue({ ...pii, attachment_file_id: 2 });
  send();
  fireEvent.click(await screen.findByRole("button", { name: "返回修改" }));
  expect(lastPreviewBody()).toEqual({ session_id: session.id, message: pii.original_message, attachment_file_id: 2 });
  expect(input.value).toBe(pii.original_message);
  expect(screen.getByText("contacts.pdf")).toBeTruthy();
  expect(stream).not.toHaveBeenCalled();
});

it.each(["upload", "review"])("keeps a late %s response in its originating session", async (phase) => {
  await openTwoSessions();
  const file = new File(["first"], "first.pdf", { type: "application/pdf" });
  const first = { id: 8, original_filename: file.name, content_type: file.type, size_bytes: file.size };
  let finish!: (result: unknown) => void;
  const late = new Promise(resolve => { finish = resolve; });
  if (phase === "review") {
    api.mockResolvedValueOnce({ ...first, status: "processing" }).mockResolvedValueOnce({ status: "completed" });
  }
  api.mockReturnValueOnce(late);
  fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [file] } });
  if (phase === "review") {
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/file-review/files/8"), { timeout: 4000 });
  }
  await switchTo(otherSession);
  uploadFile(approved, 9, "second.pdf");
  await screen.findByText("发送时将包含原文件。");
  await act(async () => finish({ ...first, status: "completed", review_result: approved }));
  expect(screen.getByText("second.pdf")).toBeTruthy();
  expect(screen.queryByText("first.pdf")).toBeNull();
  send();
  await waitFor(() => expect(preview).toHaveBeenCalledOnce());
  expect(lastPreviewBody()).toMatchObject({ session_id: otherSession.id, attachment_file_id: 9 });
});

it("lets demo admins chat using the platform alone and return to the console", async () => {
  auth.role = "admin_demo";
  const demoSession = { ...session, model: "" };
  api.mockResolvedValueOnce({ providers: [
    { provider: "ollama", display_name: "Ollama", models: [], default_model: "", configured: true },
    { provider: "openai", display_name: "OpenAI", models: [], default_model: "", configured: true },
  ] }).mockResolvedValueOnce([demoSession]).mockResolvedValueOnce({ ...demoSession, messages: [] });
  preview.mockReturnValue({ ...pii, pii_engine: "privacy_filter" });
  await openChat(pii.original_message);
  expect(screen.getByRole("link", { name: "进入管理平台" }).getAttribute("href")).toBe("/admin");
  expect(screen.getByRole("combobox", { name: "演示样例" })).toBeTruthy();
  expect(screen.queryByRole("combobox", { name: "模型" })).toBeNull();
  expect(screen.getByTitle("续约计划 · ollama")).toBeTruthy();
  api.mockResolvedValueOnce({ ...demoSession, provider: "openai" });
  fireEvent.change(screen.getByLabelText("模型提供商"), { target: { value: "openai" } });
  await waitFor(() => expect((screen.getByLabelText("模型提供商") as HTMLSelectElement).value).toBe("openai"));
  expect(api).toHaveBeenCalledWith("/api/sessions/12/settings", {
    method: "PATCH", body: JSON.stringify({ provider: "openai", model: "" }),
  });
  send();
  expect(await screen.findByText("将发送给 OpenAI")).toBeTruthy();
  expect(screen.queryByText(/privacy_filter/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "发送脱敏内容" }));
  await screen.findByText("已整理完毕。");
});

it("previews first and confirms the server's exact substitution and scan identifiers only on approval", async () => {
  preview.mockReturnValue(pii);
  const input = await openChat(pii.original_message);
  send();
  const review = within(await screen.findByRole("complementary", { name: "发送前检查" }));
  const changes = within(review.getByRole("region", { name: "敏感信息替换结果" }));
  expect(changes.getByText("l**@example.com")).toBeTruthy();
  expect(changes.getByText("[EMAIL_1]")).toBeTruthy();
  expect(input.readOnly).toBe(true);
  fireEvent.keyDown(input, { key: "Enter" });
  expect(preview).toHaveBeenCalledOnce();
  expect(stream).not.toHaveBeenCalled();
  fireEvent.click(review.getByRole("button", { name: "发送脱敏内容" }));
  await screen.findByText("已整理完毕。");
  expect(stream).toHaveBeenCalledOnce();
  const [path, options] = stream.mock.calls[0];
  expect(path).toBe("/api/chat/confirm/stream");
  expect(options.method).toBe("POST");
  expect(JSON.parse(String(options.body))).toEqual({
    session_id: session.id, scan_event_id: pii.scan_event_id, snapshot_id: pii.snapshot_id,
    scan_proof: pii.scan_proof, original_message: pii.original_message, sanitized_message: pii.sanitized_message,
    detected_entities: pii.detected_entities, attachment_file_id: null,
  });
  expect(screen.getByText(pii.sanitized_message)).toBeTruthy();
  expect(screen.queryByText(pii.original_message)).toBeNull();
});

it("keeps the original draft on return and scans the revised message before sending", async () => {
  preview.mockReturnValueOnce(pii);
  const input = await openChat(pii.original_message);
  send();
  fireEvent.click(await screen.findByRole("button", { name: "返回修改" }));
  expect(stream).not.toHaveBeenCalled();
  expect(input.value).toBe(pii.original_message);
  expect(input.readOnly).toBe(false);
  expect(screen.queryByRole("button", { name: "发送脱敏内容" })).toBeNull();
  fireEvent.change(input, { target: { value: clean.original_message } });
  send();
  await screen.findByText("已整理完毕。");
  expect(preview).toHaveBeenCalledTimes(2);
  expect(lastPreviewBody()).toEqual({ session_id: session.id, message: clean.original_message, attachment_file_id: null });
  expect(stream).toHaveBeenCalledOnce();
  expect(JSON.parse(String(stream.mock.calls[0][1].body)).snapshot_id).toBe(clean.snapshot_id);
});

it("requires another explicit confirmation if the stream failed before acceptance", async () => {
  preview.mockReturnValue(pii);
  stream.mockRejectedValueOnce(new Error("连接失败"));
  await openChat(pii.original_message);
  send();
  fireEvent.click(await screen.findByRole("button", { name: "发送脱敏内容" }));
  await screen.findByText("连接失败");
  expect(stream).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("button", { name: "发送脱敏内容" }));
  await screen.findByText("已整理完毕。");
  expect(stream).toHaveBeenCalledTimes(2);
});

it("waits for approval of a medium-risk business finding", async () => {
  preview.mockReturnValue({
    ...clean, status: "needs_confirmation", business_sensitive_result: business,
    business_sensitive_findings: [{ source: "prompt", result: business }],
  });
  await openChat(clean.original_message);
  send();
  await screen.findByText(business.summary);
  expect(stream).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "确认继续发送" }));
  await screen.findByText("已整理完毕。");
  expect(stream).toHaveBeenCalledOnce();
});

it.each(["policy", "business"])("offers no send override on a %s block, even with PII present", async (reason) => {
  const high = { ...business, risk_level: "high" };
  preview.mockReturnValue({
    ...pii, status: "blocked", snapshot_id: null, scan_proof: null, blocked_reason: "策略禁止发送",
    business_sensitive_result: reason === "business" ? high : clean.business_sensitive_result,
    business_sensitive_findings: reason === "business" ? [{ source: "prompt", result: high }] : [],
  });
  await openChat(pii.original_message);
  send();
  const back = await screen.findByRole("button", { name: "返回修改" });
  expect(screen.queryByRole("button", { name: /发送脱敏内容|确认继续发送/ })).toBeNull();
  fireEvent.click(back);
  expect(stream).not.toHaveBeenCalled();
});

it("keeps an approved workbook unsendable until the selected model accepts its original MIME type", async () => {
  const mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
  const draft = { ...session, provider: "openrouter", model: "first" };
  api.mockResolvedValueOnce({ providers: [{
    provider: "openrouter", display_name: "OpenRouter", models: ["first", "second"], default_model: "first",
  }] }).mockResolvedValueOnce([draft]).mockResolvedValueOnce({ ...draft, messages: [] });
  const input = await openChat(clean.original_message);
  const upload = { id: 2, original_filename: "public.xlsx", content_type: mime, size_bytes: 100 };
  api.mockResolvedValueOnce({ ...upload, status: "processing" })
    .mockResolvedValueOnce({ status: "completed", phase: "completed" })
    .mockResolvedValueOnce({ ...upload, status: "completed", review_result: approved });
  const file = new File(["test"], upload.original_filename, { type: mime });
  fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [file] } });
  await screen.findByText(/当前模型不支持发送此格式的原文件/, {}, { timeout: 5000 });
  expect(screen.queryByText(/可以发送原文件/)).toBeNull();
  const submit = screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement;
  expect(submit.disabled).toBe(true);
  fireEvent.keyDown(input, { key: "Enter" });
  send();
  expect(preview).not.toHaveBeenCalled();
  api.mockResolvedValueOnce({ ...draft, model: "second", attachment_mime_types: [mime] });
  fireEvent.change(screen.getByLabelText("模型"), { target: { value: "second" } });
  await waitFor(() => expect(submit.disabled).toBe(false));
  expect(screen.queryByText(/不支持发送此格式/)).toBeNull();
  api.mockResolvedValueOnce(draft);
  fireEvent.change(screen.getByLabelText("模型"), { target: { value: "first" } });
  await screen.findByText(/当前模型不支持发送此格式/);
  expect(submit.disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "移除附件" }));
  expect(submit.disabled).toBe(false);
});

it("checks the hidden platform default before a demo user creates a first session", async () => {
  auth.role = "admin_demo";
  api.mockResolvedValueOnce({ providers: [
    { provider: "openrouter", display_name: "OpenRouter", models: [], default_model: "", attachment_mime_types_by_model: {} },
    { provider: "openai", display_name: "OpenAI", models: [], default_model: "", attachment_mime_types_by_model: { "": ["application/pdf"] } },
  ] }).mockResolvedValueOnce([]);
  render(<MemoryRouter><ChatPage /></MemoryRouter>);
  await screen.findByText("暂无历史会话");
  uploadFile(approved);
  await screen.findByText(/当前平台不支持发送此格式/);
  const submit = screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement;
  expect(submit.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("模型提供商"), { target: { value: "openai" } });
  await waitFor(() => expect(submit.disabled).toBe(false));
  expect(screen.queryByLabelText("模型")).toBeNull();
  expect(preview).not.toHaveBeenCalled();
});

it("does not release an attachment block when the personal information dialog is dismissed", async () => {
  const input = await openChat(clean.original_message);
  uploadFile(blockedFile, 2, "contacts.png", "image/png");
  const notice = await screen.findByRole("dialog", { name: "文件含有个人身份信息" });
  fireEvent.click(within(notice).getByRole("button", { name: "关闭" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByText(/不支持发送此格式/)).toBeNull();
  expect((screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.keyDown(input, { key: "Enter" });
  expect(preview).not.toHaveBeenCalled();
  expect(stream).not.toHaveBeenCalled();
});

it("opens the file chooser from a PII block and sends only a newly approved replacement", async () => {
  await openChat(clean.original_message);
  uploadFile(blockedFile);
  const notice = await screen.findByRole("dialog", { name: "文件含有个人身份信息" });
  const chooseFile = vi.fn();
  document.querySelector('input[type="file"]')!.addEventListener("click", chooseFile);
  fireEvent.click(within(notice).getByRole("button", { name: "重新上传" }));
  await waitFor(() => expect(chooseFile).toHaveBeenCalledOnce());
  const submit = screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement;
  expect(submit.disabled).toBe(true);
  preview.mockReturnValue({ ...clean, attachment_file_id: 3 });
  uploadFile(approved, 3);
  await waitFor(() => expect(submit.disabled).toBe(false));
  send();
  await screen.findByText("已整理完毕。");
  expect(lastPreviewBody()).toEqual({ session_id: session.id, message: clean.original_message, attachment_file_id: 3 });
  expect(stream).toHaveBeenCalledOnce();
  expect(JSON.parse(String(stream.mock.calls[0][1].body)).attachment_file_id).toBe(3);
});

it("acknowledges an attachment separately, then confirms its matching preview only when the user sends", async () => {
  preview.mockReturnValue({
    ...clean, status: "needs_confirmation", attachment_file_id: 2,
    business_sensitive_findings: [{ source: "attachment", file_id: 2, filename: "contacts.pdf", result: business }],
  });
  await openChat(clean.original_message);
  uploadFile({
    ...business, review_decision: "needs_confirmation", total_chunks: 1, reviewed_chunks: 1, failed_locations: [],
    pii_result: passedPii,
  });
  fireEvent.click(await screen.findByRole("button", { name: "确认附件风险" }));
  expect(preview).not.toHaveBeenCalled();
  expect(stream).not.toHaveBeenCalled();
  send();
  await screen.findByText("已整理完毕。");
  expect(preview).toHaveBeenCalledOnce();
  expect(stream).toHaveBeenCalledOnce();
  expect(JSON.parse(String(stream.mock.calls[0][1].body)).attachment_file_id).toBe(2);
});

it("sends a clean message on Enter, excluding IME composition, repeats and Shift+Enter", async () => {
  const input = await openChat(clean.original_message);
  fireEvent.keyDown(input, { key: "Enter", isComposing: true });
  fireEvent.keyDown(input, { key: "Enter", keyCode: 229 });
  fireEvent.keyDown(input, { key: "Enter", repeat: true });
  fireEvent.keyDown(input, { key: "Enter", shiftKey: true });
  expect(preview).not.toHaveBeenCalled();
  fireEvent.keyDown(input, { key: "Enter" });
  await screen.findByText("已整理完毕。");
  expect(preview).toHaveBeenCalledOnce();
  expect(stream).toHaveBeenCalledOnce();
  expect(input.value).toBe("");
});
