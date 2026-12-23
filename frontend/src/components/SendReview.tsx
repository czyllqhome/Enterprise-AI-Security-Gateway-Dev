import { useEffect, useRef } from "react";
import { ArrowDown, FileCheck2, ShieldAlert, ShieldCheck, X } from "lucide-react";
import type { BusinessSensitiveFinding, ChatPreview, GuardrailEntity, Provider } from "../api/types";
import { businessLabels, ruleNames } from "../pages/admin/ruleCoverage";
import { useDemoAdmin } from "../state/AuthContext";

export const entityLabels: Record<string, string> = {
  ADDRESS: "地址", BANK_CARD: "银行卡", CHINESE_ID: "身份证号", CN_MOBILE_NUMBER: "手机号",
  EMAIL_ADDRESS: "电子邮箱", PERSON: "姓名", PHONE_NUMBER: "电话号码", ACCOUNT_NUMBER: "账号", SECRET: "密钥",
  IP_ADDRESS: "IP 地址", LOCATION: "位置", CREDIT_CARD: "信用卡", PRIVATE_URL: "私人网址", PRIVATE_DATE: "私人日期",
};
export function categoryLabel(category: string) {
  if (category.startsWith("custom:")) return category.slice(7);
  const key = category.replace(/^safety:/, "");
  const names = category.startsWith("safety:") ? ruleNames : businessLabels;
  return Object.prototype.hasOwnProperty.call(names, key) ? names[key] : key.replace(/_/g, " ");
}
const scannerLabels: Record<string, string> = {
  privacy_filter: "OPF Privacy Filter", presidio: "Presidio", pii: "PII",
  custom_regex: "自定义正则", llm_guard: "LLM Guard", llm_guard_secrets: "LLM Guard Secrets",
};

export function riskLabel(level: string) {
  return ({ high: "高风险", medium: "中风险", low: "低风险" } as Record<string, string>)[level] || level;
}

function sourceLabel(entity: GuardrailEntity) {
  const sources = entity.sources?.length ? entity.sources : entity.source ? [entity.source] : [];
  return sources.map((source) => scannerLabels[source] || source).join("、") || "检测规则";
}

function HighlightedText({ preview }: { preview: ChatPreview }) {
  // Keep the exact server-provided text, only decorating returned placeholders.
  const tokens = new Set(preview.detected_entities.map((entity) => entity.replacement).filter(Boolean));
  if (!tokens.size) return <>{preview.sanitized_message}</>;
  const patterns = Array.from(tokens, token => token.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  return <>{preview.sanitized_message.split(new RegExp(`(${patterns.join("|")})`, "g")).map((part, index) =>
    tokens.has(part) ? <mark key={index}>{part}</mark> : part
  )}</>;
}

type ReviewProps = {
  preview: ChatPreview | null;
  findings: BusinessSensitiveFinding[];
  blocked: boolean;
  model: string;
  provider?: Provider;
  busy: boolean;
  status: string;
  onEdit: () => void;
  onConfirm: () => void;
};

export function SendReview({ preview, findings, blocked, model, provider, busy, status, onEdit, onConfirm }: ReviewProps) {
  const demo = useDemoAdmin();
  const platform = provider?.display_name || "尚未选择";
  const reviewing = !!preview || findings.length > 0;
  const entities = preview?.detected_entities ?? [];
  const redacted = !!preview && (preview.has_sensitive_data || preview.sanitized_message !== preview.original_message);
  const action = redacted ? "发送脱敏内容" : "确认继续发送";
  const title = blocked ? "安全策略已阻断" : reviewing ? "发送前检查" : "发送审阅";
  const closeRef = useRef<HTMLButtonElement>(null);
  const content = useRef<HTMLDivElement>(null);

  useEffect(() => {
    closeRef.current?.focus({ preventScroll: true });
    if (content.current) content.current.scrollTop = 0;
  }, [preview, reviewing]);

  return (
    <aside id="send-review" aria-labelledby="review-title" className={`send-review${blocked ? " is-blocked" : ""}`}
      onKeyDown={(event) => { if (event.key === "Escape") onEdit(); }}>
      <div className="review-head">
        <h2 id="review-title">{blocked ? <ShieldAlert size={20} /> : <ShieldCheck size={20} />}{title}</h2>
        <button type="button" ref={closeRef} className="icon-btn" aria-label="关闭审阅" onClick={onEdit}><X size={18} /></button>
      </div>
      <div className="review-scroll" ref={content}>
        {!reviewing && <>
          <p>请先输入消息并点击发送。需要确认时，可以在这里核对内容。</p>
          <section className="review-card">
            <h3>{demo ? "当前平台" : "当前模型"}</h3>
            <p>{platform}{!demo && ` · ${model || "未选择模型"}`}</p>
            {!demo && provider && <small>{provider.requires_api_key === false ? "本地模型" : provider.configured ? provider.masked_api_key || "密钥已配置" : "未配置 API Key"}</small>}
          </section>
          <section className="review-card">
            <h3>消息与附件</h3>
            <p>如需脱敏，确认后只会将脱敏内容发给模型。被阻断的消息需要修改后重新检查。</p>
            <p>附件单独审核。发送原文件还需要当前平台支持该文件格式。</p>
          </section>
        </>}
        {blocked && <p className="error-text">{preview?.blocked_reason || "内容存在安全风险，请修改消息或移除相关附件。"}</p>}
        {findings.map((finding, index) => (
          <article className="review-card business-finding" key={index}>
            <h3>{finding.source === "attachment" ? finding.filename || "上传附件" : "聊天内容"} · {riskLabel(finding.result.risk_level)}</h3>
            <p>{finding.source === "attachment" ? "附件含商务敏感内容，请核对原文件。" : finding.result.summary || "检测到商务敏感内容。"}</p>
            {!!finding.result.categories?.length && <ul>{finding.result.categories.map((category, i) =>
              <li key={i}><strong>{category.name && categoryLabel(category.name)}</strong>{finding.source !== "attachment" && category.reason && `：${category.reason}`}</li>
            )}</ul>}
          </article>
        ))}
        {preview && <>
          {entities.length > 0 && <>
            <p>识别出 <strong>{entities.length} 处</strong>敏感信息{!blocked && "，请核对替换结果"}。</p>
            <section className="review-card" aria-label="敏感信息替换结果">
              {entities.map((entity, index) => (
                <div key={index} className="review-entity">
                  <h3>{entityLabels[entity.type] || entity.type} <small>{entityLabels[entity.type] && entity.type}</small></h3>
                  <div className="review-change">
                    <span className="review-before">{entity.masked}</span>
                    <ArrowDown size={14} aria-label="替换为" />
                    <mark>{entity.replacement}</mark>
                  </div>
                  {!demo && <small>来源 · {sourceLabel(entity)}</small>}
                </div>
              ))}
            </section>
          </>}
          {!blocked && <section className="review-card">
            <h3>将发送给 {demo ? platform : model}</h3>
            <p className="review-message"><HighlightedText preview={preview} /></p>
            {preview.attachment_file_id != null && <small><FileCheck2 size={14} /> 包含原文件附件</small>}
          </section>}
          <details className="review-card">
            <summary>查看原始内容</summary>
            <p className="review-message">{preview.original_message}</p>
          </details>
          <div className="review-meta">
            {preview.pii_engine && <span>PII · {!demo && `${preview.pii_engine} · `}{preview.pii_hit_count ?? entities.length} 处</span>}
            {!!preview.custom_regex_hit_count && <span>自定义正则 · {preview.custom_regex_hit_count} 处</span>}
            {Number.isFinite(preview.scan_duration_ms) && <span>扫描耗时 {Math.round(preview.scan_duration_ms)} ms</span>}
          </div>
        </>}
      </div>
      {reviewing && <div className="review-actions">
        {status && <div className="error-text" role="alert">{status}</div>}
        {!blocked && <button className="primary-btn" type="button" disabled={busy} onClick={onConfirm}>
          <ShieldCheck size={17} />{action}
        </button>}
        <button className="secondary-btn" type="button" onClick={onEdit}>返回修改</button>
      </div>}
    </aside>
  );
}
