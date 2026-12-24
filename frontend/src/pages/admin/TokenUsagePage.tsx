import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { CircleHelp, RefreshCw, Search } from "lucide-react";
import { apiFetch } from "../../api/client";
import type { TokenUsageMonitoring, TokenUsageUser } from "../../api/types";
import { formatDateTime } from "../../utils/format";
import { PageTitle } from "../../components/PageTitle";
import { useDemoAdmin } from "../../state/AuthContext";
import { platformName } from "./rulePlatforms";

const numberFormatter = new Intl.NumberFormat("en-US");

export function TokenUsagePage() {
  const demo = useDemoAdmin();
  const searchLabel = demo ? "搜索用户或提供商" : "搜索用户、提供商或模型";
  const [data, setData] = useState<TokenUsageMonitoring | null>(null);
  const [filter, setFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    loadUsage();
  }, []);

  async function loadUsage() {
    setLoading(true);
    setError("");
    try {
      setData(await apiFetch<TokenUsageMonitoring>("/api/console/token-usage"));
    } catch (exc) {
      setError(!demo && exc instanceof Error ? exc.message : "无法获取 Token 用量。");
    } finally {
      setLoading(false);
    }
  }

  const visibleUsers = useMemo(() => {
    const keyword = filter.trim().toLowerCase();
    if (!data || !keyword) {
      return data?.users || [];
    }
    return data.users.filter((user) => (
      user.username.toLowerCase().includes(keyword) ||
      user.primary_provider.toLowerCase().includes(keyword) ||
      (demo && platformName(user.primary_provider).toLowerCase().includes(keyword)) ||
      (!demo && user.primary_model.toLowerCase().includes(keyword))
    ));
  }, [data, filter, demo]);

  const title = (
    <PageTitle title="Token 用量" subtitle="根据扫描输入与已发送对话的回复估算用量，实际计费以提供商为准。">
      <button className="secondary-btn" onClick={loadUsage} disabled={loading}>
        <RefreshCw size={15} className={loading ? "spin" : ""} />{loading ? "刷新中…" : "刷新"}
      </button>
    </PageTitle>
  );
  const notice = error && <p className="error-text" role="alert">{error}</p>;
  if (!data) {
    return <>{title}{notice || <section className="panel muted" role="status">正在加载用量数据…</section>}</>;
  }

  const topUser = data.users[0];
  return (
    <>
      {title}
      <div className="token-usage-shell" aria-busy={loading}>
        {notice}
        <section className="token-summary-grid" aria-label="用量汇总">
          <TokenMetric label="Token 总量" value={data.total_tokens} detail={`${formatNumber(data.total_users)} 名用户 · ${formatNumber(data.total_requests)} 次请求`} />
          <TokenMetric label="输入 Token" value={data.input_tokens} detail={demo ? "提交检测的输入内容" : `备用分词器 ${data.encoding_name}`} />
          <TokenMetric label="输出 Token" value={data.output_tokens} detail="确认发送后的对话回复" />
          <TokenMetric label="达到阈值的请求" value={data.over_limit_events} detail={`单次输入 ≥ ${formatNumber(data.token_limit)} Token`} tone={data.over_limit_events ? "limit" : "normal"} />
        </section>
        <div className="token-main-grid">
          <section className="panel token-trend-panel">
            <div className="panel-title-row">
              <h2>近 14 天用量趋势</h2>
              <div className="chart-legend">
                <span><i style={{ backgroundColor: "var(--accent-ink)" }} />输入</span>
                <span><i style={{ backgroundColor: "var(--accent)" }} />输出</span>
              </div>
            </div>
            <TokenTrend data={data.trend} />
          </section>
          <section className="panel token-limit-panel">
            <h2>用量最高用户</h2>
            {topUser ? <UserLimitFocus user={topUser} tokenLimit={data.token_limit} /> :
              <p className="empty-state">暂无用量记录</p>}
          </section>
        </div>
        <section className="panel token-users">
          <div className="panel-title-row">
            <h2>用户用量明细</h2>
            <label className="token-search">
              <Search size={16} aria-hidden="true" />
              <input type="search" aria-label={searchLabel} placeholder={searchLabel} value={filter} onChange={(event) => setFilter(event.target.value)} />
            </label>
          </div>
          <div className="token-usage-table">
            <table aria-label="用户用量明细">
              <thead>
                <tr>
                  <th>{demo ? "用户 / 常用提供商" : "用户 / 常用模型"}</th>
                  <UsageHeading label="总量">
                    <strong>总量 = 累计输入 Token + 累计输出 Token</strong>
                    按该用户在统计范围内的所有扫描记录汇总。用量由网关本地估算，实际计费以提供商为准。
                  </UsageHeading>
                  <UsageHeading label="输入 / 输出">
                    <span><b>输入</b> 按每次扫描的原文估算，未保存原文时用脱敏文本。被拦截的请求也计入输入。</span>
                    <span><b>输出</b> 按确认发送后记录的原始回复估算，没有回复时计 0。</span>
                    <span>网关在本地分词，按用户分别累加输入和输出。分词库不可用时按字符数估算。</span>
                  </UsageHeading>
                  <th>请求数</th>
                  <UsageHeading label="最大单次输入 / 阈值">
                    <span>左侧是该用户单次请求中最多的输入 Token 数，右侧是单次输入的监控阈值。</span>
                    <span>每次输入达到或超过 {formatNumber(data.token_limit)} Token 就记为一次达限。输出不参与比较。</span>
                  </UsageHeading>
                  <th>输入风险</th>
                  <th>最近活动</th>
                </tr>
              </thead>
              <tbody>
                {visibleUsers.map((user) => (
                  <UserUsageRow key={user.username} user={user} tokenLimit={data.token_limit} demo={demo} />
                ))}
              </tbody>
            </table>
          </div>
          {!visibleUsers.length && <p className="empty-state">{filter ? "没有匹配的用户" : "暂无用量记录"}</p>}
        </section>
      </div>
    </>
  );
}

function UsageHeading({ label, children }: { label: string; children: ReactNode }) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const tooltip = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);

  useLayoutEffect(() => {
    if (!open) return;
    // The table scrolls horizontally. Keep the explanation outside its clipping area.
    const anchor = trigger.current!.getBoundingClientRect();
    const tip = tooltip.current!;
    const center = anchor.left + anchor.width / 2;
    const maxLeft = document.documentElement.clientWidth - tip.offsetWidth - 12;
    tip.style.left = Math.max(12, Math.min(center - tip.offsetWidth / 2, maxLeft)) + "px";
    tip.style.top = (anchor.top > tip.offsetHeight + 8 ? anchor.top - tip.offsetHeight : anchor.bottom) + "px";

    const close = () => setOpen(false);
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape") close(); };
    window.addEventListener("keydown", escape);
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("keydown", escape);
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [open]);

  return <th className="usage-heading" scope="col" onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}>
    <button type="button" ref={trigger} aria-describedby={open ? id : undefined}
      onFocus={() => setOpen(true)} onBlur={() => setOpen(false)} onClick={() => setOpen(true)}>
      {label}<CircleHelp size={14} aria-hidden="true" />
    </button>
    {open && createPortal(<div className="usage-tooltip" ref={tooltip} role="tooltip" id={id}>
      <div>{children}</div>
    </div>, document.body)}
  </th>;
}

function TokenMetric({ label, value, detail, tone = "normal" }: { label: string; value: number; detail: string; tone?: string }) {
  return (
    <article className={`token-metric ${tone}`}>
      <span>{label}</span>
      <strong>{formatNumber(value)}</strong>
      <small>{detail}</small>
    </article>
  );
}

function TokenTrend({ data }: { data: TokenUsageMonitoring["trend"] }) {
  if (!data.length) return <p className="empty-state">暂无用量记录</p>;
  const totals = data.map(point => point.total_tokens ?? point.input_tokens + point.output_tokens);
  const maxValue = Math.max(...totals, 1);
  return (
    <div className="token-trend-bars">
      {data.map((point, index) => {
        const summary = `${point.label} · 输入 ${formatNumber(point.input_tokens)} · 输出 ${formatNumber(point.output_tokens)} · 总量 ${formatNumber(totals[index])}`;
        return (
          <div className="token-trend-day" key={point.label} title={summary} role="img" aria-label={summary}>
            <div>
              <span style={{ height: `${point.input_tokens * 100 / maxValue}%` }} />
              <span style={{ height: `${point.output_tokens * 100 / maxValue}%` }} />
            </div>
            <small>{point.label}</small>
          </div>
        );
      })}
    </div>
  );
}

function UserLimitFocus({ user, tokenLimit }: { user: TokenUsageUser; tokenLimit: number }) {
  return (
    <div className={`token-focus-card ${user.risk_level}`}>
      <div>
        <strong>{user.username}</strong>
        <span className={`token-risk ${user.risk_level}`}>{riskLabel(user)}</span>
      </div>
      <div className="token-utilization">{user.utilization_percent}%</div>
      <div className="token-gauge">
        <span style={{ width: `${Math.min(100, user.utilization_percent)}%` }} />
      </div>
      <p>最大单次输入 {formatNumber(user.max_input_tokens)} / {formatNumber(tokenLimit)} Token</p>
      <p className="muted">{user.over_limit_events ? `有 ${user.over_limit_events} 次请求达到或超过阈值。 ` : "所有请求的输入量均低于当前阈值。"}</p>
    </div>
  );
}

function UserUsageRow({ user, tokenLimit, demo }: { user: TokenUsageUser; tokenLimit: number; demo: boolean }) {
  return (
    <tr>
      <td>
        <strong>{user.username}</strong>
        <small>{demo ? platformName(user.primary_provider) : `${user.primary_provider} / ${user.primary_model}`}</small>
      </td>
      <td>{formatNumber(user.total_tokens)}</td>
      <td>{formatNumber(user.input_tokens)} / {formatNumber(user.output_tokens)}</td>
      <td>{formatNumber(user.request_count)}</td>
      <td>{formatNumber(user.max_input_tokens)} / {formatNumber(tokenLimit)}</td>
      <td><span className={`token-risk ${user.risk_level}`}>{riskLabel(user)}</span></td>
      <td>{formatDateTime(user.latest_activity)}</td>
    </tr>
  );
}

function riskLabel(user: TokenUsageUser) {
  if (user.over_limit_events) return `${formatNumber(user.over_limit_events)} 次达限`;
  if (user.risk_level === "limit") return "接近阈值";
  return user.risk_level === "watch" ? "需关注" : "正常";
}

function formatNumber(value: number) {
  return numberFormatter.format(value);
}
