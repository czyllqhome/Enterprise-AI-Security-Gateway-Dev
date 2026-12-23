import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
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
  const view = render(<ChatTranscript messages={history} pending={null} streamingReply="" loading={false} />);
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
  rerender(<ChatTranscript messages={history} pending={pending} streamingReply="开始回复" loading />);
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
  rerender(<ChatTranscript messages={completed} pending={null} streamingReply="" loading={false} />);
  expect(pane.scrollTop).toBe(reading);
  expect(first.getAttribute("aria-current")).toBe("location");
  rerender(<ChatTranscript messages={completed} pending={{ ...pending, content: "第三问" }} streamingReply="" loading />);
  expect(pane.scrollTop).toBe(2200);
});
