import { ArrowDown } from "lucide-react";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import type { Message } from "../api/types";
import { messageText } from "../utils/format";
import { uploadingType } from "./AttachmentCompatibility";
import { GatewayMark } from "./Brand";
import { ChatMessage } from "./ChatMessage";

export type PendingUserMessage = {
  content: string;
  attachmentName: string;
  image?: Blob;
  createdAt: string;
};

type TranscriptProps = {
  sessionId: number;
  messages?: Message[];
  pending: PendingUserMessage | null;
  streamingReply: string;
  loading: boolean;
};

function questionTop(pane: HTMLElement, target: HTMLElement) {
  return Math.max(0, Math.min(target.offsetTop - 18, pane.scrollHeight - pane.clientHeight));
}

export function ChatTranscript({ sessionId, messages, pending, streamingReply, loading }: TranscriptProps) {
  const paneRef = useRef<HTMLDivElement>(null);
  const conversationRef = useRef<HTMLDivElement>(null);
  const stopsRef = useRef<HTMLDivElement>(null);
  // Keep a clicked question in place during reflow. Manual scrolling releases the target.
  const scrollTarget = useRef<number | "bottom" | null>("bottom");
  const [overflow, setOverflow] = useState(false);
  const [atBottom, setAtBottom] = useState(true);
  const [active, setActive] = useState(0);
  const sending = !!pending;

  const history = useMemo(() => messages?.map(item => (
    <ChatMessage key={item.id} role={item.role} text={messageText(item)} date={item.created_at}
      files={item.attachments?.map(file => ({
        filename: file.filename,
        image: item.role === "user" && uploadingType(file.filename)?.startsWith("image/")
          ? `/api/sessions/${sessionId}/messages/${item.id}/attachments/${file.file_id}/preview` : undefined,
      }))} sensitive={item.has_sensitive_data} />
  )), [messages, sessionId]);
  const questions = useMemo(() => {
    const texts = messages?.filter(item => item.role === "user").map(messageText) ?? [];
    if (pending) texts.push(pending.content);
    return texts.map(text => text.trim().replace(/\s+/g, " ").slice(0, 80) || "附件提问");
  }, [messages, pending]);

  // A new send resumes following. Reading an earlier question pauses it, even across stream completion.
  useLayoutEffect(() => {
    if (sending) scrollTarget.current = "bottom";
  }, [sending]);

  useLayoutEffect(() => {
    const pane = paneRef.current!;
    const conversation = conversationRef.current!;
    const anchors = conversation.querySelectorAll<HTMLElement>(".message.user");
    let lastTop = pane.scrollTop;
    function updatePosition() {
      if (!pane.clientHeight) return;
      lastTop = pane.scrollTop;
      const distance = pane.scrollHeight - pane.clientHeight - pane.scrollTop;
      const bottom = distance <= 4;
      setAtBottom(bottom);
      setOverflow(pane.scrollHeight > pane.clientHeight + 1);
      const target = scrollTarget.current;
      if (typeof target === "number" && anchors[target]
          && Math.abs(pane.scrollTop - questionTop(pane, anchors[target])) < 2) {
        setActive(target);
        return;
      }
      scrollTarget.current = bottom ? "bottom" : null;
      let index = anchors.length - 1;
      if (!bottom) {
        while (index > 0 && anchors[index].offsetTop > pane.scrollTop + 40) index--;
      }
      setActive(index);
    }
    function onScroll() {
      // A previous auto-scroll event may arrive after the next chunk increased scrollHeight.
      if (pane.scrollTop !== lastTop) updatePosition();
    }
    function onResize() {
      const target = scrollTarget.current;
      if (target === "bottom") pane.scrollTop = pane.scrollHeight;
      else if (target !== null && anchors[target]) pane.scrollTop = questionTop(pane, anchors[target]);
      updatePosition();
    }
    onResize();
    pane.addEventListener("scroll", onScroll);
    const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(onResize) : null;
    observer?.observe(pane);
    observer?.observe(conversation);
    return () => {
      observer?.disconnect();
      pane.removeEventListener("scroll", onScroll);
    };
  }, [questions]);

  useLayoutEffect(() => {
    const stops = stopsRef.current;
    const button = stops?.querySelector<HTMLElement>('[aria-current="location"]');
    if (!stops || !button) return;
    const reveal = () => {
      const top = button.getBoundingClientRect().top - stops.getBoundingClientRect().top;
      if (top < 0) stops.scrollTop += top;
      else if (top + button.offsetHeight > stops.clientHeight) stops.scrollTop += top + button.offsetHeight - stops.clientHeight;
    };
    reveal();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(reveal);
    observer.observe(stops);
    return () => observer.disconnect();
  }, [active, overflow]);

  function jump(index?: number) {
    const pane = paneRef.current!;
    const target = index === undefined ? null : pane.querySelectorAll<HTMLElement>(".message.user")[index];
    scrollTarget.current = index ?? "bottom";
    setActive(index ?? questions.length - 1);
    pane.scrollTop = target ? questionTop(pane, target) : pane.scrollHeight;
    if (target && !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      target.querySelector("p")?.animate?.([{ backgroundColor: "#ffdfaa" }, { backgroundColor: "var(--accent-soft)" }], 850);
    }
  }

  return (
    <div className="chat-transcript">
      <div className="message-pane" ref={paneRef}>
        <div className="conversation" ref={conversationRef}>
          {history}
          {pending && <ChatMessage pending role="user" text={pending.content}
            date={pending.createdAt} files={pending.attachmentName
              ? [{ filename: pending.attachmentName, image: pending.image }] : []} />}
          {streamingReply && <ChatMessage pending role="assistant" text={streamingReply} />}
          {!messages?.length && !pending && <div className="chat-intro">
            <GatewayMark size={40} />
            <h2>{loading ? "正在准备会话…" : "开始安全对话"}</h2>
            <p>输入问题、粘贴图片或拖入文件，发送前会先进行安全检查。</p>
          </div>}
        </div>
      </div>
      {overflow && questions.length > 0 && <nav className="question-nav" aria-label="问题导航">
        <div className="question-stops" ref={stopsRef}>
          {questions.map((text, index) => (
            <button key={index} type="button" aria-label={`跳转到问题 ${index + 1}，${text}`}
              aria-current={index === active ? "location" : undefined} onClick={() => jump(index)}>
              <span className="question-number">{index + 1}</span>
              <span className="question-preview" aria-hidden="true">{text}</span>
            </button>
          ))}
        </div>
        <button type="button" className="question-latest" disabled={atBottom} onClick={() => jump()}
          title="回到最新消息" aria-label="回到最新消息"><ArrowDown size={16} /></button>
      </nav>}
    </div>
  );
}
