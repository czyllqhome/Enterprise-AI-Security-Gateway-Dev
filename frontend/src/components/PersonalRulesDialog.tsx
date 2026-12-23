import { useEffect, useId, useRef, useState } from "react";
import { ChevronDown, Plus, SlidersHorizontal, Trash2, X } from "lucide-react";
import { apiFetch } from "../api/client";
import type { CustomBusinessRule } from "../api/types";
import { businessProblem, cleanBusinessRules } from "../utils/businessRules";

const endpoint = "/api/chat/business-rules";
const maxRules = 10;
const maxName = 37;

export function PersonalRulesDialog({ hasAttachment, onClose, onSaved }: {
  hasAttachment: boolean;
  onClose: () => void;
  onSaved: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const started = useRef(false);
  const heading = useId();
  const [saved, setSaved] = useState<CustomBusinessRule[] | null>(null);
  const [rules, setRules] = useState<CustomBusinessRule[]>([]);
  const [editing, setEditing] = useState(-1);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const clean = cleanBusinessRules(rules);
  const problem = businessProblem(clean, maxName)?.message;
  const dirty = saved && JSON.stringify(clean) !== JSON.stringify(saved);

  async function load() {
    setError("");
    try {
      const data = await apiFetch<{ rules: CustomBusinessRule[] }>(endpoint);
      const initial = cleanBusinessRules(data.rules);
      setSaved(initial);
      setRules(initial);
    } catch {
      setError("无法加载个人规则，请重试。");
    }
  }

  useEffect(() => {
    const dialog = ref.current!;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.open = true;
    if (!started.current) {
      started.current = true;
      void load();
    }
    return () => dialog.close?.();
  }, []);

  function change(items: CustomBusinessRule[]) {
    setError("");
    setRules(items);
  }

  function update(index: number, fields: Partial<CustomBusinessRule>) {
    change(rules.map((item, i) => i === index ? { ...item, ...fields } : item));
  }

  async function save() {
    if (!dirty || problem || saving) return;
    setError("");
    setSaving(true);
    try {
      await apiFetch(endpoint, { method: "PUT", body: JSON.stringify({ rules: clean }) });
      onSaved();
    } catch {
      setError("保存失败。请检查规则名称和关键词后重试。");
    } finally {
      setSaving(false);
    }
  }

  return <dialog ref={ref} className="action-dialog personal-rules" aria-labelledby={heading}
    onCancel={event => { event.preventDefault(); if (!saving) onClose(); }}>
    <header>
      <h2 id={heading}><SlidersHorizontal size={18} />个人规则</h2>
      <button type="button" className="icon-btn" aria-label="关闭个人规则" disabled={saving} onClick={onClose}><X size={18} /></button>
    </header>
    <div className="personal-rules-body">
      <p>为自己的对话和附件添加商务敏感词，命中任一关键词即拦截。关闭个人规则不会影响企业策略。</p>
      {hasAttachment && <p className="rules-change-notice">修改后，草稿中的附件需要重新审核或重新上传。</p>}
      {!saved && !error && <p role="status">正在加载个人规则…</p>}
      {!saved && error && <button type="button" className="secondary-btn" onClick={load}>重新加载</button>}
      {saved && <>
        <div className="personal-rules-tools">
          <span>已启用 {rules.filter(rule => rule.enabled).length} 条 · 共 {rules.length} / {maxRules} 条</span>
          <button type="button" disabled={saving || rules.length >= maxRules} onClick={() => {
            setEditing(rules.length);
            change([...rules, { name: "", keywords: [], enabled: true }]);
          }}><Plus size={15} />新增规则</button>
        </div>
        {!rules.length && <p className="personal-rules-empty">还没有个人规则。可添加内部项目代号或未发布的产品名称。</p>}
        {rules.map((rule, index) => {
          const title = rule.name || "新规则 " + (index + 1);
          return <fieldset className="personal-rule" key={index} disabled={saving}>
            <legend className="visually-hidden">个人规则 {index + 1}</legend>
            <div>
              <button type="button" className="personal-rule-edit" aria-expanded={editing === index}
                aria-label={"编辑规则 " + title} onClick={() => setEditing(editing === index ? -1 : index)}>
                <ChevronDown size={15} /><strong>{title}</strong><small>{clean[index].keywords.length} 个词</small>
              </button>
              <label>
                <input type="checkbox" aria-label={"启用规则 " + title} checked={rule.enabled}
                  onChange={event => update(index, { enabled: event.target.checked })} />启用
              </label>
              <button type="button" className="icon-btn danger" aria-label={"删除规则 " + title} onClick={() => {
                change(rules.filter((_, i) => i !== index));
                setEditing(editing === index ? -1 : editing > index ? editing - 1 : editing);
              }}><Trash2 size={15} /></button>
            </div>
            {editing === index && <>
              <label>规则名称
                <input aria-label="规则名称" maxLength={maxName} autoFocus value={rule.name} placeholder="如 内部项目代号"
                  onChange={event => update(index, { name: event.target.value })} />
                <small>名称会显示在拦截提示和审计日志中，请勿填入机密。</small>
              </label>
              <label>关键词
                <textarea aria-label="关键词" rows={3} value={rule.keywords.join("\n")} placeholder="每行一个关键词"
                  onChange={event => update(index, { keywords: event.target.value.split("\n") })} />
                <small>每条规则最多 12 个词，每个词最多 64 字，匹配时忽略大小写和全半角差异。</small>
              </label>
            </>}
          </fieldset>;
        })}
      </>}
    </div>
    <footer>
      {(problem || error) && <p role="alert">{problem || error}</p>}
      <button type="button" className="secondary-btn" disabled={saving} onClick={onClose}>取消</button>
      <button type="button" className="primary-btn" onClick={save}
        disabled={!dirty || !!problem || saving}>{saving ? "保存中…" : "保存个人规则"}</button>
    </footer>
  </dialog>;
}
