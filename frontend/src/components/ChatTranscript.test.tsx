import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { apiBaseUrl, setStoredToken } from "../api/client";
import type { Message } from "../api/types";
import { ChatTranscript } from "./ChatTranscript";

function message(id: number, role: Message["role"], text: string): Message {
  return {
    id, role, used_content: text, sanitized_content: text, original_content: "原始内容",
    has_sensitive_data: false, sensitive_entities_json: null, created_at: "2026-10-01T09:00:00Z",
  };
}

const history = [message(1, "user", "第一问"), message(2, "assistant", "长回答")];
const pending = { content: "继续提问", attachmentName: "", createdAt: history[0].created_at };

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  setStoredToken(null);
});

const withFiles = {
  ...message(42, "user", "描述这张图"),
  attachments: [
    { file_id: 113, filename: "照片.PNG", sha256: "image" },
    { file_id: 114, filename: "说明.pdf", sha256: "pdf" },
  ],
};

it("loads only the signed-in user's thumbnail, fetches the original on demand and releases both URLs", async () => {
  const create = vi.fn().mockReturnValueOnce("blob:thumb").mockReturnValueOnce("blob:full");
  const revoke = vi.fn();
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL = create;
    static revokeObjectURL = revoke;
  });
  const fetch = vi.fn().mockResolvedValue({
    ok: true, headers: new Headers({ "Content-Type": "image/png" }), blob: async () => new Blob(["png"]),
  });
  vi.stubGlobal("fetch", fetch);
  setStoredToken("test-session");
  const view = render(<ChatTranscript sessionId={12} messages={[withFiles]} pending={null} streamingReply="" loading={false} />);
  const button = await screen.findByRole("button", { name: "放大查看 照片.PNG" });
  expect(within(button).getByRole("img").getAttribute("src")).toBe("blob:thumb");
  expect(screen.getByText("说明.pdf")).toBeTruthy();
  expect(fetch).toHaveBeenCalledTimes(1);
  const path = apiBaseUrl + "/api/sessions/12/messages/42/attachments/113/preview";
  expect(fetch.mock.calls[0][0]).toBe(path);
  expect(fetch.mock.calls[0][1].headers.get("Authorization")).toBe("Bearer test-session");
  expect(fetch.mock.calls[0][1].cache).toBe("no-store");
  fireEvent.click(button);
  const viewer = within(screen.getByRole("dialog", { name: "图片预览 照片.PNG" }));
  expect(fetch.mock.calls[1][0]).toBe(path + "?full=true");
  await waitFor(() => expect(viewer.getByRole("img").getAttribute("src")).toBe("blob:full"));
  fireEvent.click(viewer.getByRole("button", { name: "关闭图片预览" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(revoke.mock.calls).toEqual([["blob:full"]]);
  view.unmount();
  expect(revoke).toHaveBeenCalledWith("blob:thumb");
});

it.each([[404, "application/json"], [200, "image/svg+xml"]] as const)(
  "keeps a filename in place of an unavailable or unsupported image (%i %s)", async (status, mime) => {
    const blob = vi.fn();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      status, ok: status === 200, headers: new Headers({ "Content-Type": mime }), blob,
    }));
    render(<ChatTranscript sessionId={12} messages={[withFiles]} pending={null} streamingReply="" loading={false} />);
    await screen.findByText("图片预览不可用");
    expect(screen.getByText("照片.PNG")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /放大查看/ })).toBeNull();
    expect(blob).not.toHaveBeenCalled();
  },
);

it("defers offscreen images and cancels unfinished loads when leaving a conversation", () => {
  let enterView!: () => void;
  vi.stubGlobal("IntersectionObserver", class {
    constructor(callback: (entries: { isIntersecting: boolean }[]) => void) {
      enterView = () => callback([{ isIntersecting: true }]);
    }
    observe() {}
    disconnect() {}
  });
  const fetch = vi.fn().mockReturnValue(new Promise(() => {}));
  vi.stubGlobal("fetch", fetch);
  const view = render(<ChatTranscript sessionId={12} messages={[withFiles]} pending={null} streamingReply="" loading={false} />);
  expect(fetch).not.toHaveBeenCalled();
  act(() => enterView());
  expect(fetch).toHaveBeenCalledTimes(1);
  const signal = fetch.mock.calls[0][1].signal;
  expect(signal.aborted).toBe(false);
  view.unmount();
  expect(signal.aborted).toBe(true);
});

// jsdom has no layout. Simulate the scrollable pane and the height changes from streaming.
function renderTranscript() {
  let resize!: () => void;
  vi.stubGlobal("ResizeObserver", class {
    constructor(private callback: () => void) {}
    observe(node: Element) {
      if (node.classList.contains("message-pane")) resize = this.callback;
    }
    disconnect() {}
  });
  const view = render(<ChatTranscript sessionId={12} messages={history} pending={null} streamingReply="" loading={false} />);
  const pane = view.container.querySelector<HTMLElement>(".message-pane")!;
  let height = 300;
  let top = 0;
  Object.defineProperties(pane, {
    scrollHeight: { get: () => height },
    clientHeight: { value: 300 },
    scrollTop: { get: () => top, set: value => { top = Math.min(height - 300, value); } },
  });
  Object.defineProperty(screen.getByRole("article", { name: "你" }), "offsetTop", { value: 38 });
  return {
    ...view, pane,
    grow: (next: number, delayedScroll = false) => act(() => {
      height = next;
      if (delayedScroll) fireEvent.scroll(pane);
      resize();
    }),
  };
}

it("shows a jump back to a single question only once the reply overflows", () => {
  const { pane, grow } = renderTranscript();
  grow(300);
  expect(screen.queryByRole("navigation")).toBeNull();
  grow(1200);
  const nav = within(screen.getByRole("navigation", { name: "问题导航" }));
  expect(nav.getAllByRole("button")).toHaveLength(2);
  expect(nav.queryByText("原始内容")).toBeNull();
  expect(pane.scrollTop).toBe(900);
  // The scroll event for the first chunk can arrive after a second chunk has already rendered.
  grow(1400, true);
  expect(pane.scrollTop).toBe(1100);
  fireEvent.click(nav.getByRole("button", { name: /跳转到问题 1，第一问/ }));
  fireEvent.scroll(pane);
  expect(pane.scrollTop).toBeLessThan(38);
  fireEvent.click(nav.getByRole("button", { name: "回到最新消息" }));
  expect(pane.scrollTop).toBe(1100);
});

it("tracks questions through scrolling, streaming, a jump to history and completion", () => {
  const { pane, rerender, grow } = renderTranscript();
  grow(1200);
  rerender(<ChatTranscript sessionId={12} messages={history} pending={pending} streamingReply="开始回复" loading />);
  Object.defineProperty(screen.getAllByRole("article", { name: "你" })[1], "offsetTop", { value: 1220 });
  grow(1800);
  const first = screen.getByRole("button", { name: /跳转到问题 1/ });
  const second = screen.getByRole("button", { name: /跳转到问题 2，继续提问/ });
  expect(second.getAttribute("aria-current")).toBe("location");
  pane.scrollTop = 400;
  fireEvent.scroll(pane);
  expect(first.getAttribute("aria-current")).toBe("location");
  grow(2000);
  expect(pane.scrollTop).toBe(400);
  fireEvent.click(second);
  fireEvent.scroll(pane);
  expect(pane.scrollTop).toBeGreaterThan(1100);
  expect(pane.scrollTop).toBeLessThan(1220);
  fireEvent.click(first);
  fireEvent.scroll(pane);
  const reading = pane.scrollTop;
  grow(2500);
  const completed = [...history, message(3, "user", pending.content), message(4, "assistant", "完整回复")];
  rerender(<ChatTranscript sessionId={12} messages={completed} pending={null} streamingReply="" loading={false} />);
  expect(pane.scrollTop).toBe(reading);
  expect(first.getAttribute("aria-current")).toBe("location");
  rerender(<ChatTranscript sessionId={12} messages={completed} pending={{ ...pending, content: "第三问" }} streamingReply="" loading />);
  expect(pane.scrollTop).toBe(2200);
});
