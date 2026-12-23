import { useEffect, useState } from "react";
import { ScanLine } from "lucide-react";
import { apiFetch } from "../../api/client";
import { imageFilterCategories, type ImageFilterStrength, type ImageRecognitionConfig, type ImageRecognitionSettings } from "../../api/types";
import { imageCategoryLabels, imageModeLabels, imageProviderLabels } from "../../utils/imageRecognition";
import { useDemoAdmin } from "../../state/AuthContext";
import { platformName } from "./rulePlatforms";

const endpoint = "/api/console/scanners/image-recognition";
const strengthLabels: Record<ImageFilterStrength, string> = {
  none: "关闭",
  low: "低 · 仅拦截高置信度",
  medium: "中 · 拦截中、高置信度",
  high: "高 · 拦截所有命中",
};

export function ImageRecognitionPanel() {
  const demo = useDemoAdmin();
  const [settings, setSettings] = useState<ImageRecognitionSettings | null>(null);
  const [draft, setDraft] = useState<ImageRecognitionConfig | null>(null);
  const [reload, setReload] = useState(0);
  const [pending, setPending] = useState<"save" | "restore" | null>(null);
  const [customModel, setCustomModel] = useState(false);
  const saving = pending !== null;
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let cancelled = false;
    apiFetch<ImageRecognitionSettings>(endpoint).then((data) => {
      if (cancelled) return;
      setSettings(data);
      setDraft(data.config);
    }).catch((error) => {
      if (!cancelled) setNotice(!demo && error instanceof Error ? error.message : "无法读取图像识别配置。");
    });
    return () => { cancelled = true; };
  }, [reload, demo]);

  async function update(action: "save" | "restore") {
    if (!draft || (action === "save" && !demo && !draft.model.trim())) return;
    setPending(action);
    setNotice("");
    try {
      const { mode, provider, thresholds } = draft;
      const options = action === "restore" ? { method: "DELETE" }
        : { method: "PUT", body: JSON.stringify({ mode, provider, thresholds, ...(!demo && { model: draft.model.trim() }) }) };
      const saved = await apiFetch<ImageRecognitionSettings>(endpoint, options);
      setSettings(saved);
      setDraft(saved.config);
      setCustomModel(false);
      setNotice(action === "restore" ? "已恢复原 OCR 审核。" : "图像识别配置已保存。");
    } catch (error) {
      setNotice(!demo && error instanceof Error ? error.message : "更新图像识别配置失败。");
    } finally {
      setPending(null);
    }
  }

  function edit(changes: Partial<ImageRecognitionConfig>) {
    if (draft) setDraft({ ...draft, ...changes });
    setNotice("");
  }

  const models = settings?.providers?.find((item) => item.provider === draft?.provider)?.models ?? [];
  const showCustomModel = customModel || !models.includes(draft?.model ?? "");
  const imageSupport = !demo && draft ? settings?.image_input_support?.[draft.provider]?.[draft.model.trim()] : undefined;
  const incompatible = draft?.mode !== "ocr" && imageSupport === false;

  return <section className="panel scanner-runtime-panel" aria-labelledby="image-recognition-heading">
    <div className="settings-heading">
      <ScanLine size={18} /><h2 id="image-recognition-heading">图像附件识别与过滤</h2>
    </div>
    {settings && draft ? <>
      {!settings.configured && <p>目前沿用原有图片审核流程。首次保存后，各内容类别将采用下方过滤强度。</p>}
      <div className="scanner-runtime-controls">
        <label>识别模式
          <select value={draft.mode} disabled={saving} onChange={(event) =>
            edit({ mode: event.target.value as ImageRecognitionConfig["mode"] })}>
            {Object.entries(imageModeLabels).map(([mode, label]) => <option key={mode} value={mode}>{label}</option>)}
          </select>
        </label>
        <label>图像审核提供商
          <select value={draft.provider} disabled={saving} onChange={(event) => {
            const provider = event.target.value as ImageRecognitionConfig["provider"];
            if (demo) return edit({ provider });
            const model = provider === settings.config.provider ? settings.config.model
              : settings.providers.find((item) => item.provider === provider)?.models[0] ?? "";
            setCustomModel(false);
            edit({ provider, model });
          }}>
            {settings.providers.map(({ provider }) => <option key={provider} value={provider}>{demo ? platformName(provider) : imageProviderLabels[provider]}</option>)}
          </select>
        </label>
        {!demo && <>
          <label>图像审核模型
            <select value={showCustomModel ? "" : draft.model} disabled={saving} aria-describedby="image-input-hint" onChange={(event) => {
              const model = event.target.value;
              setCustomModel(!model);
              edit({ model });
            }}>
              {models.map((model) => <option key={model} value={model}>{model}</option>)}
              <option value="">自定义模型…</option>
            </select>
          </label>
          {showCustomModel && <label>自定义模型名称
            <input value={draft.model} disabled={saving} maxLength={256} placeholder="输入已部署的模型名"
              onChange={(event) => { setCustomModel(true); edit({ model: event.target.value }); }} />
          </label>}
        </>}
      </div>
      {demo && <p>自动使用平台默认模型。</p>}
      <p id="image-input-hint" aria-live="polite" className={incompatible ? "rule-warning" : undefined}>
        {draft.mode === "ocr" ? "启用分类过滤时，仅将 OCR 提取的文字交给分类模型，不发送图片。各类别均关闭时，跳过分类推理。"
          : incompatible ? "该模型仅支持文本，请切换为「仅 OCR 文字识别」或选择支持图片输入的模型。"
          : <>
            {imageSupport === true && <span className="audit-result allowed">支持图片输入</span>}
            {draft.provider !== "ollama" && "通过本地隐私预检后，"}
            {draft.mode === "both" ? "模型会收到图片和提取到的 OCR 文字。" : "模型只接收图片，不附带 OCR 文字。"}
            {!demo && imageSupport === undefined && "请确认所选模型支持图片输入。"}
          </>}
      </p>
      <fieldset className="image-filter-controls" disabled={saving}>
        <legend>各类别过滤强度</legend>
        {imageFilterCategories.map((category) => <label key={category}>
          {imageCategoryLabels[category]}
          <select aria-label={`${imageCategoryLabels[category]}（${category}）`} value={draft.thresholds[category]} onChange={(event) =>
            edit({ thresholds: { ...draft.thresholds, [category]: event.target.value as ImageFilterStrength } })}>
            {Object.entries(strengthLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>)}
      </fieldset>
      <p>个人身份信息与源代码仍按各自的审核策略处理。</p>
      <div className="settings-actions image-filter-actions">
        <button className="primary-btn" type="button" onClick={() => update("save")} disabled={saving || incompatible || (!demo && !draft.model.trim())}>
          {pending === "save" ? "正在保存…" : "保存图像识别配置"}
        </button>
        {settings.configured && <button className="secondary-btn" type="button" disabled={saving} onClick={() => update("restore")}>
          {pending === "restore" ? "正在恢复…" : "恢复原 OCR 审核"}
        </button>}
      </div>
    </> : notice ? <div><button type="button" className="secondary-btn" onClick={() => {
      setNotice("");
      setReload((value) => value + 1);
    }}>重新加载图像识别配置</button></div> : <p>正在读取图像识别配置…</p>}
    {notice && <p role="status">{notice}</p>}
  </section>;
}
