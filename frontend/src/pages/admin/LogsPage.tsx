import { useEffect, useMemo, useState } from "react";
import { RefreshCw, Search } from "lucide-react";
import { Link, useInRouterContext, useSearchParams } from "react-router-dom";
import { apiFetch } from "../../api/client";
import type { LogEntry } from "../../api/types";
import { formatDateTime } from "../../utils/format";
import { UserManagementLogs } from "./UserManagementLogs";
import { AttachmentLogs } from "./AttachmentLogs";
import { PageTitle } from "../../components/PageTitle";
import { useDemoAdmin } from "../../state/AuthContext";
import { piiPlatforms } from "./rulePlatforms";
import { detectionLabel } from "./ruleCoverage";

function loginMethodLabel(authSource: LogEntry["auth_source"]) {
  if (authSource === "local") return "账密登录";
  if (authSource === "microsoft") return "Microsoft SSO";
  return "登录方式未知";
}

type LogTab = "prompt" | "attachments" | "users";

export function LogsPage() {
  const [tab, setTab] = useState<LogTab>("prompt");
  return useInRouterContext() ? <RoutedLogs /> : <LogList tab={tab} setTab={setTab} />;
}

function RoutedLogs() {
  const [params, setParams] = useSearchParams();
  const selection = params.get("tab");
  const tab = selection === "users" || selection === "attachments" ? selection : "prompt";
  const sessionId = tab === "prompt" ? params.get("session_id") : null;
  const uploader = tab === "attachments" ? params.get("uploader")?.trim() : undefined;
  if (sessionId !== null && (!/^[1-9]\d*$/.test(sessionId) || !Number.isSafeInteger(Number(sessionId)))) {
    return <>
      <PageTitle title="审计日志"><Link className="secondary-btn" to="/admin/logs">返回全部日志</Link></PageTitle>
      <p role="alert" className="error-text">会话编号无效，请检查日志链接。</p>
    </>;
  }
  return <LogList key={sessionId} sessionId={sessionId} tab={tab} uploader={uploader}
    setTab={(next) => { if (next !== tab) setParams(next === "prompt" ? {} : { tab: next }); }} />;
}

function LogList({ sessionId, tab, setTab, uploader }: {
  sessionId?: string | null;
  uploader?: string;
  tab: LogTab;
  setTab: (next: LogTab) => void;
}) {
  const demo = useDemoAdmin();
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [keywordFilter, setKeywordFilter] = useState("");
  const [decisionFilter, setDecisionFilter] = useState<"" | LogEntry["decision"]>("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    if (tab !== "prompt") return;
    let active = true;
    setLoading(true);
    setError("");
    const query = new URLSearchParams();
    if (sessionId) query.set("session_id", sessionId);
    if (decisionFilter) query.set("decision", decisionFilter);
    apiFetch<LogEntry[]>(query.size ? `/api/logs?${query}` : "/api/logs").then((items) => {
      if (active) {
        setLogs(items);
      }
    }).catch((exc) => {
      if (active) setError(!demo && exc instanceof Error ? exc.message : "日志加载失败。");
    }).finally(() => { if (active) setLoading(false); });
    return () => {
      active = false;
    };
  }, [sessionId, decisionFilter, tab, refresh, demo]);

  const visibleLogs = useMemo(() => {
    const keyword = keywordFilter.trim().toLowerCase();
    if (!keyword) {
      return logs;
    }
    return logs.filter((log) => (
      (log.session_id != null && keyword === "#" + log.session_id) ||
      log.username.toLowerCase().includes(keyword) ||
      (log.display_name || "").toLowerCase().includes(keyword) ||
      loginMethodLabel(log.auth_source).toLowerCase().includes(keyword) ||
      log.sanitized_content.toLowerCase().includes(keyword) ||
      (log.detected_entity_types || []).some((type) => (
        type.toLowerCase().includes(keyword) || detectionLabel(type).toLowerCase().includes(keyword)
      ))
    ));
  }, [logs, keywordFilter]);

  const decisionLabels: Record<LogEntry["decision"], string> = {
    allowed: "放行",
    review: "需审查",
    blocked: "已拦截",
  };

  return (
    <>
      <PageTitle title="审计日志" subtitle={sessionId && tab === "prompt"
        ? `会话 #${sessionId}` : "查看对话、附件审核与用户管理记录"}>
        {sessionId && <Link className="secondary-btn" to="/admin/logs">返回全部日志</Link>}
      </PageTitle>
      <div className="log-tabs" role="group" aria-label="日志类别">
        <button aria-pressed={tab === "prompt"} onClick={() => setTab("prompt")}>Prompt 日志</button>
        <button aria-pressed={tab === "attachments"} onClick={() => setTab("attachments")}>附件审核日志</button>
        <button aria-pressed={tab === "users"} onClick={() => setTab("users")}>用户管理日志</button>
      </div>
      {tab === "attachments" ? <AttachmentLogs key={uploader} initialSearch={uploader} /> : tab === "users" ? <UserManagementLogs /> : <section className="panel admin-data-panel" aria-label="Prompt 日志">
        <div className="log-toolbar">
          <label className="audit-search">
            <Search size={16} aria-hidden="true" />
            <input
              type="search"
              aria-label="搜索 Prompt 日志"
              placeholder="用户、内容、类型或 #会话编号"
              title="按用户、脱敏内容、命中类型或 #会话编号过滤"
              value={keywordFilter}
              onChange={(event) => setKeywordFilter(event.target.value)}
            />
          </label>
          <select
            aria-label="按处理结果筛选"
            value={decisionFilter}
            onChange={(event) => setDecisionFilter(event.target.value as "" | LogEntry["decision"])}
          >
            <option value="">全部处理结果</option>
            <option value="allowed">放行</option>
            <option value="review">需审查</option>
            <option value="blocked">已拦截</option>
          </select>
          <button className="secondary-btn" onClick={() => setRefresh((value) => value + 1)} disabled={loading}>
            <RefreshCw size={15} /> 刷新
          </button>
        </div>
        {loading ? <p role="status" className="empty-copy">正在加载日志…</p> : error ? <p role="alert" className="empty-copy">{error}</p> : <>
          <div className="audit-table-scroll">
            <table className="audit-table prompt-table">
              <thead><tr><th>用户</th><th>对话内容（脱敏）</th><th>处理结果</th><th>命中类型</th><th>时间</th></tr></thead>
              <tbody>{visibleLogs.map((log) => (
                <tr className="log-row" key={log.id}>
                  <td className="log-user" title={log.username}>
                    <strong>{log.display_name?.trim() || log.username}</strong>
                    <small className="log-auth-source">{loginMethodLabel(log.auth_source)}</small>
                  </td>
                  <td><div className="prompt-content">{log.sanitized_content}</div></td>
                  <td><span className={`audit-result ${log.decision}`}>{decisionLabels[log.decision]}</span></td>
                  <td title={log.detected_entity_types?.join("、") || undefined}>
                    {(log.detected_entity_types || []).map(detectionLabel).join("、") || "—"}
                    {log.pii_engine && <small>{demo
                      ? (log.pii_engine === "presidio" || log.pii_engine === "privacy_filter" ? piiPlatforms[log.pii_engine] : "PII")
                      : log.pii_engine}</small>}
                  </td>
                  <td>{formatDateTime(log.created_at)}
                    {log.session_id != null && !sessionId && <small>
                      <a href={"/admin/logs?session_id=" + log.session_id}>会话 #{log.session_id}</a>
                    </small>}
                  </td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          {!visibleLogs.length && <p className="empty-copy">没有符合当前筛选条件的日志。</p>}
        </>}
      </section>}
    </>
  );
}
