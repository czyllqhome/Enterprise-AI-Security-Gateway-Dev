import { useRef, useState, type ReactNode } from "react";
import { Check, ChevronLeft, ChevronRight, Plus, RotateCcw, Search, SlidersHorizontal, Trash2, Upload } from "lucide-react";
import type { CustomBusinessRule, RulePolicy, Sensitivity } from "../../api/types";
import { useDemoAdmin } from "../../state/AuthContext";
import { businessKey, businessProblem, cleanBusinessRules, mergeBusinessKeywords } from "../../utils/businessRules";
import { businessLabels, piiLabels, sensitivityLabels, topicLabels, topicScope } from "./ruleCoverage";

const injectionHelp = {
  low: "拦截明确的指令覆盖、安全绕过等行为，以及模型判定的越狱请求。",
  medium: "在低强度基础上，也拦截多项可疑行为，或同时被模型判为有风险的单项可疑行为。",
  high: "出现单项可疑行为就拦截，例如冒充授权或要求模型不得拒答。正常的审计或测试请求也可能被拦截。",
};

export function StrengthPicker({ label, value, disabled, onChange }: {
  label: string;
  value?: Sensitivity;
  disabled: boolean;
  onChange: (level: Sensitivity) => void;
}) {
  return <fieldset className="rule-strength" disabled={disabled}>
    <legend>{label}</legend>
    <div>
      {(Object.keys(sensitivityLabels) as Sensitivity[]).map((level) => <label key={level}>
        <input type="radio" name={label} checked={value === level} onChange={() => onChange(level)} />
        <span>{sensitivityLabels[level]}</span>
      </label>)}
    </div>
  </fieldset>;
}

function CategorySwitches({ title, labels, exclusions, disabled, onChange, children }: {
  title: string;
  labels: Record<string, string>;
  exclusions: string[];
  disabled: boolean;
  onChange: (items: string[]) => void;
  children: ReactNode;
}) {
  const entries = Object.entries(labels);
  const count = entries.filter(([id]) => !exclusions.includes(id)).length;
  return <section className="filter-group" aria-label={title}>
    <div>
      <h3>{title}</h3>
      <span>已选 {count} / {entries.length}</span>
      <button type="button" disabled={disabled || count === entries.length} onClick={() => onChange([])}>全部开启</button>
    </div>
    {children}
    <div className="filter-toggles">
      {entries.map(([id, label]) => (
        <label className="scanner-switch" key={id}>
          {label}
          <input type="checkbox" checked={!exclusions.includes(id)} disabled={disabled}
            onChange={(event) => onChange(event.target.checked
              ? exclusions.filter((key) => key !== id) : [...exclusions, id])} />
        </label>
      ))}
    </div>
  </section>;
}

type PolicyProps = {
  policy: RulePolicy;
  enabled: string[];
  busy: boolean;
  saving: boolean;
  onSave: (changes: Partial<RulePolicy>) => Promise<boolean>;
  onEdit: () => void;
  children: ReactNode;
};

const rulesPerPage = 5;

export function BusinessPolicyPanel({ policy, enabled, busy, saving, onSave, onEdit, children }: PolicyProps) {
  const [draft, setDraft] = useState<Partial<RulePolicy>>({});
  const [editing, setEditing] = useState<number | null>(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const [page, setPage] = useState(0);
  const [reading, setReading] = useState(false);
  const [importResult, setImportResult] = useState<{ error?: boolean; text: string } | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const disabled = busy || reading;
  const rules = draft.custom_business_rules ?? policy.custom_business_rules ?? [];
  const exclusions = draft.disabled_business_categories ?? policy.disabled_business_categories ?? [];
  const cleaned = cleanBusinessRules(rules);
  const changes: Partial<RulePolicy> = {};
  if (JSON.stringify(cleaned) !== JSON.stringify(policy.custom_business_rules ?? [])) changes.custom_business_rules = cleaned;
  const savedExclusions = policy.disabled_business_categories ?? [];
  if (exclusions.length !== savedExclusions.length || exclusions.some((id) => !savedExclusions.includes(id))) {
    changes.disabled_business_categories = exclusions;
  }
  const dirty = Object.keys(changes).length > 0;
  const problem = businessProblem(cleaned);
  const localOnly = exclusions.length === Object.keys(businessLabels).length;
  const search = businessKey(query.trim());
  const matches = rules.map((rule, index) => ({ rule, index })).filter(({ rule, index }) => {
    if (index === editing) return true; // Keep the editor visible when its own changes no longer match.
    if (filter !== "all" && filter !== (rule.enabled ? "enabled" : "disabled")) return false;
    return !search || [rule.name, ...rule.keywords].some((value) => businessKey(value).includes(search));
  });
  const pages = Math.max(1, Math.ceil(matches.length / rulesPerPage));
  const currentPage = Math.min(page, pages - 1);
  const first = currentPage * rulesPerPage;
  const visibleRules = matches.slice(first, first + rulesPerPage);

  function goToPage(next: number) {
    expand(null);
    setPage(next);
  }
  function showRule(index: number) {
    setQuery("");
    setFilter("all");
    setPage(Math.floor(index / rulesPerPage));
    expand(index);
  }

  function edit(change: Partial<RulePolicy>) {
    onEdit();
    setImportResult(null);
    setDraft({ ...draft, ...change });
  }
  function expand(index: number | null) {
    setEditing(index);
    setImportResult(null);
  }
  function reset() {
    setDraft({});
    expand(null);
  }
  function update(index: number, fields: Partial<CustomBusinessRule>) {
    edit({ custom_business_rules: rules.map((rule, i) => i === index ? { ...rule, ...fields } : rule) });
  }

  function importKeywords(index: number, file: File) {
    const fail = (text: string) => setImportResult({ error: true, text });
    if (!/\.(txt|csv)$/i.test(file.name)) return fail("请选择 TXT 或 CSV 文件。");
    if (file.size > 64 * 1024) return fail("文件不能超过 64 KB，请拆分后再导入。");
    setImportResult(null);
    setReading(true);
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const text = new TextDecoder("utf-8", { fatal: true }).decode(reader.result as ArrayBuffer);
        const { keywords, added, skipped } = mergeBusinessKeywords(cleaned[index].keywords, text, /\.csv$/i.test(file.name));
        if (added) update(index, { keywords });
        setImportResult({ text: `已追加 ${added} 个关键词，跳过 ${skipped} 个重复项。` });
      } catch (error) {
        fail(error instanceof TypeError ? "请使用 UTF-8 编码的文件。" : (error as Error).message);
      }
    };
    reader.onerror = () => fail("读取文件失败，请重新选择文件。");
    reader.onloadend = () => setReading(false);
    reader.readAsArrayBuffer(file);
  }

  return <>
    {!enabled.includes("business_sensitive") && <p className="rule-warning">聊天中的商务敏感识别已停用，附件仍按以下规则审核。</p>}
    <CategorySwitches title="内置商务类型" labels={businessLabels} exclusions={exclusions}
      disabled={disabled} onChange={(ids) => edit({ disabled_business_categories: ids })}>
      <p>审核模型只判断已开启的类型。高风险内容禁止发送，其他命中需用户确认。</p>
      {localOnly && <p className="rule-warning">已关闭所有内置类型，商务识别仅检查启用的自定义关键词。</p>}
    </CategorySwitches>
    <section className="filter-group business-rules" aria-label="自定义商务规则">
      <div>
        <h3>自定义商务规则</h3>
        <span>已启用 {rules.filter((rule) => rule.enabled).length} / {rules.length}</span>
        <button type="button" disabled={disabled || rules.length >= 30} onClick={() => {
          showRule(rules.length);
          edit({ custom_business_rules: [...rules, { name: "", keywords: [], enabled: true }] });
        }}>
          <Plus size={15} />新增规则
        </button>
      </div>
      <p>在本地匹配聊天和附件提取的文字，命中任一关键词即拦截。忽略大小写和全半角差异，最多 30 条规则。</p>
      {!rules.length && <p className="business-empty">暂无自定义规则。新增规则后，可手动填写关键词或导入 TXT、CSV 列表。</p>}
      {(rules.length > rulesPerPage || query || filter !== "all") && <div className="business-rule-tools">
        <label className="audit-search">
          <Search size={16} />
          <input type="search" aria-label="搜索规则名称或关键词" placeholder="搜索规则名称或关键词"
            value={query} disabled={disabled} onChange={(event) => { setQuery(event.target.value); goToPage(0); }} />
        </label>
        <select aria-label="规则状态" value={filter} disabled={disabled}
          onChange={(event) => { setFilter(event.target.value); goToPage(0); }}>
          <option value="all">全部状态</option>
          <option value="enabled">已启用</option>
          <option value="disabled">已停用</option>
        </select>
        <nav aria-label="自定义商务规则分页">
          <span aria-live="polite">共 {matches.length} 条</span>
          {pages > 1 && <>
            <button className="icon-btn" aria-label="上一页" type="button" disabled={disabled || !currentPage}
              onClick={() => goToPage(currentPage - 1)}><ChevronLeft size={16} /></button>
            <span aria-live="polite">{currentPage + 1} / {pages}</span>
            <button className="icon-btn" aria-label="下一页" type="button" disabled={disabled || currentPage === pages - 1}
              onClick={() => goToPage(currentPage + 1)}><ChevronRight size={16} /></button>
          </>}
        </nav>
      </div>}
      {!!rules.length && !matches.length && <p className="business-empty">没有符合条件的规则。
        <button type="button" disabled={disabled} onClick={() => { setQuery(""); setFilter("all"); goToPage(0); }}>清空筛选</button>
      </p>}
      {visibleRules.map(({ rule, index }) => {
        const title = rule.name.trim() || "新规则 " + (index + 1);
        const expanded = editing === index;
        return <fieldset key={index} disabled={disabled} className="business-rule">
          <legend className="visually-hidden">自定义商务规则 {index + 1}</legend>
          <div className="business-rule-row">
            <button type="button" className="business-rule-title" aria-expanded={expanded}
              aria-label={"编辑规则 " + title} onClick={() => expand(expanded ? null : index)}>
              <ChevronRight size={16} /><strong title={title}>{title}</strong><small>{cleaned[index].keywords.length} 个关键词</small>
            </button>
            <label className="scanner-switch">
              {rule.enabled ? "启用" : "停用"}
              <input type="checkbox" checked={rule.enabled} aria-label={"启用规则 " + title}
                onChange={(event) => update(index, { enabled: event.target.checked })} />
            </label>
            <button type="button" className="icon-btn danger" aria-label={"删除规则 " + title} onClick={() => {
              if (editing === index) expand(null);
              else if (editing !== null && editing > index) expand(editing - 1);
              edit({ custom_business_rules: rules.filter((_, i) => i !== index) });
            }}>
              <Trash2 size={16} />
            </button>
          </div>
          {expanded && <div className="business-rule-editor">
            <div>
              <label>规则名称
                <input autoFocus maxLength={40} placeholder="如 内部项目代号" value={rule.name}
                  onChange={(event) => update(index, { name: event.target.value })} />
              </label>
              <p>名称会显示在拦截提示和审计日志中，请勿填写机密。</p>
            </div>
            <div>
              <div className="keyword-heading">
                <label htmlFor="business-keywords">关键词（每行一个，最多 12 个）</label>
                <input type="file" ref={fileInput} hidden accept=".txt,.csv" aria-label="选择关键词文件"
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    event.target.value = "";
                    if (file) importKeywords(index, file);
                  }} />
                <button type="button" onClick={() => fileInput.current?.click()}>
                  <Upload size={14} />{reading ? "读取中…" : "导入关键词"}
                </button>
              </div>
              <textarea id="business-keywords" rows={4} value={rule.keywords.join("\n")} placeholder="如 星舟蓝图"
                onChange={(event) => update(index, { keywords: event.target.value.split("\n") })} />
              <p>每个词最多 64 字。可导入 UTF-8 的 TXT（每行一个）或无表头 CSV，自动追加并去重。</p>
              {importResult && <p className="status-line" role={importResult.error ? "alert" : "status"}>{importResult.text}</p>}
            </div>
            <button className="secondary-btn" type="button" onClick={() => expand(null)}>
              <Check size={14} />完成编辑
            </button>
          </div>}
        </fieldset>;
      })}
      {problem && <p className="rule-warning" role="alert">{problem.message}
        {editing !== problem.index && <button type="button" disabled={disabled} onClick={() => showRule(problem.index)}>定位规则</button>}
      </p>}
    </section>
    <div className="settings-actions">
      <button type="button" className="primary-btn" disabled={disabled || !dirty || !!problem} onClick={async () => {
        if (await onSave(changes)) reset();
      }}>{saving ? "保存中…" : "保存商务规则"}</button>
      {dirty && !saving && <button type="button" className="secondary-btn" disabled={disabled}
        onClick={() => { reset(); setQuery(""); setFilter("all"); setPage(0); onEdit(); }}>撤销修改</button>}
      {children}
      {!saving && <p>{dirty ? "规则尚未保存，保存后对所有用户生效。" : "规则对所有用户生效。聊天检测开关不影响附件原件审核，图片分类按图像识别配置执行。"}</p>}
    </div>
  </>;
}

export function RulePolicyPanel({ policy, enabled, busy, saving, onSave, onEdit, children }: PolicyProps) {
  const demo = useDemoAdmin();
  const [draft, setDraft] = useState<Partial<RulePolicy>>({});
  const current = { ...policy, ...draft };
  const changes: Partial<RulePolicy> = {};
  for (const key of ["disabled_pii_types", "disabled_topics"] as const) {
    if (current[key].length !== policy[key].length || current[key].some((id) => !policy[key].includes(id))) {
      changes[key] = current[key];
    }
  }
  if (current.prompt_injection_sensitivity !== policy.prompt_injection_sensitivity) {
    changes.prompt_injection_sensitivity = current.prompt_injection_sensitivity;
  }
  const dirty = Object.keys(changes).length > 0;

  function edit(change: Partial<RulePolicy>) {
    onEdit();
    setDraft({ ...draft, ...change });
  }

  return <section className="panel scanner-runtime-panel rule-policy" aria-labelledby="policy-heading">
    <div className="settings-heading">
      <SlidersHorizontal size={18} /><h2 id="policy-heading">文本过滤策略</h2>
      <button type="button" className="policy-default" disabled={busy}
        onClick={() => edit({ disabled_pii_types: [], disabled_topics: [], prompt_injection_sensitivity: "medium" })}>
        <RotateCcw size={14} />恢复默认
      </button>
    </div>
    <div className="injection-strength">
      <StrengthPicker label="提示词注入检测强度" value={current.prompt_injection_sensitivity} disabled={busy}
        onChange={(level) => edit({ prompt_injection_sensitivity: level })} />
      <div>
        <p>{injectionHelp[current.prompt_injection_sensitivity]}</p>
        {!enabled.includes("prompt_injection") && <p className="rule-warning">启用提示词注入规则后生效。</p>}
      </div>
    </div>
    <div className="policy-groups">
      <CategorySwitches title="个人信息过滤（PII）" labels={piiLabels} exclusions={current.disabled_pii_types}
        disabled={busy} onChange={(ids) => edit({ disabled_pii_types: ids })}>
        <p>适用于聊天文本中的个人信息和正则匹配。附件原件仍检查所有支持的类别。</p>
        {!enabled.includes("pii") && !enabled.includes("custom_regex") && <p className="rule-warning">个人信息和正则规则均已停用。</p>}
      </CategorySwitches>
      <CategorySwitches title="内容安全 · 违规主题" labels={topicLabels} exclusions={current.disabled_topics}
        disabled={busy} onChange={(ids) => edit({ disabled_topics: ids })}>
        <p>命中已选主题时拦截，关闭某个主题不影响其他规则。{topicScope()}</p>
        {!enabled.includes("ban_topics") && <p className="rule-warning">启用内容安全规则后生效。</p>}
      </CategorySwitches>
    </div>
    {!demo && <p>两种引擎均在本地运行。Microsoft 引擎支持 IP 地址，OpenAI 引擎支持私人网址和日期。身份证号由自定义正则或 OpenAI 引擎识别。</p>}
    {!!current.disabled_pii_types.length && <p className="rule-warning">已关闭的个人信息可能以原文发送给对话模型。密码、密钥和令牌仍按独立规则处理。</p>}
    {current.disabled_topics.length === Object.keys(topicLabels).length && <p className="rule-warning">已关闭全部违规主题，内容安全规则将不再拦截这些主题。</p>}
    <div className="settings-actions">
      <button type="button" className="primary-btn" disabled={busy || !dirty} onClick={async () => {
        if (await onSave(changes)) setDraft({});
      }}>{saving ? "保存中…" : "保存过滤策略"}</button>
      {dirty && !saving && <button type="button" className="secondary-btn" disabled={busy} onClick={() => {
        setDraft({});
        onEdit();
      }}>撤销修改</button>}
      {children}
    </div>
  </section>;
}
