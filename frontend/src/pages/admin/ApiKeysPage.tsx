import { useEffect, useState } from "react";
import {
  Box, CircleAlert, CircleCheck, Eye, EyeOff, Globe2, KeyRound, LoaderCircle, PlugZap, Plus, Save, Server, Trash2,
} from "lucide-react";
import { apiFetch } from "../../api/client";
import type { Provider, ProviderConnectionTest } from "../../api/types";
import { PageTitle } from "../../components/PageTitle";
import { ActionDialog } from "../../components/ActionDialog";
import openaiLogo from "../../assets/providers/openai.svg";
import bailianLogo from "../../assets/providers/bailian.png";
import openrouterLogo from "../../assets/providers/openrouter.svg";
import bedrockLogo from "../../assets/providers/bedrock.svg";
import ollamaLogo from "../../assets/providers/ollama.png";
import "./providers.css";

type Action = "save" | "test" | "clear" | "delete";
type Draft = {
  id: string;
  name: string;
  baseUrl: string;
  apiKey: string;
  defaultModel: string;
  models: string;
};

function draftFor(item?: Provider): Draft {
  return {
    id: item?.provider ?? "",
    name: item?.display_name ?? "",
    baseUrl: item?.base_url ?? "",
    apiKey: "",
    defaultModel: item?.default_model ?? "",
    models: item?.models.join("\n") ?? "",
  };
}

const platformLogos = new Map([
  ["openai", openaiLogo], ["qwen", bailianLogo], ["openrouter", openrouterLogo],
  ["bedrock", bedrockLogo], ["ollama", ollamaLogo],
]);

function PlatformIcon({ id, local }: { id: string; local?: boolean }) {
  const logo = platformLogos.get(id);
  return <span className="platform-icon" data-platform={id} aria-hidden="true">
    {logo ? <img src={logo} alt="" /> : local ? <Server size={23} /> : <Globe2 size={23} />}
  </span>;
}

export function ApiKeysPage() {
  const [providers, setProviders] = useState<Provider[]>([]);
  const [unencrypted, setUnencrypted] = useState(false);
  const [selected, setSelected] = useState<Provider>();
  const [creating, setCreating] = useState(false);
  const [creatingLocal, setCreatingLocal] = useState(false);
  const [draft, setDraft] = useState(() => draftFor());
  const [modelEntry, setModelEntry] = useState("");
  const [visible, setVisible] = useState(false);
  const [notice, setNotice] = useState<{ success: boolean; message: string } | null>(null);
  const [pending, setPending] = useState<Action | "load" | null>("load");
  const [confirmation, setConfirmation] = useState<"clear" | "delete" | "save" | null>(null);

  const busy = pending !== null;
  const current = creating ? undefined : selected;
  const custom = creating || Boolean(current?.is_custom);
  const bedrock = current?.provider === "bedrock";
  const local = creating ? creatingLocal : !!current?.is_enterprise_local;
  const requiresKey = current?.requires_api_key ?? !local;
  const hasKey = Boolean(current?.masked_api_key);
  const addressChanged = !!current && draft.baseUrl.trim().replace(/\/+$/, "") !== current.base_url.replace(/\/+$/, "");
  const needsNewKey = (requiresKey && creating) || (hasKey && addressChanged);
  const models = [...new Set(draft.models.split(/[\n,，]/).map(model => model.trim()).filter(Boolean))];
  const defaultModel = models.includes(draft.defaultModel) ? draft.defaultModel : models[0] ?? "";
  const providerId = draft.id.trim().toLowerCase();
  const removed = current?.models.filter(model => !models.includes(model)) ?? [];
  const locks = new Map(Object.entries(current?.locked_models ?? {}));

  function select(item?: Provider, createLocal = false) {
    if (item) setSelected(item);
    setCreating(!item);
    setCreatingLocal(createLocal);
    setDraft(draftFor(item));
    setModelEntry("");
    setNotice(null);
    setVisible(false);
  }

  function edit(changes: Partial<Draft>) {
    setDraft(prev => ({ ...prev, ...changes }));
    setNotice(null);
  }

  function addModel() {
    const model = modelEntry.trim();
    if (!model || models.includes(model) || model.length > 128 || /[,，]/.test(model)) {
      setNotice({ success: false, message: "请填写一个不重复的模型 ID，最长 128 个字符。多个模型可使用批量编辑。" });
      return;
    }
    edit({ models: [...models, model].join("\n") });
    setModelEntry("");
  }

  function removeModel(model: string) {
    const next = models.filter(item => item !== model);
    edit({ models: next.join("\n"), defaultModel: model === defaultModel ? next[0] : defaultModel });
  }

  async function load(preferred?: string, signal?: AbortSignal) {
    const { providers: items, key_encryption_enabled } = await apiFetch<{
      providers: Provider[]; key_encryption_enabled?: boolean;
    }>("/api/providers?manage=true", { signal });
    if (signal?.aborted) return;
    setUnencrypted(key_encryption_enabled === false);
    setProviders(items);
    select(items.find(item => item.provider === preferred) ?? items[0]);
  }

  useEffect(() => {
    const controller = new AbortController();
    load(undefined, controller.signal).catch(() => {
      if (!controller.signal.aborted) setNotice({ success: false, message: "平台列表加载失败，请刷新页面重试。" });
    }).finally(() => { if (!controller.signal.aborted) setPending(null); });
    return () => controller.abort();
  }, []);

  function validate(action: Action) {
    if (creating && providers.some(item => item.provider === providerId)) return "平台标识已存在，请换一个标识。";
    if (custom && !draft.name.trim()) return "请填写平台名称。";
    if (modelEntry.trim()) return "请先点击「添加模型」，或清空尚未添加的模型 ID。";
    if (!models.length) return "请至少填写一个模型 ID。";
    const locked = removed.find(model => locks.has(model));
    if (locked) return locked + " · " + locks.get(locked);
    if (models.some(model => model.length > 128)) return "单个模型 ID 不能超过 128 个字符。";
    if (needsNewKey && !draft.apiKey.trim()) return "请填写当前接口地址对应的 API 密钥。";
    if (requiresKey && action === "test" && !hasKey && !draft.apiKey.trim()) return "测试前请填写 API 密钥。";
    if (draft.apiKey.trim() && !/^[!-~]{1,340}$/.test(draft.apiKey.trim())) return "密钥最多 340 个可见 ASCII 字符，不能包含空格。";
  }

  async function run(action: Action) {
    if (busy) return;
    const issue = action === "delete" ? null : validate(action);
    if (issue) {
      setNotice({ success: false, message: issue });
      setConfirmation(null);
      return;
    }
    if (action === "save" && removed.length && confirmation !== "save") {
      setConfirmation("save");
      return;
    }
    setPending(action);
    setNotice(null);
    setVisible(false);
    const payload = {
      provider: providerId,
      api_key: action === "clear" ? "" : draft.apiKey.trim(),
      base_url: draft.baseUrl.trim(),
      ...(action === "clear" && { clear_api_key: true }),
      ...(creating && { create_only: true }),
      ...(custom && { is_custom: true, display_name: draft.name.trim() }),
      ...(local && { is_enterprise_local: true }),
      default_model: defaultModel, models,
    };
    try {
      if (action === "test") {
        const result = await apiFetch<ProviderConnectionTest>("/api/providers/test", {
          method: "POST", body: JSON.stringify(payload),
        });
        setNotice({ success: result.success, message: result.message + " · " + result.latency_ms + " ms" });
        return;
      }
      if (action === "delete") {
        await apiFetch<void>("/api/providers/" + encodeURIComponent(providerId), { method: "DELETE" });
      } else {
        await apiFetch<Provider>("/api/providers", { method: "POST", body: JSON.stringify(payload) });
      }
      setDraft(prev => ({ ...prev, apiKey: "" }));
      try {
        await load(providerId);
        const message = action === "delete" ? (custom ? "已删除自定义平台。" : "已删除该提供商的自定义配置。")
          : action === "clear" ? "已清除密钥并保存配置。" : "配置已保存。";
        setNotice({ success: true, message });
      } catch {
        setNotice({ success: false, message: "操作已完成，平台列表更新失败，请刷新页面。" });
      }
    } catch (error) {
      setNotice({ success: false, message: error instanceof Error ? error.message : "操作失败，请重试。" });
    } finally {
      setConfirmation(null);
      setPending(null);
    }
  }

  return (
    <div className="model-platforms">
      <PageTitle title="模型与密钥" subtitle="管理聊天可用的模型平台、接口地址和访问密钥">
        <div className="platform-create">
          <button className="secondary-btn" disabled={busy || creating || !selected} onClick={() => select(undefined, true)}>
            <Server size={16} />添加企业本地平台
          </button>
          <button className="primary-btn" disabled={busy || creating || !selected} onClick={() => select()}>
            <Plus size={16} />添加第三方平台
          </button>
        </div>
      </PageTitle>
      {pending === "load" ? <p className="muted" role="status">正在加载平台…</p> :
        !providers.length && notice ? <p role="alert" className="error-text">{notice.message}</p> :
        <div className="platform-layout">
          <section className="platform-options" aria-label="模型平台">
            {providers.map(item => (
              <button key={item.provider} aria-pressed={item === current} disabled={busy}
                onClick={() => { if (item !== current) select(item); }}>
                <PlatformIcon id={item.provider} local={item.is_enterprise_local} />
                <span>
                  <strong>{item.display_name}</strong>
                  <small>
                    <span className={item.requires_api_key ? (item.configured ? "has-key" : "needs-key") : ""}>
                      {item.is_enterprise_local ? "企业本地" : item.requires_api_key ? (item.configured ? "已配置密钥" : "待配置密钥") : "无需密钥"}
                    </span>
                    {" · " + item.models.length + " 个模型"}
                  </small>
                </span>
                {item === current && <CircleCheck size={15} aria-hidden="true" />}
              </button>
            ))}
          </section>

          <form className="panel platform-editor" onSubmit={event => { event.preventDefault(); void run("save"); }}>
            <header>
              <PlatformIcon id={current?.provider ?? ""} local={local} />
              <div>
                <h2>{current?.display_name ?? (local ? "添加企业本地平台" : "添加第三方平台")}</h2>
                <p>{!current ? "使用 OpenAI 兼容的 Chat Completions 接口。" + (local ? "支持免密或 Bearer 密钥认证。" : "需要 Bearer 密钥认证。")
                  : (local ? "企业本地部署" : custom ? "第三方平台" : "内置平台") + " · " + current.provider}</p>
              </div>
            </header>
            <fieldset disabled={busy}>
              <h3><KeyRound size={16} />连接设置</h3>
              {custom && <div className="platform-pair">
                <label>平台名称
                  <input required autoFocus={creating} maxLength={128} value={draft.name} placeholder="如 企业模型服务"
                    onChange={event => edit({ name: event.target.value })} />
                </label>
                {creating && <label>平台标识
                  <input required maxLength={64} value={draft.id} placeholder="如 enterprise-ai" spellCheck={false}
                    pattern="[a-z][a-z0-9_\-]{0,63}" title="以小写字母开头，可以包含数字、下划线和短横线"
                    onChange={event => edit({ id: event.target.value.toLowerCase() })} />
                </label>}
              </div>}
              <label>接口地址（Base URL）
                <input type={bedrock ? "text" : "url"} readOnly={bedrock} maxLength={255}
                  value={draft.baseUrl} required spellCheck={false}
                  onChange={event => edit({ baseUrl: event.target.value })}
                  placeholder={local ? "http://127.0.0.1:8000/v1" : "https://api.example.com/v1"} />
              </label>
              {custom && <p className="platform-address-help">{local
                ? "填写网关服务器可访问的地址。建议使用 HTTPS。本机回环和免密私网 IP 可使用 HTTP，内容将以明文传输。"
                : "远程地址请使用 HTTPS，本机回环可使用 HTTP。"}无需填写末尾的 /chat/completions。</p>}
              {requiresKey || local ? <div className="provider-key">
                <div className="platform-key-label">
                  <label htmlFor="provider-api-key">API 密钥</label>
                  {local && !needsNewKey && <span>可选</span>}
                  {hasKey && <>
                    <code>{current?.masked_api_key}</code>
                    {!draft.apiKey && !addressChanged && <button type="button" onClick={() => setConfirmation("clear")}>清除密钥</button>}
                  </>}
                </div>
                <div className="provider-secret">
                  <input id="provider-api-key" type={visible ? "text" : "password"} autoComplete="new-password"
                    required={needsNewKey} spellCheck={false} value={draft.apiKey}
                    onChange={event => edit({ apiKey: event.target.value })}
                    placeholder={hasKey && !addressChanged ? "留空保留现有密钥，输入新密钥可替换" :
                      local && !needsNewKey ? "免密部署可留空" : "输入 API 密钥"} />
                  <button type="button" className="icon-btn" aria-label={visible ? "隐藏密钥" : "显示密钥"} onClick={() => setVisible(!visible)}>
                    {visible ? <EyeOff size={16} /> : <Eye size={16} />}
                  </button>
                </div>
                {hasKey && addressChanged && <small>接口地址已更改，请重新填写对应的密钥。</small>}
                {unencrypted && <small>当前环境会明文保存密钥。请先在服务器配置密钥加密，再录入真实密钥。</small>}
              </div> : <p>{bedrock ? "使用服务器配置的 AWS 凭证和区域。" : "本地模型无需 API 密钥。"}</p>}
            </fieldset>
            <fieldset disabled={busy}>
              <h3><Box size={16} />模型设置</h3>
              <label>默认模型
                <select value={defaultModel} disabled={!models.length} onChange={event => edit({ defaultModel: event.target.value })}>
                  {!models.length && <option value="">请先填写模型列表</option>}
                  {models.map(model => <option key={model} value={model}>{model}</option>)}
                </select>
              </label>
              <div className="platform-add-model">
                <label>模型 ID
                  <input maxLength={128} value={modelEntry} spellCheck={false} placeholder="输入模型 ID"
                    onChange={event => { setModelEntry(event.target.value); setNotice(null); }}
                    onKeyDown={event => {
                      if (event.key === "Enter" && !event.nativeEvent.isComposing) { event.preventDefault(); addModel(); }
                    }} />
                </label>
                <button type="button" className="secondary-btn" onClick={addModel} disabled={!modelEntry.trim()}>
                  <Plus size={16} />添加模型
                </button>
              </div>
              {models.length > 0 && <ul className="platform-models" aria-label="可用模型">
                {models.map(model => {
                  const reason = locks.get(model) || (models.length === 1 ? "请至少保留一个模型" : "");
                  return <li key={model}>
                    <div><strong>{model}</strong>{model === defaultModel && <span>默认</span>}
                      {reason && <small>{reason}</small>}
                    </div>
                    <button type="button" className="icon-btn" title={reason || "移除模型"} disabled={!!reason}
                      aria-label={"移除模型 " + model} onClick={() => removeModel(model)}><Trash2 size={16} /></button>
                  </li>;
                })}
              </ul>}
              <details className="platform-bulk" key={current?.provider ?? "new"}>
                <summary>批量编辑模型列表</summary>
                <label>模型列表
                  <textarea rows={3} value={draft.models} spellCheck={false} aria-describedby="provider-model-help"
                    onChange={event => edit({ models: event.target.value })} placeholder="每行一个模型 ID，也可用逗号分隔" />
                </label>
              </details>
              <p id="provider-model-help">保存配置后生效。移除默认模型时，列表中的首个模型将成为默认模型。</p>
              {!!removed.length && <p className="platform-removed">待移除 {removed.join("、")}</p>}
            </fieldset>
            <footer>
              {notice && <div className="platform-notice" role={notice.success ? "status" : "alert"}>
                {notice.success ? <CircleCheck size={16} /> : <CircleAlert size={16} />}{notice.message}
              </div>}
              <p>测试连接会调用一次默认模型，可能产生少量费用。测试不会保存修改。</p>
              <div className="platform-actions">
                {current && current.updated_at !== null && <button className="danger-text" type="button"
                  disabled={busy || !!current.deletion_blocked_reason} title={current.deletion_blocked_reason}
                  onClick={() => setConfirmation("delete")}><Trash2 size={15} />{custom ? "删除平台" : "删除配置"}</button>}
                {creating && selected && <button className="secondary-btn" type="button" disabled={busy}
                  onClick={() => select(selected)}>取消</button>}
                <button className="secondary-btn" type="button" disabled={busy}
                  onClick={event => { if (event.currentTarget.form?.reportValidity()) void run("test"); }}>
                  {pending === "test" ? <LoaderCircle className="spin" size={16} /> : <PlugZap size={16} />}
                  {pending === "test" ? "测试中…" : "测试连接"}
                </button>
                <button className="primary-btn" disabled={busy}><Save size={16} />{pending === "save" ? "保存中…" : "保存配置"}</button>
              </div>
              {current?.updated_at && current.deletion_blocked_reason && <p className="platform-blocked">
                暂不能删除{custom ? "平台" : "配置"}，{current.deletion_blocked_reason}
              </p>}
            </footer>
          </form>
        </div>}
      {confirmation && (
        <ActionDialog title={confirmation === "save" ? "确认移除模型" : confirmation === "clear" ? "清除现有密钥" : custom ? "删除自定义平台" : "删除提供商配置"} danger busy={busy}
          confirm={busy ? "处理中…" : confirmation === "save" ? "移除并保存" : confirmation === "delete" ? "确认删除" : "清除并保存"}
          onClose={() => setConfirmation(null)} onConfirm={() => run(confirmation)}>
          <p>{confirmation === "save" ? "将保存平台配置，默认模型为 " + defaultModel + "。"
            : confirmation === "clear"
            ? "将清除 " + current?.display_name + " 的现有密钥并保存当前配置。" + (local ? "之后将使用免密访问。" : "重新配置密钥后才能继续使用。")
            : custom ? "将删除 " + current?.display_name + " 及其密钥和模型列表。"
            : "将删除 " + current?.display_name + " 的自定义配置及密钥，恢复默认模型列表和接口地址。"}</p>
          {confirmation !== "delete" && !!removed.length && <p>从 {current?.display_name} 移除 {removed.join("、")}</p>}
        </ActionDialog>
      )}
    </div>
  );
}
