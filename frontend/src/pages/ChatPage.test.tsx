import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { apiFetch, apiStream, fetchChatImage } from "../api/client";
import type { ChatPreview, UploadedFile } from "../api/types";
import { ChatPage } from "./ChatPage";

vi.mock("../api/client", () => ({ apiFetch: vi.fn(), apiStream: vi.fn(), fetchChatImage: vi.fn() }));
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
  mockStream();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function mockStream(title = session.title, titlePending = false) {
  stream.mockReset().mockImplementation(async (_, options, emit) => {
    const body = JSON.parse(String(options.body));
    await emit({ event: "accepted", scan_event_id: body.scan_event_id });
    await emit({ event: "delta", text: "已整理" });
    await emit({ event: "completed", response: {
      session_id: session.id, session_title: title, session_title_pending: titlePending,
      user_message: { id: 1, role: "user", used_content: body.sanitized_message, created_at: session.updated_at },
      assistant_message: { id: 2, role: "assistant", used_content: "已整理完毕。", created_at: session.updated_at },
    } });
  });
}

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
  expect(api).toHaveBeenCalledWith("/api/file-review/files/upload?compact=true", { method: "POST", body: expect.any(FormData) });
}

const otherSession = { ...session, id: 13, title: "新项目讨论" };

it("previews a local image while sending and switches to the saved message when the stream completes", async () => {
  const original = api.getMockImplementation()!;
  api.mockImplementation(async (path, options) => path === "/api/sessions/12"
    ? { ...session, messages: [], attachment_mime_types: ["image/png"] }
    : original(path, options));
  const saved = new Blob(["saved"]);
  vi.mocked(fetchChatImage).mockResolvedValueOnce(saved);
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL = (blob: Blob | MediaSource) => blob === saved ? "blob:saved" : "blob:local";
    static revokeObjectURL = vi.fn();
  });
  let finish!: () => void;
  const gate = new Promise<void>(resolve => { finish = resolve; });
  const normalStream = stream.getMockImplementation()!;
  stream.mockImplementation(async (path, options, emit) => normalStream(path, options, async event => {
    const item = event as { event: string; response: { user_message: object } };
    if (item.event === "completed") {
      await gate;
      item.response.user_message = {
        ...item.response.user_message, attachments: [{ file_id: 113, filename: "image.png", sha256: "hash" }],
      };
    }
    await emit(event);
  }));
  await openChat(clean.original_message);
  uploadFile(approved, 113, "image.png", "image/png");
  const draft = within(await screen.findByRole("region", { name: "附件" }));
  expect((await draft.findByAltText("image.png")).getAttribute("src")).toBe("blob:local");
  preview.mockReturnValueOnce({ ...clean, attachment_file_id: 113 });
  send();
  await screen.findByText("已整理");
  const pending = within(screen.getByRole("article", { name: "你" }));
  expect(pending.getByAltText("image.png").getAttribute("src")).toBe("blob:local");
  expect(fetchChatImage).not.toHaveBeenCalled();
  finish();
  await screen.findByText("已整理完毕。");
  expect((await screen.findByAltText("image.png")).getAttribute("src")).toBe("blob:saved");
  expect(fetchChatImage).toHaveBeenCalledWith("/api/sessions/12/messages/1/attachments/113/preview", expect.any(AbortSignal));
});

it("shows each review phase and polls compact results only after completion", async () => {
  await openChat("检查附件");
  const file = new File(["test"], "report.pdf", { type: "application/pdf" });
  const upload = { id: 7, original_filename: file.name, content_type: file.type, size_bytes: file.size };
  vi.useFakeTimers();
  try {
    api.mockResolvedValueOnce({ ...upload, status: "queued" })
      .mockResolvedValueOnce({ status: "processing", phase: "extracting" })
      .mockResolvedValueOnce({ status: "processing", phase: "scanning", completed_local_segments: 3 })
      .mockResolvedValueOnce({ status: "processing", phase: "business" })
      .mockResolvedValueOnce({ status: "completed", phase: "completed" })
      .mockResolvedValueOnce({ ...upload, status: "completed", review_result: approved });
    await act(async () => {
      fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [file] } });
    });
    const card = within(screen.getByRole("region", { name: "附件" }));
    expect(card.getByText(/等待后台审核/)).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(350); });
    expect(card.getByText(/正在提取附件内容/)).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(650); });
    expect(card.getByText(/已完成 3 个本地检测片段/)).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(950); });
    expect(card.getByText(/正在审核商务敏感内容/)).toBeTruthy();
    expect(api).not.toHaveBeenCalledWith("/api/file-review/files/7?compact=true");
    await act(async () => { await vi.advanceTimersByTimeAsync(1250); });
    expect(card.getByText(/审核通过/)).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(api.mock.calls.filter(([path]) => path.endsWith("/progress"))).toHaveLength(4);
  } finally {
    vi.useRealTimers();
  }
});

it("pastes an unnamed screenshot as one reviewed image and preserves the draft", async () => {
  const input = await openChat("帮我解释这张截图");
  const image = new File(["screenshot"], "", { type: "image/png" });
  api.mockResolvedValueOnce({
    id: 7, original_filename: "image.png", content_type: image.type, size_bytes: image.size,
    status: "completed", review_result: blockedFile,
  });
  const pasted = fireEvent.paste(input, { clipboardData: {
    items: [{ kind: "string", type: "text/plain" }, { kind: "file", type: image.type, getAsFile: () => image }],
  } });
  expect(pasted).toBe(false);
  const uploads = api.mock.calls.filter(([path]) => path === "/api/file-review/files/upload?compact=true");
  expect(uploads).toHaveLength(1);
  expect((uploads[0][1]?.body as FormData).get("file")).toMatchObject({
    name: "image.png", size: image.size, type: "image/png",
  });
  await screen.findByRole("dialog", { name: "文件含有个人身份信息" });
  expect(input.value).toBe("帮我解释这张截图");
  expect((screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement).disabled).toBe(true);
  expect(preview).not.toHaveBeenCalled();
});

it("pastes a named image once when clipboard files and items both contain it", async () => {
  const input = await openChat("");
  const image = new File(["photo"], "photo.jpg", { type: "image/jpeg" });
  api.mockResolvedValueOnce({
    id: 8, original_filename: image.name, content_type: image.type, size_bytes: image.size,
    status: "completed", review_result: approved,
  });
  fireEvent.paste(input, { clipboardData: {
    files: [image], items: [{ kind: "file", type: image.type, getAsFile: () => image }],
  } });
  await screen.findByText(/不支持发送此格式的原文件/);
  expect(screen.getByText("photo.jpg")).toBeTruthy();
  expect(api.mock.calls.filter(([path]) => path.includes("/upload"))).toHaveLength(1);
  expect(preview).not.toHaveBeenCalled();
});

it("keeps native text paste and rejects multiple pasted images", async () => {
  const input = await openChat("草稿");
  expect(fireEvent.paste(input, { clipboardData: { items: [{ kind: "string", type: "text/plain" }] } })).toBe(true);
  const image = new File(["image"], "image.png", { type: "image/png" });
  fireEvent.paste(input, { clipboardData: { files: [image, image] } });
  expect(screen.getByRole("status").textContent).toContain("一次粘贴一张图片");
  expect(input.value).toBe("草稿");
  expect(api.mock.calls.some(([path]) => path.includes("/upload"))).toBe(false);
});

it("keeps old conversations readable and asks for a replacement when a custom platform is removed", async () => {
  const original = api.getMockImplementation()!;
  api.mockImplementation(async (path, options) => {
    if (path === "/api/sessions/12") return { ...session, provider: "retired", model: "old", messages: [] };
    if (path === "/api/sessions/12/settings") return session;
    return original(path, options);
  });
  await openChat("待发送");
  expect(screen.getByText(/平台已移除，请重新选择/)).toBeTruthy();
  const sendButton = screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement;
  expect(sendButton.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("模型提供商"), { target: { value: "ollama" } });
  await waitFor(() => expect(sendButton.disabled).toBe(false));
  expect(screen.queryByText(/平台已移除，请重新选择/)).toBeNull();
});

it("switches a conversation to a custom provider and uses its configured default model", async () => {
  const original = api.getMockImplementation()!;
  const custom = {
    provider: "team-ai", display_name: "团队模型", configured: true, requires_api_key: true, is_custom: true,
    default_model: "team/fast", models: ["team/long", "team/fast"],
  };
  api.mockImplementation(async (path, options) => {
    if (path === "/api/providers") return { providers: [
      { provider: "ollama", display_name: "Ollama", models: [session.model], default_model: session.model },
      custom,
    ] };
    if (path === "/api/sessions/12/settings") return { ...session, provider: custom.provider, model: custom.default_model };
    return original(path, options);
  });
  await openChat("");
  fireEvent.change(screen.getByLabelText("模型提供商"), { target: { value: custom.provider } });
  await screen.findByDisplayValue(custom.default_model);
  expect(api).toHaveBeenCalledWith("/api/sessions/12/settings", {
    method: "PATCH", body: JSON.stringify({ provider: custom.provider, model: custom.default_model }),
  });
});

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

function mockTitleGeneration() {
  mockStream("整理会议纪要", true);
  const request = api.getMockImplementation()!;
  let finish!: (value: { title: string }) => void;
  const summary = new Promise(resolve => { finish = resolve; });
  api.mockImplementation((path, options) => path === "/api/sessions/12/title" ? summary : request(path, options));
  return finish;
}

it("updates both the active heading and card from the first question without delaying chat", async () => {
  const input = await openChat(clean.original_message);
  const finish = mockTitleGeneration();
  send();
  await screen.findByRole("heading", { name: "整理会议纪要" });
  expect(input.readOnly).toBe(false);
  expect(api).toHaveBeenCalledWith("/api/sessions/12/title", { method: "POST" });
  await act(async () => finish({ title: "会议纪要整理" }));
  expect(screen.getByRole("heading", { name: "会议纪要整理" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "会议纪要整理" }).getAttribute("aria-current")).toBe("page");
});

it("applies a late title only to its own session after navigating away", async () => {
  await openTwoSessions();
  const finish = mockTitleGeneration();
  send();
  await screen.findByRole("heading", { name: "整理会议纪要" });
  await switchTo(otherSession);
  await act(async () => finish({ title: "会议纪要整理" }));
  expect(screen.getByRole("heading", { name: otherSession.title })).toBeTruthy();
  expect(screen.getByRole("button", { name: "会议纪要整理" }).hasAttribute("aria-current")).toBe(false);
});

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
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/file-review/files/8?compact=true"), { timeout: 4000 });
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

it("shows current format and request size limits before upload and preserves review-only uploads", async () => {
  const original = api.getMockImplementation()!;
  api.mockImplementation(async (path, options) => path === "/api/sessions/12"
    ? { ...session, messages: [], attachment_max_bytes: 1024 * 1024, attachment_mime_types: ["application/pdf", "image/jpeg"] }
    : original(path, options));
  await openChat(clean.original_message);
  const upload = screen.getByRole("button", { name: "上传附件" }) as HTMLButtonElement;
  expect(upload.title).toMatch(/PDF、JPG\/JPEG.*1.* MB/);
  expect(screen.getByText(/当前模型支持发送 PDF、JPG\/JPEG/)).toBeTruthy();
  expect(upload.disabled).toBe(false);
  let finish!: (value: unknown) => void;
  api.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  const file = new File(["scan"], "TEST.DOCX", { type: "" });
  fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [file] } });
  expect(screen.getByText(/仍将进行安全审核/)).toBeTruthy();
  await act(async () => finish({
    id: 10, original_filename: file.name, size_bytes: 4, content_type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    status: "completed", review_result: approved,
  }));
  expect(screen.getByText(/不支持发送此格式的原文件（DOCX）/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "审核详情" }));
  expect(within(screen.getByRole("dialog", { name: "附件审核通过" })).getByText(/不支持发送此格式/)).toBeTruthy();
  expect(preview).not.toHaveBeenCalled();
});

it("offers compatible configured destinations only and waits for review after a deliberate switch", async () => {
  const draft = { ...session, attachment_mime_types: [] };
  const target = {
    provider: "other", display_name: "项目平台", models: ["text", "files"], default_model: "text",
    attachment_mime_types_by_model: { files: ["application/pdf"] }, configured: true, requires_api_key: true,
  };
  api.mockResolvedValueOnce({ providers: [
    { provider: draft.provider, display_name: "本地", models: [draft.model], default_model: draft.model },
    target,
    { ...target, provider: "not-ready", display_name: "缺少密钥", configured: false },
    { ...target, provider: "too-small", display_name: "超出限制", attachment_max_bytes: 99 },
  ] }).mockResolvedValueOnce([draft]).mockResolvedValueOnce({ ...draft, messages: [] });
  const input = await openChat(clean.original_message);
  expect(screen.queryByText(/未开启原件发送/)).toBeNull();
  const upload = screen.getByRole("button", { name: "上传附件" });
  expect(upload.title).not.toContain("未开启原件发送");
  expect(upload.hasAttribute("aria-describedby")).toBe(false);
  uploadFile({ ...approved, ...business, review_decision: "needs_confirmation" });
  const report = within(await screen.findByRole("dialog", { name: "请确认附件风险" }));
  expect(report.queryByRole("button", { name: "确认附件风险" })).toBeNull();
  fireEvent.click(report.getByRole("button", { name: "返回对话" }));
  const select = screen.getByRole("combobox", { name: "切换到兼容模型" }) as HTMLSelectElement;
  expect([...select.options].map(option => option.textContent)).toEqual(["切换到兼容模型", "项目平台 · files"]);
  expect(api.mock.calls.some(([path]) => path.endsWith("/settings"))).toBe(false);
  api.mockResolvedValueOnce({ ...session, provider: "other", model: "files" });
  fireEvent.change(select, { target: { value: select.options[1].value } });
  fireEvent.click(await screen.findByRole("button", { name: "确认附件风险" }));
  expect(api).toHaveBeenCalledWith("/api/sessions/12/settings", {
    method: "PATCH", body: JSON.stringify({ provider: "other", model: "files" }),
  });
  expect(input.value).toBe(clean.original_message);
  expect(screen.getByText("contacts.pdf")).toBeTruthy();
  expect((screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement).disabled).toBe(false);
  expect(preview).not.toHaveBeenCalled();
  expect(stream).not.toHaveBeenCalled();
});

it("allows a file exactly at the limit, blocks one extra byte and leaves the original draft editable", async () => {
  const original = api.getMockImplementation()!;
  api.mockImplementation(async (path, options) => path === "/api/sessions/12"
    ? { ...session, messages: [], attachment_max_bytes: 100 }
    : original(path, options));
  const input = await openChat(clean.original_message);
  uploadFile(approved);
  await screen.findByText("发送时将包含原文件。");
  const submit = screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement;
  expect(submit.disabled).toBe(false);
  api.mockResolvedValueOnce({
    id: 18, original_filename: "long.pdf", content_type: "application/pdf", size_bytes: 101,
    status: "completed", review_result: approved,
  });
  const file = new File(["document"], "long.pdf", { type: "application/pdf" });
  fireEvent.change(document.querySelector('input[type="file"]')!, { target: { files: [file] } });
  await screen.findByText(/本次附件大小 101 B.*100 B/);
  expect(submit.disabled).toBe(true);
  fireEvent.keyDown(input, { key: "Enter" });
  expect(preview).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "在新会话继续" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "移除附件" }));
  expect(input.value).toBe(clean.original_message);
  expect(submit.disabled).toBe(false);
});

it("moves an unsent draft to a new session when active history exceeds the combined request limit", async () => {
  const original = api.getMockImplementation()!;
  api.mockImplementation(async (path, options) => path === "/api/sessions/12"
    ? { ...session, messages: [], attachment_max_bytes: 150, attachment_context: { size_bytes: 60, mime_types: ["application/pdf"] } }
    : original(path, options));
  const input = await openChat(clean.original_message);
  uploadFile(approved);
  await screen.findByText(/本次附件与历史附件合计 160 B.*150 B/);
  const submit = screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement;
  expect(submit.disabled).toBe(true);
  api.mockResolvedValueOnce(otherSession).mockResolvedValueOnce([otherSession, session])
    .mockResolvedValueOnce({ ...otherSession, messages: [], attachment_max_bytes: 150 });
  fireEvent.click(screen.getByRole("button", { name: "在新会话继续" }));
  await screen.findByRole("heading", { name: otherSession.title });
  expect(screen.getByText("contacts.pdf")).toBeTruthy();
  expect(input.value).toBe(clean.original_message);
  expect(submit.disabled).toBe(false);
  expect(preview).not.toHaveBeenCalled();
  await switchTo(session);
  expect(input.value).toBe("");
  expect(screen.queryByText("contacts.pdf")).toBeNull();
});

it("keeps the completed history context across model switches and blocks incompatible text follow-ups", async () => {
  const original = api.getMockImplementation()!;
  api.mockImplementation(async (path, options) => path === "/api/providers"
    ? { providers: [{ provider: session.provider, models: ["local", "text"], default_model: "local", display_name: "本地" }] }
    : original(path, options));
  const normalStream = stream.getMockImplementation()!;
  stream.mockImplementation(async (path, options, emit) => normalStream(path, options, async event => {
    const item = event as { event: string; response?: object };
    if (item.event === "completed") {
      item.response = { ...item.response, attachment_context: { size_bytes: 100, mime_types: ["application/pdf"] } };
    }
    await emit(event);
  }));
  const input = await openChat(clean.original_message);
  uploadFile(approved);
  await screen.findByText("发送时将包含原文件。");
  preview.mockReturnValueOnce({ ...clean, attachment_file_id: 2 });
  send();
  await screen.findByText("已整理完毕。");
  api.mockResolvedValueOnce({ ...session, model: "text", attachment_mime_types: [] });
  fireEvent.change(screen.getByLabelText("模型"), { target: { value: "text" } });
  await screen.findByText(/不支持对话历史中的 PDF 原件/);
  fireEvent.change(input, { target: { value: "下一步" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(preview).toHaveBeenCalledOnce();
  expect(screen.getByText("已整理完毕。")).toBeTruthy();
  expect(screen.getByRole("button", { name: "在新会话继续" })).toBeTruthy();
  api.mockResolvedValueOnce(session);
  fireEvent.change(screen.getByLabelText("模型"), { target: { value: "local" } });
  await waitFor(() => expect(screen.queryByText(/不支持对话历史中的 PDF 原件/)).toBeNull());
  expect((screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement).disabled).toBe(false);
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
  const options = screen.getByRole("combobox", { name: "切换到兼容平台" }) as HTMLSelectElement;
  expect([...options.options].map(option => option.textContent)).toEqual(["切换到兼容平台", "OpenAI"]);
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

it("reopens protected evidence for a custom business block and removes only the file", async () => {
  const input = await openChat(clean.original_message);
  uploadFile({
    ...approved, review_decision: "block", contains_business_sensitive: true, risk_level: "high",
    hits: [{ category: "custom:保密项目", risk_level: "high", location: "Page 2", reason: "RAW_DETAIL",
      matched_text: "RAW_MATCH", masked_text: "春***9" }],
  });
  const notice = within(await screen.findByRole("dialog", { name: "附件已拦截" }));
  expect(notice.getByText("保密项目")).toBeTruthy();
  expect(notice.getByText("春***9")).toBeTruthy();
  expect(notice.getByText("第 2 页")).toBeTruthy();
  expect(notice.queryByRole("button", { name: /确认|发送/ })).toBeNull();
  expect(screen.queryByText(/RAW_/)).toBeNull();
  fireEvent.click(notice.getByRole("button", { name: "关闭" }));
  const sendButton = screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement;
  expect(sendButton.disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "审核详情" }));
  const reopened = within(screen.getByRole("dialog"));
  fireEvent.click(reopened.getByRole("button", { name: "移除附件" }));
  expect(screen.queryByText("contacts.pdf")).toBeNull();
  expect(input.value).toBe(clean.original_message);
  expect(sendButton.disabled).toBe(false);
  expect(preview).not.toHaveBeenCalled();
});

it("opens a blocked image result even when there is no business or personal information", async () => {
  await openChat("请总结图片");
  uploadFile({
    ...approved, review_decision: "block",
    image_recognition: { mode: "both", provider: "ollama", model: "local", findings: [
      { type: "HATE", blocked: true, confidence: "HIGH" },
    ] },
  }, 4, "sample.png", "image/png");
  const dialog = await screen.findByRole("dialog", { name: "附件已拦截" });
  expect(within(dialog).getByText(/仇恨.*已阻断/)).toBeTruthy();
  fireEvent(dialog, new Event("cancel", { cancelable: true }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect((screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement).disabled).toBe(true);
});

it("allows a retry for an incomplete attachment and makes approved details available on demand", async () => {
  await openChat(clean.original_message);
  uploadFile({ ...approved, review_decision: "unknown", failed_locations: ["private server error"] });
  const dialog = within(await screen.findByRole("dialog", { name: "附件审核未完成" }));
  expect(dialog.queryByText("private server error")).toBeNull();
  expect(dialog.queryByRole("button", { name: /确认|发送/ })).toBeNull();
  api.mockResolvedValueOnce({
    id: 2, original_filename: "contacts.pdf", status: "processing", content_type: "application/pdf", size_bytes: 100,
  }).mockResolvedValueOnce({ status: "completed", phase: "completed" }).mockResolvedValueOnce({
    id: 2, original_filename: "contacts.pdf", status: "completed", content_type: "application/pdf",
    review_result: approved, review_fingerprint: "new", size_bytes: 100,
  });
  fireEvent.click(dialog.getByRole("button", { name: "重新审核" }));
  expect(api).toHaveBeenCalledWith("/api/file-review/files/2/retry?compact=true", { method: "POST" });
  await screen.findByText("发送时将包含原文件。", {}, { timeout: 3000 });
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "审核详情" }));
  const report = within(screen.getByRole("dialog", { name: "附件审核通过" }));
  fireEvent.click(report.getByRole("button", { name: "返回对话" }));
  expect((screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement).disabled).toBe(false);
  expect(preview).not.toHaveBeenCalled();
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

async function changePersonalRule() {
  api.mockResolvedValueOnce({ rules: [{ name: "代号", keywords: ["TEST-DELTA"], enabled: false }] })
    .mockResolvedValueOnce({ rules: [] });
  fireEvent.click(screen.getByRole("button", { name: "个人规则" }));
  fireEvent.click(await screen.findByRole("checkbox", { name: "启用规则 代号" }));
  fireEvent.click(screen.getByRole("button", { name: "保存个人规则" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "个人规则" })).toBeNull());
}

it("invalidates every draft attachment after a personal rule change and keeps the draft text", async () => {
  const input = await openTwoSessions();
  expect(api.mock.calls.some(([path]) => path === "/api/chat/business-rules")).toBe(false);
  const text = input.value;
  uploadFile(approved);
  await screen.findByText("发送时将包含原文件。");
  await switchTo(otherSession);
  uploadFile({ ...approved, ...business, review_decision: "needs_confirmation" }, 3, "project.pdf");
  fireEvent.click(await screen.findByRole("button", { name: "确认附件风险" }));
  await screen.findByText("发送时将包含原文件。");
  await changePersonalRule();
  const stale = "个人规则已更新，请重新审核或重新上传附件。";
  expect(screen.getByText(stale)).toBeTruthy();
  expect(screen.getByRole("button", { name: "重新审核" })).toBeTruthy();
  expect((screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement).disabled).toBe(true);
  await switchTo(session);
  expect(input.value).toBe(text);
  expect(screen.getByText(stale)).toBeTruthy();
  expect((screen.getByRole("button", { name: "发送消息" }) as HTMLButtonElement).disabled).toBe(true);
  uploadFile(approved, 4, "replacement.pdf");
  await screen.findByText("发送时将包含原文件。");
  expect(screen.queryByText(stale)).toBeNull();
  expect(preview).not.toHaveBeenCalled();
});

it("clears the old preview after saving personal rules and requires a new scan", async () => {
  preview.mockReturnValue(pii);
  const input = await openChat(pii.original_message);
  send();
  await screen.findByRole("button", { name: "发送脱敏内容" });
  await changePersonalRule();
  expect(screen.queryByRole("button", { name: "发送脱敏内容" })).toBeNull();
  expect(screen.getByText("个人规则已保存。")).toBeTruthy();
  expect(input.value).toBe(pii.original_message);
  send();
  await screen.findByRole("button", { name: "发送脱敏内容" });
  expect(preview).toHaveBeenCalledTimes(2);
  expect(stream).not.toHaveBeenCalled();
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
