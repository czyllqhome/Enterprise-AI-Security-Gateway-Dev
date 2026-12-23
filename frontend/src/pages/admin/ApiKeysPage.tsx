import { useEffect, useState } from "react";
import {
  Box, CircleAlert, CircleCheck, Eye, EyeOff, Globe2, KeyRound, LoaderCircle, PlugZap, Plus, Save, Trash2,
} from "lucide-react";
import { apiFetch } from "../../api/client";
import type { Provider, ProviderConnectionTest } from "../../api/types";
import { PageTitle } from "../../components/PageTitle";
import { ActionDialog } from "../../components/ActionDialog";
import { useDemoAdmin } from "../../state/AuthContext";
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

function draftFor(item: Provider | undefined, demo: boolean): Draft {
  return {
    id: item?.provider ?? "",
    name: item?.display_name ?? "",
    baseUrl: item?.base_url ?? "",
    apiKey: "",
    defaultModel: demo ? "" : item?.default_model ?? "",
    models: demo ? "" : item?.models.join("\n") ?? "",
  };
}

const platformLogos = new Map([
  ["openai", openaiLogo], ["qwen", bailianLogo], ["openrouter", openrouterLogo],
  ["bedrock", bedrockLogo], ["ollama", ollamaLogo],
]);

function PlatformIcon({ id }: { id: string }) {
  const logo = platformLogos.get(id);
  return <span className="platform-icon" data-platform={id} aria-hidden="true">
    {logo ? <img src={logo} alt="" /> : <Globe2 size={23} />}
  </span>;
}

export function ApiKeysPage() {
  const demo = useDemoAdmin();
  const [providers, setProviders] = useState<Provider[]>([]);
  const [unencrypted, setUnencrypted] = useState(false);
  const [selected, setSelected] = useState<Provider>();
  const [creating, setCreating] = useState(false);
  const [draft, setDraft] = useState(() => draftFor(undefined, demo));
  const [visible, setVisible] = useState(false);
  const [notice, setNotice] = useState<{ success: boolean; message: string } | null>(null);
  const [pending, setPending] = useState<Action | "load" | null>("load");
  const [confirmation, setConfirmation] = useState<"clear" | "delete" | null>(null);

  const busy = pending !== null;
  const current = creating ? undefined : selected;
  const custom = creating || Boolean(current?.is_custom);
  const bedrock = current?.provider === "bedrock";
  const requiresKey = current?.requires_api_key ?? true;
  const hasKey = Boolean(current?.masked_api_key);
  const addressChanged = !!current && draft.baseUrl.trim().replace(/\/+$/, "") !== current.base_url.replace(/\/+$/, "");
  const needsNewKey = requiresKey && (creating || (hasKey && addressChanged));
  const models = [...new Set(draft.models.split(/[\n,，]/).map(model => model.trim()).filter(Boolean))];
  const defaultModel = models.includes(draft.defaultModel) ? draft.defaultModel : models[0] ?? "";
  const providerId = draft.id.trim().toLowerCase();

  function select(item?: Provider) {
    if (item) setSelected(item);
    setCreating(!item);
    setDraft(draftFor(item, demo));
    setNotice(null);
    setVisible(false);
  }

  function edit(changes: Partial<Draft>) {
    setDraft(prev => ({ ...prev, ...changes }));
    setNotice(null);
  }

  async function load(preferred?: string, signal?: AbortSignal) {
    const { providers: items, key_encryption_enabled } = await apiFetch<{
      providers: Provider[]; key_encryption_enabled?: boolean;
    }>("/api/providers", { signal });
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
  }, [demo]);

  function validate(action: Action) {
    if (creating && providers.some(item => item.provider === providerId)) return "平台标识已存在，请换一个标识。";
    if (custom && !demo && !draft.name.trim()) return "请填写平台名称。";
    if (!demo && !models.length) return "请至少填写一个模型 ID。";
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
    setPending(action);
    setNotice(null);
    setVisible(false);
    const payload = {
      provider: providerId,
      api_key: action === "clear" ? "" : draft.apiKey.trim(),
      base_url: draft.baseUrl.trim(),
      ...(action === "clear" && { clear_api_key: true }),
      ...(creating && { create_only: true }),
      ...(custom && !demo && { is_custom: true, display_name: draft.name.trim() }),
      ...(!demo && { default_model: defaultModel, models }),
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
        {!demo && <button className="primary-btn" disabled={busy || creating || !selected} onClick={() => select()}>
          <Plus size={16} />添加第三方平台
        </button>}
      </PageTitle>
      {pending === "load" ? <p className="muted" role="status">正在加载平台…</p> :
        !providers.length && notice ? <p role="alert" className="error-text">{notice.message}</p> :
        <div className="platform-layout">
          <section className="platform-options" aria-label="模型平台">
            {providers.map(item => (
              <button key={item.provider} aria-pressed={item === current} disabled={busy}
                onClick={() => { if (item !== current) select(item); }}>
                <PlatformIcon id={item.provider} />
                <span>
                  <strong>{item.display_name}</strong>
                  <small>
                    <span className={item.requires_api_key ? (item.configured ? "has-key" : "needs-key") : ""}>
                      {item.requires_api_key ? (item.configured ? "已配置密钥" : "待配置密钥") : "无需密钥"}
                    </span>
                    {!demo && " · " + item.models.length + " 个模型"}
                  </small>
                </span>
                {item === current && <CircleCheck size={15} aria-hidden="true" />}
              </button>
            ))}
          </section>

          <form className="panel platform-editor" onSubmit={event => { event.preventDefault(); void run("save"); }}>
            <header>
              <PlatformIcon id={current?.provider ?? ""} />
              <div>
                <h2>{current?.display_name ?? "添加第三方平台"}</h2>
                <p>{!current ? "支持 OpenAI 兼容的 Chat Completions 接口，使用 Bearer 密钥认证。"
                  : (custom ? "自定义平台" : "内置平台") + " · " + current.provider}</p>
              </div>
            </header>
            <fieldset disabled={busy}>
              <h3><KeyRound size={16} />连接设置</h3>
              {custom && !demo && <div className="platform-pair">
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
                  value={draft.baseUrl} required={!(demo && !current?.base_url)} spellCheck={false}
                  onChange={event => edit({ baseUrl: event.target.value })}
                  placeholder={demo && !current?.base_url ? "地址含模型标识，留空可保留现有地址" : "https://api.example.com/v1"} />
              </label>
              {custom && <p className="platform-address-help">请使用 HTTPS 地址，无需填写末尾的 /chat/completions。本机回环地址可使用 HTTP。</p>}
              {requiresKey ? <div className="provider-key">
                <div className="platform-key-label">
                  <label htmlFor="provider-api-key">API 密钥</label>
                  {hasKey && <>
                    <code>{current?.masked_api_key}</code>
                    {!draft.apiKey && !addressChanged && <button type="button" onClick={() => setConfirmation("clear")}>清除密钥</button>}
                  </>}
                </div>
                <div className="provider-secret">
                  <input id="provider-api-key" type={visible ? "text" : "password"} autoComplete="new-password"
                    required={needsNewKey} spellCheck={false} value={draft.apiKey}
                    onChange={event => edit({ apiKey: event.target.value })}
                    placeholder={hasKey && !addressChanged ? "留空保留现有密钥，输入新密钥可替换" : "输入 API 密钥"} />
                  <button type="button" className="icon-btn" aria-label={visible ? "隐藏密钥" : "显示密钥"} onClick={() => setVisible(!visible)}>
                    {visible ? <EyeOff size={16} /> : <Eye size={16} />}
                  </button>
                </div>
                {hasKey && addressChanged && <small>接口地址已更改，请重新填写对应的密钥。</small>}
                {unencrypted && <small>当前环境会明文保存密钥。请先在服务器配置密钥加密，再录入真实密钥。</small>}
              </div> : <p>{bedrock ? "使用服务器配置的 AWS 凭证和区域。" : "本地模型无需 API 密钥。"}</p>}
              {demo && <p>自动使用平台默认模型。</p>}
            </fieldset>
            {!demo && <fieldset disabled={busy}>
              <h3><Box size={16} />模型设置</h3>
              <label>默认模型
                <select value={defaultModel} disabled={!models.length} onChange={event => edit({ defaultModel: event.target.value })}>
                  {!models.length && <option value="">请先填写模型列表</option>}
                  {models.map(model => <option key={model} value={model}>{model}</option>)}
                </select>
              </label>
              <label>模型列表
                <textarea rows={3} value={draft.models} required spellCheck={false} aria-describedby="provider-model-help"
                  onChange={event => edit({ models: event.target.value })} placeholder="输入平台提供的模型 ID" />
              </label>
              <p id="provider-model-help">每行填写一个模型 ID，也可用逗号分隔。新会话会优先使用默认模型。</p>
            </fieldset>}
            <footer>
              {notice && <div className="platform-notice" role={notice.success ? "status" : "alert"}>
                {notice.success ? <CircleCheck size={16} /> : <CircleAlert size={16} />}{notice.message}
              </div>}
              <p>测试连接会调用一次默认模型，可能产生少量费用。测试不会保存修改。</p>
              <div className="platform-actions">
                {current && current.updated_at !== null && <button className="danger-text" type="button" disabled={busy}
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
            </footer>
          </form>
        </div>}
      {confirmation && (
        <ActionDialog title={confirmation === "clear" ? "清除现有密钥" : custom ? "删除自定义平台" : "删除提供商配置"} danger busy={busy}
          confirm={busy ? "处理中…" : confirmation === "delete" ? "确认删除" : "清除并保存"}
          onClose={() => setConfirmation(null)} onConfirm={() => run(confirmation)}>
          <p>{confirmation === "clear"
            ? "将清除 " + current?.display_name + " 的现有密钥并保存当前配置。重新配置密钥前，该平台将无法使用。"
            : custom ? "将删除 " + current?.display_name + " 及其密钥和模型列表。使用此平台的会话需要切换到其他平台。"
            : "将删除 " + current?.display_name + " 的自定义配置及密钥，恢复默认模型列表和接口地址。"}</p>
        </ActionDialog>
      )}
    </div>
  );
}
