import { useEffect, useState } from "react";
import { apiFetch } from "../../api/client";

const pageSize = 20;
type Page<T> = { items: T[]; total: number };
type Options = {
  initialSearch?: string;
  params?: Record<string, string | null | undefined>;
  errorMessage?: string;
};

export function useAdminPage<T>(path: string, { initialSearch = "", params, errorMessage }: Options = {}) {
  const [page, setPage] = useState<Page<T>>({ items: [], total: 0 });
  const [search, setSearch] = useState(initialSearch);
  const [keyword, setKeyword] = useState(initialSearch.trim());
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [offset, setOffset] = useState(0);
  const [version, setVersion] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    if (search.trim() === keyword) return;
    const timer = window.setTimeout(() => { setKeyword(search.trim()); setOffset(0); }, 250);
    return () => window.clearTimeout(timer);
  }, [search, keyword]);

  const query = new URLSearchParams({ limit: String(pageSize), offset: String(offset) });
  const searchFilters: Record<string, string> = { keyword };
  for (const [key, value] of Object.entries({ ...params, ...filters })) {
    if (!value || key === "limit" || key === "offset") continue;
    if (!keyword) query.set(key, value);
    else if (key !== "paged") searchFilters[key] = value;
  }
  // Search text may contain personal information. Keep it out of proxy and server access URLs.
  const url = path + (keyword ? "/search?" : "?") + query;
  const body = keyword ? JSON.stringify(searchFilters) : undefined;

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    const request = body ? apiFetch<Page<T>>(url, { method: "POST", body }) : apiFetch<Page<T> | T[]>(url);
    request.then((response) => {
      if (!active) return;
      // Older Prompt and user APIs returned a bare array.
      const data = Array.isArray(response) ? { items: response, total: response.length } : response;
      if (offset && offset >= data.total) {
        // A deletion or a refresh can remove the final page.
        setOffset(Math.max(0, Math.ceil(data.total / pageSize) - 1) * pageSize);
        return;
      }
      setPage(data);
      setLoading(false);
    }).catch((exc) => {
      if (!active) return;
      setError(errorMessage || (exc instanceof Error ? exc.message : "加载失败，请重试。"));
      setLoading(false);
    });
    return () => { active = false; };
  }, [url, body, offset, version, errorMessage]);

  function setFilter(key: string, value: string) {
    setFilters((previous) => ({ ...previous, [key]: value }));
    setKeyword(search.trim());
    setOffset(0);
  }

  return {
    page, loading, error, search, setSearch, filters, setFilter,
    refresh: () => { setLoading(true); setVersion((value) => value + 1); },
    pager: { offset, setOffset, total: page.total, disabled: loading || Boolean(error) || search.trim() !== keyword },
  };
}

export function AdminPagination({ offset, setOffset, total, disabled }: {
  offset: number; setOffset: (offset: number) => void; total: number; disabled: boolean;
}) {
  return <nav className="audit-pagination" aria-label="列表分页">
    <button className="secondary-btn" disabled={disabled || offset === 0}
      onClick={() => setOffset(offset - pageSize)}>上一页</button>
    <span aria-live="polite">第 {Math.floor(offset / pageSize) + 1} 页 · 共 {total} 条</span>
    <button className="secondary-btn" disabled={disabled || offset + pageSize >= total}
      onClick={() => setOffset(offset + pageSize)}>下一页</button>
  </nav>;
}

export function AuthSourceFilter({ value, onChange }: { value?: string; onChange: (value: string) => void }) {
  return <select aria-label="按登录方式筛选" value={value || ""} onChange={(event) => onChange(event.target.value)}>
    <option value="">全部登录方式</option>
    <option value="microsoft">Microsoft SSO 登录</option>
    <option value="local">账号密码登录</option>
  </select>;
}
