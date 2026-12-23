import { useEffect, useId, useRef, useState } from "react";
import {
  ChevronDown, Clock3, FileText, LocateFixed, LockKeyhole, RefreshCw, ShieldAlert, ShieldCheck, Trash2, Upload, X,
} from "lucide-react";
import type { UploadedFile } from "../api/types";
import { categoryLabel, entityLabels, riskLabel } from "./SendReview";
import { ImageReviewDetails } from "./ImageReviewDetails";

// Both the composer and the dialog must agree on whether the original can be sent.
export function attachmentState(file: UploadedFile) {
  if (["queued", "processing"].includes(file.status)) return "pending";
  const result = file.review_result;
  if (result?.review_decision === "block" || result?.pii_result?.status === "blocked"
    || result?.image_recognition?.findings.some(finding => finding.blocked)
    || (result?.contains_business_sensitive && result.risk_level === "high")) return "blocked";
  if (file.status !== "completed" || result?.pii_result?.status !== "passed") return "incomplete";
  if (result.review_decision === "allow") return "passed";
  if (result.review_decision === "needs_confirmation" && file.review_fingerprint) return "review";
  return "incomplete";
}

export function formatBytes(bytes: number) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** index).toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}

function scanDuration(file: UploadedFile) {
  const ms = file.review_result?.duration_ms ?? (Date.parse(file.completed_at || "") - Date.parse(file.processing_started_at || ""));
  if (!Number.isFinite(ms) || ms < 0) return null;
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(2)} 秒`;
}

function locationLabel(location: string) {
  return location.replace(/\bOriginal filename\b/g, "文件名").replace(/\bImage metadata\b/g, "图片元数据")
    .replace(/\bImage transcription\b/g, "图中文字").replace(/\bImage description\b/g, "图片描述")
    .replace(/\bImage OCR\b/g, "图片文字识别（OCR）").replace(/^Image$/, "图片").replace(/\bPDF metadata\b/g, "PDF 元数据")
    .replace(/^Document$/, "文档").replace(/\(chars (\d+)-(\d+)\)/g, "（第 $1–$2 个字符）")
    .replace(/\bSection (\d+) Header\b/g, "第 $1 节页眉").replace(/\bSection (\d+) Footer\b/g, "第 $1 节页脚")
    .replace(/\bHeader (\d+)\b/g, "页眉 $1").replace(/\bFooter (\d+)\b/g, "页脚 $1")
    .replace(/word\/header(\d+)\.xml/g, "页眉 $1").replace(/word\/footer(\d+)\.xml/g, "页脚 $1")
    .replace(/word\/document\.xml/g, "文档正文").replace(/word\/comments\.xml/g, "文档批注")
    .replace(/ppt\/notesSlides\/notesSlide(\d+)\.xml/g, "幻灯片备注 $1").replace(/ppt\/slides\/slide(\d+)\.xml/g, "第 $1 张幻灯片")
    .replace(/xl\/worksheets\/sheet(\d+)\.xml/g, "工作表 $1").replace(/xl\/sharedStrings\.xml/g, "工作簿共享文本")
    .replace(/\b(?:Rendered page|Page) (\d+)\b/g, "第 $1 页").replace(/\bParagraph (\d+)\b/g, "第 $1 段")
    .replace(/页 links\b/g, "页链接").replace(/页 OCR\b/g, "页文字识别（OCR）")
    .replace(/\bSlide (\d+)\b/g, "第 $1 张幻灯片").replace(/\bShape (\d+)\b/g, "对象 $1")
    .replace(/\bTable (\d+)\b/g, "表格 $1").replace(/!?\bRow (\d+(?:–\d+)?)\b/g, " 第 $1 行").trim();
}

type Finding = { label: string; masked?: string; location: string; risk?: string; custom?: boolean };

function FindingGroup({ title, findings, total = findings.length }: {
  title: string;
  findings: Finding[];
  total?: number;
}) {
  const [expanded, setExpanded] = useState(false);
  const count = Math.max(total, findings.length);
  if (!count) return null;
  const limit = 5;
  return (
    <section className="attachment-findings" aria-label={title}>
      <h3>{title}<span>{count} 处</span></h3>
      <ul>
        {findings.slice(0, expanded ? undefined : limit).map((item, index) => (
          <li key={index}>
            <div>
              <strong>{item.label}</strong>
              {item.custom && <span className="attachment-custom">自定义</span>}
              {item.risk && <small data-risk={item.risk}>{riskLabel(item.risk)}</small>}
              {item.masked && <mark>{item.masked}</mark>}
            </div>
            {item.location && <span title={item.location}><LocateFixed size={13} />{locationLabel(item.location)}</span>}
          </li>
        ))}
      </ul>
      {findings.length > limit && <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        {expanded ? "收起" : `展开其余 ${findings.length - limit} 处`}<ChevronDown size={14} />
      </button>}
      {count > findings.length && <p>另有 {count - findings.length} 处未提供定位信息，请检查整个文件。</p>}
    </section>
  );
}

type ReviewProps = {
  file: UploadedFile;
  acknowledged: boolean;
  unsupported: boolean;
  sendIssue?: string;
  onClose: () => void;
  onRemove: () => void;
  onUpload: () => void;
  onRetry: () => void;
  onAcknowledge: () => void;
};

export function AttachmentReviewDialog({
  file, acknowledged, unsupported, sendIssue, onClose, onRemove, onUpload, onRetry, onAcknowledge,
}: ReviewProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const heading = useId();
  const description = useId();
  useEffect(() => {
    const dialog = ref.current!;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.open = true;
    return () => dialog.close?.();
  }, []);

  const state = attachmentState(file);
  const result = file.review_result;
  const pii = result?.pii_result;
  const duration = scanDuration(file);
  const confirm = state === "review" && !acknowledged;
  const blocked = state === "blocked";
  const incomplete = state === "incomplete";
  const title = blocked ? pii?.status === "blocked" && !result?.hits?.length ? "文件含有个人身份信息" : "附件已拦截"
    : incomplete ? "附件审核未完成" : confirm ? "请确认附件风险" : acknowledged ? "已确认附件风险" : "附件审核通过";
  const guidance = blocked ? "请修改原文件后重新上传，或移除附件继续对话。"
    : incomplete ? "暂时无法发送原文件。请重新审核，或检查文件是否加密、损坏。"
    : unsupported ? (sendIssue || "当前选择无法接收此原件。") + "请返回对话调整发送方式，或移除附件。"
    : confirm ? "请确认你有权分享以下内容。确认后，仍需在对话框中手动发送原文件。"
    : "发送消息时将附上原文件，系统不会修改文件内容。";

  // Only use masked evidence. Historical matched_text, summaries and diagnostics can contain raw data.
  const personal = pii?.findings.map(item => ({
    label: entityLabels[item.type] || item.type, masked: item.masked, location: item.location,
  })) ?? [];
  const hits = result?.hits ?? [];
  const safety: Finding[] = [];
  const business: Finding[] = [];
  for (const hit of hits) {
    const group = hit.category.startsWith("safety:") ? safety : business;
    group.push({
      label: categoryLabel(hit.category), masked: hit.masked_text, location: hit.location, risk: hit.risk_level,
      custom: hit.category.startsWith("custom:"),
    });
  }
  const noDetail = !pii?.hit_count && !personal.length && !hits.length && !result?.image_recognition?.findings.length;
  return (
    <dialog ref={ref} aria-labelledby={heading} aria-describedby={description} className="attachment-dialog"
      data-state={state} onCancel={event => { event.preventDefault(); onClose(); }}>
      <header>
        <div className="attachment-emblem">{blocked || incomplete || confirm ? <ShieldAlert /> : <ShieldCheck />}</div>
        <div>
          <h2 id={heading}>{title}</h2>
          <p id={description}>{guidance}</p>
        </div>
        <button type="button" className="icon-btn" aria-label="关闭" onClick={onClose}><X size={18} /></button>
      </header>
      <div className="attachment-report">
        <div className="attachment-info">
          <FileText size={20} />
          <div>
            <strong>{file.original_filename}</strong>
            <div>
              <span>附件 #{file.id}</span>
              <span>{formatBytes(file.size_bytes)}</span>
              {duration && <span><Clock3 size={13} />审核耗时 {duration}</span>}
              {!!result?.total_chunks && <span>内容片段 {result.reviewed_chunks}/{result.total_chunks}</span>}
              {!!result?.total_visual_units && <span>图像 {result.reviewed_visual_units}/{result.total_visual_units}</span>}
            </div>
          </div>
        </div>
        <FindingGroup title="个人身份信息" findings={personal} total={pii?.hit_count} />
        <FindingGroup title="商务敏感内容" findings={business} />
        <FindingGroup title="内容安全" findings={safety} />
        {result?.image_recognition && <ImageReviewDetails result={result.image_recognition} />}
        {blocked && !!result?.failed_locations?.length && (
          <p>部分内容未能完成审核。这里只列出已识别的风险，请检查整个文件。</p>
        )}
        {noDetail && (blocked || state === "review") && <p>
          {result?.categories?.length ? `命中类别包括${result.categories.map(categoryLabel).join("、")}。` : ""}
          未返回具体位置，请检查整个文件。
        </p>}
        {(personal.length > 0 || hits.some(item => item.masked_text)) &&
          <p className="attachment-privacy"><LockKeyhole size={13} />仅展示脱敏片段，原文件未被修改。</p>}
      </div>
      <footer>
        <button type="button" className="attachment-remove" onClick={onRemove}><Trash2 size={15} />移除附件</button>
        {(blocked || incomplete || confirm) && pii?.status !== "blocked" &&
          <button type="button" className="secondary-btn" onClick={onRetry}><RefreshCw size={15} />重新审核</button>}
        {blocked || incomplete
          ? <button type="button" className="primary-btn" onClick={onUpload}><Upload size={15} />重新上传</button>
          : confirm && !unsupported
            ? <button type="button" className="primary-btn" onClick={onAcknowledge}>确认附件风险</button>
            : <button type="button" className="primary-btn" onClick={onClose}>返回对话</button>}
      </footer>
    </dialog>
  );
}
