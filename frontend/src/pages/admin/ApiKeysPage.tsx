import { FormEvent, useEffect, useState } from "react";
import { Check, Eye, EyeOff, KeyRound, Save, Trash2 } from "lucide-react";
import { apiFetch } from "../../api/client";
import type { Provider } from "../../api/types";
import { PageTitle } from "../../components/PageTitle";
import { ActionDialog } from "../../components/ActionDialog";
import { useDemoAdmin } from "../../state/AuthContext";

export function ApiKeysPage() {
  const demo = useDemoAdmin();
  const [providers, setProviders] = useState<Provider[]>([]);
  const [selectedProvider, setSelectedProvider] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [visible, setVisible] = useState(false);
  const [baseUrl, setBaseUrl] = useState("");
  const [defaultModel, setDefaultModel] = useState("");
  const [models, setModels] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmation, setConfirmation] = useState<"clear" | "delete" | null>(null);
  const providerId = selectedProvider.trim().toLowerCase();
  const current = providers.find((item) => item.provider === providerId);
  const clearsKey = Boolean(current?.masked_api_key && !apiKey.trim());

  useEffect(() => {
    loadProviders().catch((exc) => setStatus(exc instanceof Error ? exc.message : "提供商加载失败。"));
  }, []);

  async function loadProviders(preferred?: string) {
    const data = await apiFetch<{ providers: Provider[] }>("/api/providers");
    setProviders(data.providers);
    const item = data.providers.find((provider) => provider.provider === preferred) ?? data.providers[0];
    if (item) hydrate(item);
  }

  function hydrate(provider: Provider) {
    setSelectedProvider(provider.provider);
    setBaseUrl(provider.base_url);
    if (!demo) {
      setDefaultModel(provider.default_model);
      setModels(provider.models.join("\n"));
    }
    setApiKey("");
    setVisible(false);
    setStatus("");
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (clearsKey) setConfirmation("clear");
    else update(false);
  }

  async function update(remove: boolean) {
    setStatus("");
    setBusy(true);
    try {
      if (remove) {
        await apiFetch<void>(`/api/providers/${encodeURIComponent(providerId)}`, { method: "DELETE" });
      } else {
        await apiFetch<Provider>("/api/providers", {
          method: "POST",
          body: JSON.stringify({
            provider: selectedProvider,
            api_key: apiKey,
            base_url: baseUrl,
            ...(!demo && {
              default_model: defaultModel,
              models: models.split(/\r?\n|,/).map((item) => item.trim()).filter(Boolean),
            }),
          }),
        });
      }
      setApiKey("");
      setVisible(false);
      await loadProviders(providerId);
      setStatus(remove ? "已删除该提供商的自定义配置。" : "配置已保存。");
    } catch (exc) {
      setStatus(exc instanceof Error ? exc.message : "操作失败，请重试。");
    } finally {
      setBusy(false);
      setConfirmation(null);
    }
  }

  return (
    <>
      <PageTitle title="模型与密钥" subtitle="管理模型提供商、接口地址和 API 密钥" />
      <div className="provider-layout">
        <section className="panel provider-list" aria-label="模型提供商">
          <h2>提供商</h2>
          {providers.map((provider) => (
            <button aria-pressed={provider === current} key={provider.provider} disabled={busy} onClick={() => hydrate(provider)}>
              <span>
                <strong>{provider.display_name}</strong>
                <small>{provider.requires_api_key ? provider.masked_api_key || "未配置密钥" : "本地模型"}</small>
              </span>
              {provider === current && <Check size={16} />}
            </button>
          ))}
        </section>
        <form className="panel form-stack provider-editor" onSubmit={submit}>
          <div className="settings-heading">
            <KeyRound size={18} /><h2>{current?.display_name || "提供商配置"}</h2>
          </div>
          <div className={demo ? undefined : "settings-pair"}>
            <label>提供商标识<input required value={selectedProvider} onChange={(event) => setSelectedProvider(event.target.value)} /></label>
            {!demo && <label>默认模型<input value={defaultModel} onChange={(event) => setDefaultModel(event.target.value)} /></label>}
          </div>
          <label>接口地址（Base URL）
            <input type="text" value={baseUrl} onChange={(event) => setBaseUrl(event.target.value)}
              placeholder={demo && current?.base_url === "" ? "地址含模型标识，留空可保留现有地址" : undefined} />
          </label>
          <div className="provider-key">
            <label htmlFor="provider-api-key">API 密钥</label>
            <div className="provider-secret">
              <input id="provider-api-key" type={visible ? "text" : "password"} autoComplete="new-password" value={apiKey}
                aria-describedby={clearsKey ? "provider-key-warning" : undefined}
                onChange={(event) => setApiKey(event.target.value)} placeholder={current?.requires_api_key === false ? "本地模型无需密钥" : "输入 API 密钥"} />
              <button type="button" className="icon-btn" aria-label={visible ? "隐藏密钥" : "显示密钥"} onClick={() => setVisible(!visible)}>
                {visible ? <EyeOff size={16} /> : <Eye size={16} />}
              </button>
            </div>
            {clearsKey && <small id="provider-key-warning">已配置密钥。留空保存将清除现有密钥。</small>}
          </div>
          {demo ? <p className="muted">自动使用平台默认模型。</p> :
            <label>模型列表<textarea rows={5} value={models} onChange={(event) => setModels(event.target.value)} placeholder="每行一个模型，或用英文逗号分隔" /></label>}
          <div className="settings-actions">
            <button className="primary-btn" disabled={busy}><Save size={16} />{busy ? "处理中…" : "保存配置"}</button>
            <button className="secondary-btn danger-text" type="button" disabled={busy || !providerId} onClick={() => setConfirmation("delete")}>
              <Trash2 size={15} /> 删除配置
            </button>
          </div>
          {status && <div className="status-line" role="status">{status}</div>}
        </form>
      </div>
      {confirmation && (
        <ActionDialog title={confirmation === "delete" ? "删除提供商配置" : "清除现有密钥"} danger busy={busy}
          confirm={busy ? "处理中…" : confirmation === "delete" ? "确认删除" : "清除并保存"}
          onClose={() => setConfirmation(null)} onConfirm={() => update(confirmation === "delete")}>
          <p>{confirmation === "delete"
            ? `将删除 ${current?.display_name || providerId} 的密钥和自定义配置，恢复默认模型列表和接口地址。`
            : `密钥输入框为空。继续保存将清除 ${current?.display_name} 的现有密钥。`}</p>
        </ActionDialog>
      )}
    </>
  );
}
