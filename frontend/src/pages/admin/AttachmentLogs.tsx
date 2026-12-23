import { RefreshCw, Search } from "lucide-react";
import { AdminPagination, AuthSourceFilter, useAdminPage } from "./AdminPagination";
import { categoryLabel, entityLabels } from "../../components/SendReview";
import { formatDateTime } from "../../utils/format";
import { imageCategoryLabels } from "../../utils/imageRecognition";
import { detectionLabel } from "./ruleCoverage";

const decisions = {
  allow: { label: "已通过", style: "allowed" },
  needs_confirmation: { label: "需确认", style: "review" },
  block: { label: "已拦截", style: "blocked" },
  unknown: { label: "无结论", style: "pending" },
};
const statuses: Record<string, string> = {
  uploaded: "已上传", queued: "排队中", processing: "审核中", completed: "已完成", failed: "审核失败", deleted: "已移除",
};
type AttachmentLog = {
  id: number;
  extension: string;
  uploaded_by: string;
  display_name: string | null;
  created_at: string;
  status: string;
  decision: keyof typeof decisions;
  duration_ms: number | null;
  findings: { type: string; location: string }[];
};

function findingName(type: string) {
  if (type.startsWith("image:")) {
    return "图像 · " + (imageCategoryLabels[type.slice(6) as keyof typeof imageCategoryLabels] || type.slice(6));
  }
  if (type.startsWith("safety:")) return categoryLabel(type);
  if (/^[A-Z]/.test(type)) return entityLabels[type] || type;
  return detectionLabel("BUSINESS_SENSITIVE:" + type);
}

function FindingList({ items }: { items: AttachmentLog["findings"] }) {
  if (!items.length) return <>—</>;
  const entries = items.map(({ type, location }) => (
    <div key={type} title={type}>{findingName(type)}{location && <small>{location}</small>}</div>
  ));
  return <div className="log-findings">
    {entries.slice(0, 2)}
    {entries.length > 2 && <details><summary>其他 {entries.length - 2} 类</summary>{entries.slice(2)}</details>}
  </div>;
}

function duration(ms: number | null) {
  if (ms === null) return "—";
  return ms < 1000 ? Math.round(ms) + " ms" : (ms / 1000).toFixed(2) + " 秒";
}

export function AttachmentLogs({ initialSearch = "" }: { initialSearch?: string }) {
  const { page, search, setSearch, filters, setFilter, loading, error, refresh, pager } = useAdminPage<AttachmentLog>(
    "/api/logs/attachments", { initialSearch, errorMessage: "附件审核日志加载失败，请刷新重试。" },
  );

  return <section className="panel admin-data-panel" aria-label="附件审核日志">
    <div className="log-toolbar">
      <label className="audit-search">
        <Search size={16} aria-hidden="true" />
        <input type="search" aria-label="搜索附件审核日志" placeholder="按上传用户或 #附件编号搜索" maxLength={128}
          value={search} onChange={(event) => setSearch(event.target.value)} />
      </label>
      <select aria-label="按审核结果筛选" value={filters.decision || ""}
        onChange={(event) => setFilter("decision", event.target.value)}>
        <option value="">全部审核结果</option>
        {Object.entries(decisions).map(([key, item]) => <option key={key} value={key}>{item.label}</option>)}
      </select>
      <AuthSourceFilter value={filters.auth_source} onChange={(value) => setFilter("auth_source", value)} />
      <button className="secondary-btn" onClick={refresh} disabled={loading}>
        <RefreshCw size={15} /> 刷新
      </button>
    </div>
    <p className="log-attachment-note">每份附件显示最近一次审核结果。为保护隐私，仅显示附件编号和格式。审核通过不代表原件已发送。</p>
    {loading ? <p role="status" className="empty-copy">正在加载日志…</p> : error
      ? <p role="alert" className="empty-copy">{error}</p> : <>
        <div className="audit-table-scroll"><table className="audit-table attachment-table">
          <thead><tr>{["附件", "上传用户", "审核结果", "命中类型与位置", "审核耗时", "上传时间"].map(label =>
            <th key={label} scope="col">{label}</th>)}</tr></thead>
          <tbody>{page.items.map(item => (
            <tr key={item.id}>
              <td><strong>附件 #{item.id}</strong><small>{item.extension.replace(/^\./, "").toUpperCase() || "—"}</small></td>
              <td title={item.uploaded_by}>{item.display_name?.trim() || item.uploaded_by}</td>
              <td>
                <span className={"audit-result " + decisions[item.decision].style}>{decisions[item.decision].label}</span>
                <small>{statuses[item.status] ?? "状态未知"}</small>
              </td>
              <td><FindingList items={item.findings} /></td>
              <td>{duration(item.duration_ms)}</td>
              <td>{formatDateTime(item.created_at)}</td>
            </tr>
          ))}</tbody>
        </table></div>
        {!page.items.length && <p className="empty-copy">没有符合当前筛选条件的附件。</p>}
      </>}
    <AdminPagination {...pager} />
  </section>;
}
