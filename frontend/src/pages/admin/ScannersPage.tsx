import { useEffect, useState } from "react";
import { BriefcaseBusiness, Fingerprint, ShieldCheck } from "lucide-react";
import { apiFetch } from "../../api/client";
import type { BusinessSensitiveScannerConfig, ConsoleScannersResponse, PiiConfig } from "../../api/types";
import { PageTitle } from "../../components/PageTitle";
import { useDemoAdmin } from "../../state/AuthContext";
import { ImageRecognitionPanel } from "./ImageRecognitionPanel";
import { platformName, piiPlatforms } from "./rulePlatforms";

const scannerNames: Record<string, string> = {
  bancode: "源代码",
  prompt_injection: "提示注入",
  ban_topics: "限制主题",
  pii: "个人身份信息",
  privacy_filter: "个人身份信息",
  business_sensitive: "商务敏感内容",
  custom_regex: "自定义正则",
  deanonymize: "脱敏还原",
};
const toggleableScanners = new Set(["bancode", "prompt_injection", "ban_topics", "pii", "business_sensitive", "custom_regex"]);
const engines = { presidio: "Presidio / 中英文 spaCy", privacy_filter: "OpenAI Privacy Filter" };
type BusinessProvider = BusinessSensitiveScannerConfig["provider"];
type Area = "rules" | "pii" | "business";

export function ScannersPage() {
  const demo = useDemoAdmin();
  const [data, setData] = useState<ConsoleScannersResponse | null>(null);
  const [piiEngine, setPiiEngine] = useState<PiiConfig["engine"]>("presidio");
  const [selectedProvider, setSelectedProvider] = useState<BusinessProvider>("ollama");
  const [selectedModel, setSelectedModel] = useState("");
  const [status, setStatus] = useState<{ area: Area; text: string } | null>(null);
  const [pending, setPending] = useState<Area | null>(null);
  const busy = pending !== null;
  const piiConfig = data?.pii_config;
  const businessConfig = data?.business_sensitive_config;
  const businessOptions = businessConfig?.options ?? [];
  const businessModelOptions = businessOptions.filter((option) => option.provider === selectedProvider);
  const providers = businessOptions.filter((option, index) =>
    businessOptions.findIndex((item) => item.provider === option.provider) === index);

  useEffect(() => {
    let active = true;
    apiFetch<ConsoleScannersResponse>("/api/console/scanners").then((result) => {
      if (active) hydrateScanners(result);
    }).catch((exc) => {
      if (active) setStatus({ area: "rules", text: !demo && exc instanceof Error ? exc.message : "无法读取检测规则状态。" });
    });
    return () => { active = false; };
  }, [demo]);

  function hydrateScanners(result: ConsoleScannersResponse, area?: Area) {
    setData(result);
    if ((!area || area === "pii") && result.pii_config) setPiiEngine(result.pii_config.engine);
    if ((!area || area === "business") && result.business_sensitive_config) {
      setSelectedProvider(result.business_sensitive_config.provider);
      if (!demo) setSelectedModel(result.business_sensitive_config.model);
    }
  }

  async function save(area: Area, payload: object, success: string) {
    const paths = { rules: "", pii: "/pii", business: "/business-sensitive" };
    setPending(area);
    setStatus(area === "pii" ? { area, text: "正在加载并检查所选 PII 引擎…" } : null);
    try {
      const result = await apiFetch<ConsoleScannersResponse>(`/api/console/scanners${paths[area]}`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      hydrateScanners(result, area);
      setStatus({ area, text: success });
    } catch (exc) {
      setStatus({ area, text: !demo && exc instanceof Error ? exc.message : "配置更新失败，请重试。" });
    } finally {
      setPending(null);
    }
  }

  function setScannerEnabled(scannerId: string, isEnabled: boolean) {
    if (!data) return;
    const next = new Set(data.enabled_scanners);
    if (isEnabled) next.add(scannerId);
    else next.delete(scannerId);
    save("rules", { enabled_scanners: [...next], strict_mode: data.strict_mode }, "检测规则开关已更新。");
  }

  function setBusinessProvider(provider: BusinessProvider) {
    setSelectedProvider(provider);
    const option = businessOptions.find((item) => item.provider === provider);
    if (!demo && option) setSelectedModel(option.model);
  }

  function notice(area: Area) {
    return status?.area === area && <p className="status-line" role="status">{status.text}</p>;
  }

  return (
    <>
      <PageTitle title="检测规则" subtitle="管理安全检查、识别引擎与异常处理策略" />
      <div className="scanner-settings">
        <section className="panel scanner-rules">
          <div className="settings-heading">
            <ShieldCheck size={18} />
            <h2>安全检查</h2>
            {data && <label className="scanner-switch">
              严格模式
              <input type="checkbox" checked={data.strict_mode} disabled={busy}
                onChange={(event) => save("rules", { enabled_scanners: data.enabled_scanners, strict_mode: event.target.checked },
                  event.target.checked ? "严格模式已开启。" : "严格模式已关闭。")} />
            </label>}
          </div>
          {data ? <>
            <p className="muted">{data.strict_mode
              ? "严格模式已开启。必需的检测规则报错或超时时，网关将拦截该请求。"
              : "严格模式已关闭。检测规则报错或超时时，网关会继续执行其他可用的检测规则。"}</p>
            <div className="scanner-matrix">
              <table aria-label="检测规则状态">
                <thead><tr><th>检测项</th><th>可用性</th><th>运行状态</th><th>启用</th></tr></thead>
                <tbody>{data.scanners.map((scanner) => {
                  const name = scannerNames[scanner.id] || (demo ? "其他检测规则" : scanner.name);
                  return (
                    <tr key={scanner.id}>
                      <td>
                        {demo ? name : <details>
                          <summary>{name}</summary>
                          <p>{scanner.name} · {scanner.id}</p>
                          <p>{scanner.detail}</p>
                        </details>}
                      </td>
                      <td>{scanner.available ? "可用" : "不可用"}</td>
                      <td>
                        <span className={`audit-result ${scanner.active ? "allowed" : scanner.enabled ? "review" : ""}`}>
                          {scanner.active ? "运行中" : scanner.enabled ? "未就绪" : "已停用"}
                        </span>
                      </td>
                      <td>{toggleableScanners.has(scanner.id) ? (
                        <label className="scanner-switch">
                          <input type="checkbox" aria-label={`启用${name}检测规则`} checked={scanner.enabled} disabled={busy}
                            onChange={(event) => setScannerEnabled(scanner.id, event.target.checked)} />
                        </label>
                      ) : scanner.enabled ? "已启用" : "已停用"}</td>
                    </tr>
                  );
                })}</tbody>
              </table>
            </div>
          </> : !status && <p className="muted">正在读取检测规则状态…</p>}
          {notice("rules")}
        </section>

        {(piiConfig || businessConfig) && <div className="scanner-engines">
          {piiConfig && <section className="panel scanner-runtime-panel">
            <div className="settings-heading">
              <Fingerprint size={18} /><h2>PII 识别方案</h2>
            </div>
            {demo ? <p>识别平台：{piiPlatforms[piiConfig.engine]}</p> : <p>当前方案：{engines[piiConfig.engine]}</p>}
            <span className={`audit-result ${piiConfig.available ? "allowed" : "review"}`}>
              {piiConfig.available ? "可用" : demo ? "未就绪" : "未就绪，请检查本地模型"}
            </span>
            <label>{demo ? "PII 识别平台" : "全局 PII 引擎"}
              <select value={piiEngine} disabled={busy} onChange={(event) => setPiiEngine(event.target.value as PiiConfig["engine"])}>
                {Object.entries(demo ? piiPlatforms : engines).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            {!demo && <p>{Object.entries(piiConfig.models ?? {}).map(([name, version]) => `${name} ${version}`).join(" · ")}</p>}
            <p>聊天消息可在脱敏后发送。附件含个人身份信息时，请修改原文件后重新上传。</p>
            <div className="settings-actions">
              <button className="primary-btn" type="button" disabled={busy}
                onClick={() => save("pii", { engine: piiEngine, threshold: piiConfig.threshold ?? 0.5 },
                  "PII 方案已更新。现有预览和附件需要按新方案重新审核。")}>
                {pending === "pii" ? "检查中…" : "保存 PII 方案"}
              </button>
              {notice("pii")}
            </div>
          </section>}
          {businessConfig && <section className="panel scanner-runtime-panel">
            <div className="settings-heading">
              <BriefcaseBusiness size={18} /><h2>商务敏感内容识别</h2>
            </div>
            {demo ? <p>识别平台：{platformName(businessConfig.provider)}</p> :
              <p>当前模型：{businessConfig.provider} / {businessConfig.model}</p>}
            <span className={`audit-result ${businessConfig.configured ? "allowed" : "review"}`}>
              {businessConfig.configured ? "已配置" : "未配置"}
            </span>
            <label>提供商
              <select value={selectedProvider} disabled={busy} onChange={(event) => setBusinessProvider(event.target.value as BusinessProvider)}>
                {providers.map((option) => <option key={option.provider} value={option.provider}>{demo ? platformName(option.provider) : option.label}</option>)}
              </select>
            </label>
            {demo ? <p>自动使用平台默认模型。</p> : <>
              <label>模型
                <select value={selectedModel} disabled={busy} onChange={(event) => setSelectedModel(event.target.value)}>
                  {businessModelOptions.map((option) => <option key={option.model} value={option.model}>{option.model}</option>)}
                </select>
              </label>
              <details><summary>运行详情</summary><p>{businessConfig.detail}</p></details>
            </>}
            <div className="settings-actions">
              <button className="primary-btn" type="button" disabled={busy}
                onClick={() => save("business", { provider: selectedProvider, ...(!demo && { model: selectedModel }) },
                  demo ? "商务敏感内容识别平台已更新。" : "商务敏感内容识别模型已更新。")}>
                {pending === "business" ? "保存中…" : demo ? "保存平台" : "保存模型"}
              </button>
              {notice("business")}
            </div>
          </section>}
        </div>}
        <ImageRecognitionPanel />
      </div>
    </>
  );
}
