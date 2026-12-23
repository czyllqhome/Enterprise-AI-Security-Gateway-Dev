import { useEffect, useState } from "react";
import { BriefcaseBusiness, Fingerprint, ShieldCheck } from "lucide-react";
import { apiFetch } from "../../api/client";
import type { BusinessSensitiveScannerConfig, ConsoleScannersResponse, PiiConfig } from "../../api/types";
import { PageTitle } from "../../components/PageTitle";
import { useDemoAdmin } from "../../state/AuthContext";
import { ImageRecognitionPanel } from "./ImageRecognitionPanel";
import { platformName } from "./rulePlatforms";
import { BusinessPolicyPanel, RulePolicyPanel, StrengthPicker } from "./RulePolicyPanel";
import { piiLevel, piiThresholds, ruleNames } from "./ruleCoverage";

const toggleableScanners = new Set(["bancode", "prompt_injection", "ban_topics", "pii", "business_sensitive", "custom_regex"]);
const engines = { presidio: "Presidio / 中英文 spaCy", privacy_filter: "OpenAI Privacy Filter" };
type BusinessProvider = BusinessSensitiveScannerConfig["provider"];
type Area = "rules" | "policy" | "pii" | "business" | "businessPolicy";

export function ScannersPage() {
  const demo = useDemoAdmin();
  const [data, setData] = useState<ConsoleScannersResponse | null>(null);
  const [piiEngine, setPiiEngine] = useState<PiiConfig["engine"]>("presidio");
  const [piiThreshold, setPiiThreshold] = useState(0.5);
  const [selectedProvider, setSelectedProvider] = useState<BusinessProvider>("ollama");
  const [selectedModel, setSelectedModel] = useState("");
  const [enterpriseUrl, setEnterpriseUrl] = useState("");
  const [enterpriseKey, setEnterpriseKey] = useState("");
  const [status, setStatus] = useState<{ area: Area; text: string; error?: boolean } | null>(null);
  const [pending, setPending] = useState<Area | null>(null);
  const busy = pending !== null;
  const piiConfig = demo ? null : data?.pii_config;
  const businessConfig = data?.business_sensitive_config;
  const enterprise = !demo && selectedProvider === "enterprise";
  const connection = businessConfig?.enterprise;
  const baseUrl = enterpriseUrl.trim().replace(/\/+$/, "");
  const reuseKey = connection?.has_api_key && baseUrl === connection.base_url;
  const businessOptions = businessConfig?.options ?? [];
  const businessModelOptions = businessOptions.filter((option) => option.provider === selectedProvider);
  const providers = [...new Set(businessOptions.map((option) => option.provider))]
    .filter((provider) => !demo || provider !== "enterprise");

  useEffect(() => {
    let active = true;
    apiFetch<ConsoleScannersResponse>("/api/console/scanners").then((result) => {
      if (active) hydrateScanners(result);
    }).catch((exc) => {
      if (active) setStatus({ area: "rules", error: true, text: !demo && exc instanceof Error ? exc.message : "无法读取检测规则状态。" });
    });
    return () => { active = false; };
  }, [demo]);

  function hydrateScanners(result: ConsoleScannersResponse, area?: Area) {
    setData(result);
    if (!demo && (!area || area === "pii") && result.pii_config) {
      setPiiEngine(result.pii_config.engine);
      setPiiThreshold(result.pii_config.threshold ?? 0.5);
    }
    if ((!area || area === "business") && result.business_sensitive_config) {
      setSelectedProvider(result.business_sensitive_config.provider);
      setEnterpriseKey("");
      setEnterpriseUrl(result.business_sensitive_config.enterprise?.base_url ?? "");
      if (!demo) setSelectedModel(result.business_sensitive_config.model);
    }
  }

  async function save(area: Area, payload: object, success: string) {
    const paths = { rules: "", policy: "", businessPolicy: "", pii: "/pii", business: "/business-sensitive" };
    setPending(area);
    setStatus(area === "pii" ? { area, text: "正在加载并检查所选 PII 引擎…" } : null);
    try {
      const result = await apiFetch<ConsoleScannersResponse>(`/api/console/scanners${paths[area]}`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      hydrateScanners(result, area);
      setStatus({ area, text: success });
      return true;
    } catch (exc) {
      setStatus({ area, error: true, text: !demo && exc instanceof Error ? exc.message : "配置更新失败，请重试。" });
      return false;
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
    setEnterpriseKey("");
    setEnterpriseUrl(connection?.base_url ?? "");
    setSelectedProvider(provider);
    if (!demo) setSelectedModel(provider === businessConfig?.provider ? businessConfig.model
      : businessOptions.find((item) => item.provider === provider)?.model ?? "");
  }

  function notice(area: Area) {
    return status?.area === area && <p className="status-line" role={status.error ? "alert" : "status"}>{status.text}</p>;
  }

  return (
    <>
      <PageTitle title="检测规则" subtitle="管理检测范围、识别强度和异常处理方式" />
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
                  const name = ruleNames[scanner.id] || (demo ? "其他检测规则" : scanner.name);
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

        {data?.rule_policy && <RulePolicyPanel policy={data.rule_policy} enabled={data.enabled_scanners}
          busy={busy} saving={pending === "policy"} onEdit={() => { if (status?.area === "policy") setStatus(null); }}
          onSave={(changes) => save("policy", { rule_policy: changes }, "文本过滤策略已保存。")}>
          {notice("policy")}
        </RulePolicyPanel>}

        {piiConfig && <section className="panel scanner-runtime-panel" aria-labelledby="pii-heading">
          <div className="settings-heading">
            <Fingerprint size={18} /><h2 id="pii-heading">PII 识别方案</h2>
            <span className={`audit-result ${piiConfig.available ? "allowed" : "review"}`}>
              {piiConfig.available ? "可用" : "未就绪，请检查本地模型"}
            </span>
          </div>
          <div className="runtime-summary">
            <p>当前方案：{engines[piiConfig.engine]}</p>
            {!!Object.keys(piiConfig.models ?? {}).length && <details><summary>当前引擎详情</summary>
              <p>{Object.entries(piiConfig.models).map(([name, version]) => `${name} ${version}`).join(" · ")}</p>
            </details>}
          </div>
          <div className="scanner-runtime-controls pii-controls">
            <label>全局 PII 引擎
              <select value={piiEngine} disabled={busy} onChange={(event) => {
                setPiiEngine(event.target.value as PiiConfig["engine"]);
                if (status?.area === "pii") setStatus(null);
              }}>
                {Object.entries(engines).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            {piiEngine === "presidio" ? <div>
              <StrengthPicker label="PII 识别强度" value={piiLevel(piiThreshold)} disabled={busy} onChange={(level) => {
                setPiiThreshold(piiThresholds[level]);
                if (status?.area === "pii") setStatus(null);
              }} />
              <p>{!piiLevel(piiThreshold) ? "沿用自定义阈值 " : "置信度阈值 "}{piiThreshold}。强度越高，识别范围越广，也越容易误报。此设置同时影响聊天和附件，不改变正则匹配。</p>
            </div> : <p>此引擎不支持置信度调节。可在文本过滤策略中选择要过滤的个人信息类别。</p>}
          </div>
          <p>聊天消息可在脱敏后发送。附件含个人身份信息时，请修改原文件后重新上传。</p>
          <div className="settings-actions">
            <button className="primary-btn" type="button" disabled={busy}
              onClick={() => save("pii", { engine: piiEngine, threshold: piiEngine === "presidio" ? piiThreshold : (piiConfig.threshold ?? 0.5) },
                "PII 方案已更新。现有预览和附件需要按新方案重新审核。")}>
              {pending === "pii" ? "检查中…" : "保存 PII 方案"}
            </button>
            {notice("pii")}
          </div>
        </section>}

        {(businessConfig || data?.rule_policy) && <section className="panel scanner-runtime-panel rule-policy business-policy" aria-labelledby="business-policy-heading">
          <div className="settings-heading">
            <BriefcaseBusiness size={18} /><h2 id="business-policy-heading">商务敏感规则</h2>
          </div>
          {businessConfig && <section className="business-recognition" aria-labelledby="business-recognition-heading">
            <div className="runtime-summary">
              <h3 id="business-recognition-heading">商务敏感内容识别</h3>
              <span className={`audit-result ${businessConfig.configured ? "allowed" : "review"}`}>
                {businessConfig.configured ? "已配置" : "未配置"}
              </span>
              {demo ? <p>识别平台：{platformName(businessConfig.provider)}</p> :
                <p>当前模型：{businessConfig.provider} / {businessConfig.model}</p>}
              {!demo && <details><summary>运行详情</summary><p>{businessConfig.detail}</p></details>}
            </div>
            <form className={enterprise ? "business-controls enterprise-controls" : "business-controls"}
              onChange={() => { if (status?.area === "business") setStatus(null); }}
              onSubmit={(event) => {
                event.preventDefault();
                if (demo && selectedProvider === "enterprise") return;
                save("business", {
                  provider: selectedProvider,
                  ...(!demo && { model: selectedModel.trim() }),
                  ...(enterprise && { base_url: baseUrl, api_key: enterpriseKey.trim() || undefined }),
                }, demo ? "商务敏感内容识别平台已更新。" : "商务敏感内容识别模型已更新。");
              }}>
              <label>提供商
                <select value={selectedProvider} disabled={busy} onChange={(event) => setBusinessProvider(event.target.value as BusinessProvider)}>
                  {demo && businessConfig.provider === "enterprise" && <option value="enterprise" disabled>{platformName("enterprise")}</option>}
                  {providers.map((provider) => <option key={provider} value={provider}>{platformName(provider)}</option>)}
                </select>
              </label>
              {demo ? <p>{selectedProvider === "enterprise" ? "由管理员配置。" : "自动使用平台默认模型。"}</p> : enterprise ? <>
                <label>模型 ID
                  <input required disabled={busy} value={selectedModel} maxLength={128} placeholder="输入已部署的微调模型 ID"
                    onChange={(event) => setSelectedModel(event.target.value)} />
                </label>
                <label>接口地址（Base URL）
                  <input type="url" required disabled={busy} maxLength={255} autoComplete="off" spellCheck={false}
                    value={enterpriseUrl} placeholder="https://model.example.com/v1" onChange={(event) => {
                      setEnterpriseUrl(event.target.value);
                      setEnterpriseKey("");
                    }} />
                </label>
                <label>API 密钥
                  <input type="password" autoComplete="new-password" required={!reuseKey} disabled={busy} maxLength={340}
                    value={enterpriseKey} placeholder={reuseKey ? "已配置，留空保留原密钥" : connection?.has_api_key ? "地址已变更，请重新填写密钥" : "输入 API Key"}
                    onChange={(event) => setEnterpriseKey(event.target.value)} />
                </label>
              </> : <label>模型
                <select value={selectedModel} disabled={busy} onChange={(event) => setSelectedModel(event.target.value)}>
                  {businessModelOptions.map((option) => <option key={option.model} value={option.model}>{option.model}</option>)}
                </select>
              </label>}
              <div className="business-model-actions">
                {enterprise && <div className="enterprise-help">
                  <p>接口需兼容 OpenAI Chat Completions 并支持 JSON 输出。保存后，网关会将待审核的聊天和附件文本发送到此地址。</p>
                  {!connection?.key_encryption_enabled && <p className="rule-warning">当前环境会明文保存密钥。请先在服务器配置密钥加密，再录入真实密钥。</p>}
                </div>}
                <button className="secondary-btn" type="submit" disabled={busy || (demo && selectedProvider === "enterprise")
                  || (enterprise && (!selectedModel.trim() || !baseUrl || (!reuseKey && !enterpriseKey.trim())))}>
                  {pending === "business" ? "保存中…" : demo ? "保存平台" : "保存模型"}
                </button>
              </div>
            </form>
            {notice("business")}
          </section>}
          {data?.rule_policy && <BusinessPolicyPanel policy={data.rule_policy} enabled={data.enabled_scanners}
            busy={busy} saving={pending === "businessPolicy"} onEdit={() => { if (status?.area === "businessPolicy") setStatus(null); }}
            onSave={(changes) => save("businessPolicy", { rule_policy: changes }, "商务敏感规则已保存。")}>
            {notice("businessPolicy")}
          </BusinessPolicyPanel>}
        </section>}
        <ImageRecognitionPanel />
      </div>
    </>
  );
}
