import type { AttachmentContext, ChatSession, Provider } from "../api/types";
import { formatBytes } from "./AttachmentReviewDialog";

const formats: Record<string, string> = {
  pdf: "application/pdf",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", bmp: "image/bmp", webp: "image/webp",
};
export const reviewExtensions = Object.keys(formats).map(key => "." + key);

// An extension is a hint during upload only. After that use the server-verified MIME.
export function uploadingType(name: string) {
  return formats[name.slice(name.lastIndexOf(".") + 1).toLowerCase()];
}

function formatLabel(mime: string) {
  if (mime === "image/jpeg") return "JPG/JPEG";
  return Object.keys(formats).find(ext => formats[ext] === mime)?.toUpperCase() || mime;
}

export function targetCapabilities(provider: Provider | undefined, model: string, session?: ChatSession | null) {
  return {
    types: session ? session.attachment_mime_types ?? [] : provider?.attachment_mime_types_by_model?.[model] ?? [],
    maxBytes: session?.attachment_max_bytes ?? provider?.attachment_max_bytes,
    missingKey: provider?.requires_api_key && !provider.configured,
  };
}

type Target = ReturnType<typeof targetCapabilities>;
type Attachment = { content_type: string; size_bytes: number };
type Issue = { reason: string; history: boolean };

export function capabilityHint(target: Target, demo: boolean) {
  const subject = demo ? "当前平台" : "当前模型";
  const allowed = [...new Set(target.types)].filter(type => Object.values(formats).includes(type));
  if (!allowed.length) return subject + "未开启原件发送，仍可上传 Office、PDF 和图片进行审核。";
  if (target.missingKey) return "当前平台尚未配置，仍可上传 Office、PDF 和图片进行审核。";
  const limit = target.maxBytes ? "，含历史附件合计不超过 " + formatBytes(target.maxBytes) : "";
  return subject + "支持发送 " + allowed.map(formatLabel).join("、") + " 原件" + limit + "。其他可上传格式仅供审核。";
}

export function sendIssue(target: Target, history: AttachmentContext | undefined, file: Attachment | null, demo: boolean): Issue | null {
  const subject = demo ? "当前平台" : "当前模型";
  const previous = history?.size_bytes ?? 0;
  const unsupported = history?.mime_types.filter(mime => !target.types.includes(mime)) ?? [];
  if (unsupported.length) {
    return { reason: subject + "不支持对话历史中的 " + unsupported.map(formatLabel).join("、") + " 原件。", history: true };
  }
  const limit = target.maxBytes;
  if (limit != null && previous > limit) {
    return { reason: "历史附件已超过" + subject + "的 " + formatBytes(limit) + " 上限。", history: true };
  }
  if (file && !target.types.includes(file.content_type)) {
    return { reason: subject + "不支持发送此格式的原文件（" + formatLabel(file.content_type) + "）。", history: false };
  }
  if (file && limit != null && previous + file.size_bytes > limit) {
    const combined = file.size_bytes <= limit;
    const size = combined ? previous + file.size_bytes : file.size_bytes;
    const label = combined ? "本次附件与历史附件合计" : "本次附件大小";
    const extra = formatBytes(size) === formatBytes(limit) ? "（超出 " + formatBytes(size - limit) + "）" : "";
    return {
      reason: label + (extra ? "" : " " + formatBytes(size) + "，") + "超过" + subject + "的 " + formatBytes(limit) + " 上限" + extra + "。",
      history: combined,
    };
  }
  if ((previous || file) && target.missingKey) {
    return { reason: "当前平台尚未配置 API Key，暂时无法发送附件。", history: Boolean(previous) };
  }
  return null;
}

export function AttachmentCompatibility({ issue, file, history, providers, demo, selectedProvider, selectedModel, disabled, onSwitch, onNew }: {
  issue: Issue;
  file: Attachment | null;
  history?: AttachmentContext;
  providers: Provider[];
  demo: boolean;
  selectedProvider: string;
  selectedModel: string;
  disabled: boolean;
  onSwitch: (provider: string, model: string) => void;
  onNew: () => void;
}) {
  const options = providers.flatMap(provider => {
    const models = demo ? [""] : provider.models.length ? provider.models : [provider.default_model];
    return models.filter(model =>
      (provider.provider !== selectedProvider || model !== selectedModel)
      && !sendIssue(targetCapabilities(provider, model), history, file, demo)
    ).map(model => ({
      provider: provider.provider, model,
      label: demo ? provider.display_name : provider.display_name + " · " + model,
    }));
  });
  const selectLabel = demo ? "切换到兼容平台" : "切换到兼容模型";
  const help = issue.history ? "新会话不会携带历史消息。"
    : options.length ? "请" + selectLabel + "，或移除附件继续对话。" : "可移除附件继续文字对话。";
  return <div className="attachment-compatibility">
    <p role="alert">{issue.reason}{help}</p>
    {options.length > 0 && <select aria-label={selectLabel} value="" disabled={disabled} onChange={event => {
      const choice = options[Number(event.target.value)];
      if (choice) onSwitch(choice.provider, choice.model);
    }}>
      <option value="" disabled>{selectLabel}</option>
      {options.map((target, index) => <option key={index} value={index}>{target.label}</option>)}
    </select>}
    {issue.history && <button className="secondary-btn" type="button" disabled={disabled} onClick={onNew}>
      在新会话继续
    </button>}
  </div>;
}
