import { Check, Copy, FileSpreadsheet, FileText, LoaderCircle, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { formatDateTime } from "../utils/format";
import { GatewayMark } from "./Brand";
import { ChatImage } from "./ChatImage";

type ChatMessageProps = {
  role: "assistant" | "user";
  text: string;
  date?: string;
  files?: { filename: string; image?: string | Blob }[];
  sensitive?: boolean;
  pending?: boolean;
};

export function ChatMessage({ role, text, date, files, sensitive, pending }: ChatMessageProps) {
  const [copyState, setCopyState] = useState("");
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopyState("已复制");
    } catch {
      setCopyState("无法访问剪贴板，请手动复制");
    }
    window.setTimeout(() => setCopyState(""), 2400);
  }

  const user = role === "user";
  return (
    <article className={`message ${role}`} aria-label={user ? "你" : "助手"} aria-live={pending ? "polite" : undefined}>
      {!user && <div className="message-logo"><GatewayMark /></div>}
      <div className="message-content">
        <div className="message-meta">
          {!user && <strong>Gateway 助手</strong>}
          {date && <time dateTime={date}>{formatDateTime(date)}</time>}
          {sensitive && user && <span><ShieldCheck size={13} />已脱敏</span>}
          {pending && <span><LoaderCircle className="spin" size={13} />{user ? "正在发送…" : "正在生成…"}</span>}
        </div>
        {files?.map(({ filename, image }, index) => image ? (
          <ChatImage key={typeof image === "string" ? image : index} filename={filename} source={image} />
        ) : (
          <div key={index} className="message-file">
            {/\.xlsx$/i.test(filename) ? <FileSpreadsheet size={24} /> : <FileText size={24} />}
            <div><strong>{filename}</strong><small>原文件附件</small></div>
          </div>
        ))}
        <p>{text}</p>
        {!user && !pending && text && <div className="message-actions">
          <button className="icon-btn" title="复制回答" aria-label="复制回答" onClick={copy}>
            {copyState === "已复制" ? <Check size={15} /> : <Copy size={15} />}
          </button>
          <span role="status">{copyState}</span>
        </div>}
      </div>
    </article>
  );
}
