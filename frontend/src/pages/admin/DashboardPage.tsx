import { useEffect, useRef, useState } from "react";
import { BriefcaseBusiness, ChevronDown, ChevronRight, Circle, CodeXml, Fingerprint, Regex, ShieldAlert, ShieldCheck, X } from "lucide-react";
import { PageTitle } from "../../components/PageTitle";
import { apiFetch } from "../../api/client";
import type { ConsoleScannersResponse } from "../../api/types";
import { useDemoAdmin } from "../../state/AuthContext";
import { formatDateTime } from "../../utils/format";
import { governanceRules, type GovernanceRule } from "./ruleCoverage";

type RequestWindowKey = "1h" | "6h" | "24h" | "7d" | "1m" | "3m" | "6m" | "1y";

type DashboardData = {
  total_requests: number;
  blocked_requests: number;
  review_required_requests: number;
  pii_requests: number;
  business_sensitive_requests: number;
  confirmed_sensitive_sends: number;
  active_users: number;
  trend: {
    label: string;
    total: number;
    blocked: number;
    needs_review: number;
  }[];
  request_windows: {
    key: RequestWindowKey;
    label: string;
    total: number;
    blocked: number;
    needs_review: number;
    risk_count: number;
    requests_per_minute: number;
    sparkline: number[];
  }[];
  use_cases: {
    key: string;
    title: string;
    description: string;
    total: number;
    blocked: number;
    review_needed: number;
  }[];
  top_risk_users: {
    username: string;
    total_events: number;
    blocked_events: number;
    review_events: number;
    file_uploads: number;
    latest_activity: string | null;
  }[];
  incidents: {
    channel: "chat" | "file" | "audit";
    severity: "high" | "medium" | "low";
    title: string;
    summary: string;
    actor: string;
    status: string;
    created_at: string | null;
  }[];
  governance: {
    active_scanners: number;
    total_scanners: number;
    configured_providers: number;
    audit_logs: number;
    uploaded_files: number;
    high_risk_files: number;
  };
  intervention_types: {
    key: string;
    label: string;
    count: number;
    description: string;
  }[];
  intervention_trend: {
    key: string;
    label: string;
    points: number[];
  }[];
};

type Insight = {
  title: string;
  focus: string;
  summary: string;
  relatedCount: number;
  details: string[];
};

const riskColors: Record<string, string> = {
  prompt_injection: "#c94b4b",
  pii_or_secret: "var(--accent-ink)",
  business_sensitive: "#d58b30",
  source_code: "#248759",
  restricted_topic: "#1a939c",
  document_risk: "#7964ba",
  manual_rejection: "#bf648b",
  other: "#867f77",
};

const categories: Record<string, [string, string]> = {
  prompt_injection: ["提示注入", "尝试越狱、绕过系统策略或注入指令。"],
  pii_or_secret: ["个人信息与凭据", "涉及个人信息、登录凭据、API 密钥或访问令牌。"],
  business_sensitive: ["商务敏感", "涉及合同、价格、投标、产品规格或客户资料。"],
  source_code: ["源代码", "涉及代码片段或内部实现细节。"],
  restricted_topic: ["内容安全", "命中已配置的违规主题。"],
  document_risk: ["文件风险", "被安全策略拦截、需要复核或审核失败的文件。"],
  manual_rejection: ["人工拒绝", "在审阅环节被拒绝的请求。"],
  other: ["其他", "未归入上述类别的安全事件。"],
};

const useCaseTitles: Record<string, string> = {
  sales_ops: "销售与合同", hr_ops: "人力与招聘", engineering: "研发与代码",
  privacy_ops: "客户与个人信息", document_review: "文件审核",
};

const windowLabels: Record<RequestWindowKey, string> = {
  "1h": "1 小时", "6h": "6 小时", "24h": "24 小时", "7d": "7 天",
  "1m": "30 天", "3m": "90 天", "6m": "180 天", "1y": "1 年",
};

type ShowInsight = (insight: Insight | GovernanceRule, pin?: boolean) => void;
type InsightEvents = { onInsight: ShowInsight; onLeave: () => void };

type RiskCategoryDatum = {
  key: string;
  label: string;
  value: number;
  count: number;
  description: string;
};

export function DashboardPage() {
  const demo = useDemoAdmin();
  const [dashboard, setDashboard] = useState<DashboardData | null>(null);
  const [scanners, setScanners] = useState<GovernanceRule[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selectedWindow, setSelectedWindow] = useState<RequestWindowKey>("24h");
  const [insight, setInsight] = useState<Insight | GovernanceRule | null>(null);
  const hideTimer = useRef<number | null>(null);
  const pinned = useRef(false);

  function closeInsight() {
    pinned.current = false;
    setInsight(null);
  }

  useEffect(() => {
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") closeInsight();
    };
    window.addEventListener("keydown", escape);
    return () => {
      window.removeEventListener("keydown", escape);
      if (hideTimer.current) window.clearTimeout(hideTimer.current);
    };
  }, []);

  useEffect(() => {
    let alive = true;
    Promise.all([
      apiFetch<DashboardData>("/api/console/dashboard"),
      apiFetch<ConsoleScannersResponse>("/api/console/scanners"),
    ])
      .then(([dashboardData, scannerData]) => {
        if (!alive) {
          return;
        }
        setDashboard(normalizeDashboardData(dashboardData));
        setScanners(governanceRules(scannerData, demo));
        setLoadError(null);
      })
      .catch((error: unknown) => {
        if (!alive) {
          return;
        }
        setLoadError(!demo && error instanceof Error ? error.message : "无法加载 AI 治理数据。");
      });
    return () => {
      alive = false;
    };
  }, [demo]);

  if (!dashboard) {
    return (
      <>
        <PageTitle title="AI 治理总览" />
        {loadError ? <p className="error-text" role="alert">{loadError}</p> :
          <div className="panel muted" role="status">正在加载治理数据…</div>}
      </>
    );
  }

  const selectedPosture = dashboard.request_windows.find((item) => item.key === selectedWindow) ?? dashboard.request_windows[0];

  const showInsight: ShowInsight = (nextInsight, pin = false) => {
    if (pinned.current && !pin && !("coverage" in nextInsight)) return;
    if (pin && pinned.current && nextInsight === insight) {
      closeInsight();
      return;
    }
    pinned.current = pin;
    if (hideTimer.current) {
      window.clearTimeout(hideTimer.current);
    }
    setInsight(nextInsight);
  };

  const scheduleHide = () => {
    if (pinned.current) return;
    if (hideTimer.current) {
      window.clearTimeout(hideTimer.current);
    }
    hideTimer.current = window.setTimeout(() => setInsight(null), 220);
  };

  const holdPanel = () => {
    if (hideTimer.current) {
      window.clearTimeout(hideTimer.current);
    }
  };

  const events = { onInsight: showInsight, onLeave: scheduleHide };
  const activeRule = insight && "coverage" in insight ? insight : null;
  return (
    <>
      <PageTitle title="AI 治理总览" subtitle="了解企业 AI 使用情况、风险趋势与安全策略覆盖范围" />
      <div className="admin-dashboard">
        <ScannerStatusGrid scanners={scanners} selected={activeRule} onEnter={holdPanel} onClose={closeInsight} {...events} />
        <RiskPosturePanel
          selected={selectedPosture}
          windows={dashboard.request_windows}
          onSelect={(key) => {
            pinned.current = false;
            setSelectedWindow(key);
          }}
          {...events}
        />
        <MetricGrid data={dashboard} {...events} />
        <section className="dashboard-primary-grid">
          <div className="dashboard-stack">
            <DailySecurityTrend data={dashboard} {...events} />
            <DailyRiskCards data={dashboard} {...events} />
          </div>
          <RiskIntelligencePanel data={dashboard} {...events} />
        </section>
        <section className="dashboard-secondary-grid">
          <UseCaseGrid data={dashboard.use_cases} {...events} />
          <RiskUserList users={dashboard.top_risk_users} {...events} />
        </section>
        <section className="dashboard-secondary-grid">
          <WeeklyTrend data={dashboard} {...events} />
          <GovernanceList data={dashboard} {...events} />
        </section>
        <section className="dashboard-secondary-grid">
          <ManagementActions data={dashboard} {...events} />
          <IncidentFeed incidents={dashboard.incidents} {...events} />
        </section>
        <InsightDetailPanel insight={insight && "coverage" in insight ? null : insight} onEnter={holdPanel} onLeave={scheduleHide} onClose={closeInsight} />
      </div>
    </>
  );
}

const ruleIcons = {
  bancode: CodeXml, prompt_injection: ShieldAlert, ban_topics: ShieldCheck,
  pii: Fingerprint, business_sensitive: BriefcaseBusiness, custom_regex: Regex,
};

function ScannerStatusGrid({ scanners, selected, onInsight, onEnter, onLeave, onClose }: {
  scanners: GovernanceRule[];
  selected: GovernanceRule | null;
  onEnter: () => void;
  onClose: () => void;
} & InsightEvents) {
  const container = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!selected) return;
    function dismiss(event: PointerEvent) {
      if (!container.current?.contains(event.target as Node)) onClose();
    }
    document.addEventListener("pointerdown", dismiss);
    return () => document.removeEventListener("pointerdown", dismiss);
  }, [selected, onClose]);

  return (
    <section className="rule-overview" ref={container} aria-label="检测规则运行状态"
      onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) onLeave(); }}>
      <div className="scanner-status-grid">
        {scanners.map((scanner) => {
          const status = getScannerStatus(scanner);
          const Icon = ruleIcons[scanner.id as keyof typeof ruleIcons];
          const open = selected?.id === scanner.id;
          return (
            <button
              type="button"
              key={scanner.id}
              className={`scanner-status-card ${status.toLowerCase()}`}
              aria-expanded={open}
              aria-controls={open ? "rule-coverage" : undefined}
              aria-describedby={open ? "rule-coverage-content" : undefined}
              onClick={() => onInsight(scanner, true)}
              onMouseEnter={() => { if (open) onEnter(); else onInsight(scanner); }}
              onFocus={() => { if (!open) onInsight(scanner); }}
              onMouseLeave={onLeave}
            >
              <span className="rule-icon"><Icon size={18} /><ChevronDown size={14} /></span>
              <span>{scanner.name}{scanner.engine && <span className="visually-hidden"> {scanner.engine}</span>}</span>
              <strong><Circle size={6} fill="currentColor" />{scannerLabels[status]}
                {status === "Active" && scanner.id === "ban_topics" && <span>· {scanner.coverage.items.length} 类主题</span>}
              </strong>
            </button>
          );
        })}
      </div>
      {selected && <aside id="rule-coverage" className="rule-coverage" aria-label={selected.name + "识别范围"}
        onMouseEnter={onEnter} onMouseLeave={onLeave} onFocus={onEnter}>
        <div className="rule-coverage-intro">
          <h2>{selected.name}</h2>
          {selected.engine && <p>{selected.engine} · 本地识别</p>}
          <p>{selected.coverage.summary}</p>
          <div className="rule-availability">
            <span>{selected.enabled ? "已启用" : "未启用"}</span>
            <span>{selected.available ? "服务可用" : "服务不可用"}</span>
          </div>
          {selected.detail && <details><summary>运行详情</summary><p>{selected.detail}</p></details>}
        </div>
        <div id="rule-coverage-content">
          <h3>{selected.coverage.scope}</h3>
          {selected.coverage.items.length > 0
            ? <ul>{selected.coverage.items.map((label) => <li key={label}>{label}</li>)}</ul>
            : <p>当前未选择任何类别。</p>}
          {!!selected.coverage.excluded?.length && <p className="excluded-categories">已关闭 · {selected.coverage.excluded.join("、")}</p>}
          {!selected.active && <p className="rule-warning">此规则当前未运行，以上为配置范围。</p>}
        </div>
        <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭详情"><X size={16} /></button>
      </aside>}
    </section>
  );
}

function RiskPosturePanel({
  selected,
  windows,
  onSelect,
  onInsight,
  onLeave,
}: {
  selected: DashboardData["request_windows"][number];
  windows: DashboardData["request_windows"];
  onSelect: (key: RequestWindowKey) => void;
} & InsightEvents) {
  const posture = getRiskPosture(selected);
  return (
    <section className={`risk-posture-panel ${posture.className}`}>
      <div className="panel-title-row">
        <h2>请求监测</h2>
        <div className="posture-tabs" role="group" aria-label="请求监测时段">
          {windows.map((windowItem) => (
            <button
              key={windowItem.key}
              aria-pressed={windowItem.key === selected.key}
              onClick={() => {
                onSelect(windowItem.key);
                onInsight(windowInsight(windowItem));
              }}
              onMouseLeave={onLeave}
            >
              {windowLabels[windowItem.key]}
            </button>
          ))}
        </div>
      </div>
      <button
        className="posture-summary"
        onClick={() => onInsight(windowInsight(selected), true)}
        onMouseEnter={() => onInsight(windowInsight(selected))}
        onMouseLeave={onLeave}
      >
        <span>请求量<strong>{formatNumber(selected.total)}</strong></span>
        <span>每分钟请求<strong>{selected.requests_per_minute}</strong></span>
        <span>风险请求<strong>{formatNumber(selected.risk_count)}<small>{posture.label}</small></strong></span>
        <MiniSparkline points={selected.sparkline} color="var(--accent)" width={220} height={54} />
      </button>
    </section>
  );
}

function MetricGrid({ data, onInsight, onLeave }: { data: DashboardData } & InsightEvents) {
  const metrics = [
    { label: "请求总量", value: data.total_requests, help: "网关扫描的请求总数。" },
    { label: "已拦截", value: data.blocked_requests, help: "包含安全策略拦截和人工拒绝的请求。" },
    { label: "待确认", value: data.review_required_requests, help: "等待用户确认后才能发送的请求。" },
    { label: "个人信息", value: data.pii_requests, help: "检测到个人信息或敏感数据的请求。" },
    { label: "商务敏感", value: data.business_sensitive_requests, help: "命中商务敏感内容的请求。" },
    { label: "确认发送", value: data.confirmed_sensitive_sends, help: "用户完成确认后已发送的请求。" },
    { label: "活跃用户", value: data.active_users, help: "有聊天或文件上传记录的用户，按账号去重。" },
    { label: "高风险文件", value: data.governance.high_risk_files, help: "上传文件中风险等级为高的文件数量。" },
  ];

  return (
    <section className="dashboard-metric-grid" aria-label="累计数据">
      {metrics.map((metric) => (
        <MetricCard
          key={metric.label}
          metric={metric}
          onInsight={onInsight}
          onLeave={onLeave}
        />
      ))}
    </section>
  );
}

function MetricCard({
  metric,
  onInsight,
  onLeave,
}: {
  metric: { label: string; value: number; help: string };
} & InsightEvents) {
  const insight = {
    title: metric.label,
    focus: "累计数据",
    summary: metric.help,
    relatedCount: metric.value,
    details: ["统计范围为后端返回的全部记录，不随请求监测时段变化。"],
  };
  return (
    <button className="dashboard-metric-card" onClick={() => onInsight(insight, true)} onMouseEnter={() => onInsight(insight)} onMouseLeave={onLeave}>
      <span>{metric.label}</span>
      <strong>{formatNumber(metric.value)}</strong>
    </button>
  );
}

function RiskIntelligencePanel({ data, onInsight, onLeave }: { data: DashboardData } & InsightEvents) {
  const riskCategoryData = buildRiskCategoryData(data);
  return (
    <section className="risk-intelligence-panel">
      <div className="panel-title-row"><h2>风险分布</h2></div>
      <div className="risk-intelligence-grid">
        <div className="risk-mix">
          <DonutChart data={riskCategoryData} onInsight={onInsight} onLeave={onLeave} />
          <div className="risk-category-list">
            {!riskCategoryData.length && <p className="muted">暂无风险命中记录</p>}
            {riskCategoryData.map((item) => (
              <button
                key={item.key}
                onClick={() => onInsight(riskCategoryInsight(item), true)}
                onMouseEnter={() => onInsight(riskCategoryInsight(item))}
                onMouseLeave={onLeave}
              >
                <span style={{ backgroundColor: riskColors[item.key] ?? riskColors.other }} />
                <strong>{item.label}</strong>
                <em>{formatShare(item.value)}</em>
              </button>
            ))}
          </div>
        </div>
        <div>
          <h3>近 24 小时风险趋势</h3>
          {!data.intervention_trend.length && <p className="muted">近 24 小时暂无记录</p>}
          <div className="multi-sparkline-list">
            {data.intervention_trend.map((series) => (
              <button
                key={series.key}
                onClick={() => onInsight(seriesInsight(series.label, series.points, "近 24 小时风险趋势"), true)}
                onMouseEnter={() => onInsight(seriesInsight(series.label, series.points, "近 24 小时风险趋势"))}
                onMouseLeave={onLeave}
              >
                <span>{series.label}</span>
                <strong>{formatNumber(series.points.reduce((sum, value) => sum + value, 0))}</strong>
                <MiniSparkline points={series.points} color={seriesColor(series.key)} width={210} height={40} />
              </button>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}

function DonutChart({
  data,
  onInsight,
  onLeave,
}: {
  data: RiskCategoryDatum[];
} & InsightEvents) {
  const radius = 42;
  const circumference = 2 * Math.PI * radius;
  const total = formatNumber(data.reduce((sum, item) => sum + item.count, 0));
  // Fit tabular digits inside the ring, allowing 60 SVG units for the count.
  const countSize = Math.min(19, 60 / (total.length * 0.58));
  let offset = 0;
  return (
    <svg className="donut-chart" viewBox="0 0 120 120" role="img" aria-label={`风险分布，合计 ${total} 次`}>
      <circle cx="60" cy="60" r={radius} fill="none" stroke="var(--line)" strokeWidth="14" />
      {data.map((item) => {
        const dash = (item.value / 100) * circumference;
        const segment = (
          <circle
            key={item.key}
            cx="60"
            cy="60"
            r={radius}
            fill="none"
            stroke={riskColors[item.key] ?? riskColors.other}
            transform="rotate(-90 60 60)"
            strokeDasharray={`${dash} ${circumference - dash}`}
            strokeDashoffset={-offset}
            strokeLinecap="butt"
            strokeWidth="14"
            onClick={() => onInsight(riskCategoryInsight(item), true)}
            onMouseEnter={() => onInsight(riskCategoryInsight(item))}
            onMouseLeave={onLeave}
          />
        );
        offset += dash;
        return segment;
      })}
      <text x="60" y="58" textAnchor="middle" fontSize={countSize}>{total}</text>
      <text x="60" y="75" textAnchor="middle" fontSize="12">风险命中</text>
    </svg>
  );
}

function DailySecurityTrend({ data, onInsight, onLeave }: { data: DashboardData } & InsightEvents) {
  const series = [
    { key: "total", label: "请求量", color: "var(--accent-ink)", values: data.trend.map((point) => point.total) },
    { key: "blocked", label: "已拦截", color: "#c94b4b", values: data.trend.map((point) => point.blocked) },
    { key: "needs_review", label: "需复核", color: "#d58b30", values: data.trend.map((point) => point.needs_review) },
  ];
  return (
    <section className="dashboard-panel">
      <div className="panel-title-row"><h2>近 14 天请求趋势</h2></div>
      <LineTrendChart trend={data.trend} series={series} onInsight={onInsight} onLeave={onLeave} />
      <div className="chart-legend">
        {series.map((item) => (
          <button
            key={item.key}
            onClick={() => onInsight(seriesInsight(item.label, item.values, "近 14 天请求趋势"), true)}
            onMouseEnter={() => onInsight(seriesInsight(item.label, item.values, "近 14 天请求趋势"))}
            onMouseLeave={onLeave}
          >
            <span style={{ backgroundColor: item.color }} />
            {item.label}
          </button>
        ))}
      </div>
    </section>
  );
}

function LineTrendChart({
  trend,
  series,
  onInsight,
  onLeave,
}: {
  trend: DashboardData["trend"];
  series: { key: string; label: string; color: string; values: number[] }[];
} & InsightEvents) {
  const chart = useRef<SVGSVGElement>(null);
  const [{ width, labelSize }, setSize] = useState({ width: 560, labelSize: 14 });
  useEffect(() => {
    if (!chart.current || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => setSize({
      width: Math.max(180, Math.floor(entry.contentRect.width)),
      labelSize: parseFloat(getComputedStyle(entry.target).fontSize),
    }));
    observer.observe(chart.current);
    return () => observer.disconnect();
  }, []);
  const height = 220;
  const max = Math.max(4, Math.ceil(Math.max(...series.flatMap((item) => item.values)) / 4) * 4);
  // Reserve space for the widest count and half a date at each edge.
  const left = Math.max(2 * labelSize, formatNumber(max).length * labelSize * 0.65 + 10);
  const right = width - 2 * labelSize;
  const xFor = (index: number) => left + index * (right - left) / Math.max(trend.length - 1, 1);
  const yFor = (value: number) => height - 2.5 * labelSize - (value / max) * (height - 3.5 * labelSize);
  const every = Math.max(1, Math.ceil((trend.length - 1) * 4 * labelSize / (right - left)));

  return (
    <svg className="line-trend-chart" ref={chart} viewBox={`0 0 ${width} ${height}`} role="img" aria-label="近 14 天请求量、拦截与复核趋势">
      {[0, 1, 2, 3, 4].map((tick) => {
        const value = tick * max / 4;
        const y = yFor(value);
        return (
          <g key={tick}>
            <text x={left - 10} y={y + 4} textAnchor="end">{formatNumber(value)}</text>
            <line x1={left} x2={right} y1={y} y2={y} />
          </g>
        );
      })}
      {series.map((item) => (
        <path
          key={item.key}
          d={item.values.map((value, index) => `${index === 0 ? "M" : "L"} ${xFor(index)} ${yFor(value)}`).join(" ")}
          fill="none"
          stroke={item.color}
          strokeLinecap="round"
          strokeLinejoin="round"
          strokeWidth={item.key === "total" ? 2.5 : 2}
        />
      ))}
      {trend.map((point, index) => (
        <g key={point.label}>
          {series.map((item) => (
            <circle
              key={item.key}
              cx={xFor(index)}
              cy={yFor(item.values[index])}
              r={3.3}
              fill={item.color}
              onClick={() => onInsight(linePointInsight(point, item), true)}
              onMouseEnter={() => onInsight(linePointInsight(point, item))}
              onMouseLeave={onLeave}
            />
          ))}
          {(trend.length - 1 - index) % every === 0 && <text x={xFor(index)} y={height - 6} textAnchor="middle">{point.label}</text>}
        </g>
      ))}
    </svg>
  );
}

function DailyRiskCards({ data, onInsight, onLeave }: { data: DashboardData } & InsightEvents) {
  const trendByKey = new Map(data.intervention_trend.map((series) => [series.key, series.points]));
  const blockedPoints = data.trend.map((point) => point.blocked);
  const piiPoints = trendByKey.get("pii_or_secret") ?? trendByKey.get("pii") ?? zeroLike(blockedPoints);
  const businessPoints = trendByKey.get("business_sensitive") ?? trendByKey.get("business") ?? zeroLike(blockedPoints);
  const promptPoints = trendByKey.get("prompt_injection") ?? trendByKey.get("prompt") ?? zeroLike(blockedPoints);
  const promptCount = data.intervention_types.find((item) => item.key === "prompt_injection")?.count ?? promptPoints.reduce((sum, value) => sum + value, 0);
  const cards = [
    { label: "拦截请求", period: "近 14 天", value: data.blocked_requests, points: blockedPoints, color: "#c94b4b" },
    { label: "个人信息", value: data.pii_requests, period: "近 24 小时", points: piiPoints, color: riskColors.pii_or_secret },
    { label: "商务敏感", value: data.business_sensitive_requests, period: "近 24 小时", points: businessPoints, color: "#d58b30" },
    { label: "提示注入", value: promptCount, period: "近 24 小时", points: promptPoints, color: "#c94b4b" },
  ];

  return (
    <section className="daily-risk-grid" aria-label="风险累计与近期变化">
      {cards.map((card) => (
        <button
          key={card.label}
          className="daily-risk-card"
          onClick={() => onInsight(dailyRiskInsight(card), true)}
          onMouseEnter={() => onInsight(dailyRiskInsight(card))}
          onMouseLeave={onLeave}
        >
          <span>{card.label}</span>
          <strong>{formatNumber(card.value)}</strong>
          <em className={deltaPercent(card.points) > 0 ? "delta-up" : deltaPercent(card.points) < 0 ? "delta-down" : ""}>
            {deltaLabel(card.points)}
          </em>
          <MiniSparkline points={card.points} color={card.color} width={142} height={38} />
        </button>
      ))}
    </section>
  );
}

function UseCaseGrid({ data, onInsight, onLeave }: { data: DashboardData["use_cases"] } & InsightEvents) {
  return (
    <section className="dashboard-panel">
      <div className="panel-title-row"><h2>业务场景</h2></div>
      <div className="use-case-grid">
        {!data.length && <p className="empty-state">暂无业务数据</p>}
        {data.map((item) => (
          <button
            key={item.key}
            className="use-case-card"
            onClick={() => onInsight(useCaseInsight(item), true)}
            onMouseEnter={() => onInsight(useCaseInsight(item))}
            onMouseLeave={onLeave}
          >
            <span><strong>{item.title}</strong><small>{item.description}</small></span>
            <dl>
              <dt>总数</dt><dd>{formatNumber(item.total)}</dd>
              <dt>拦截</dt><dd>{item.blocked}</dd>
              <dt>复核</dt><dd>{item.review_needed}</dd>
            </dl>
          </button>
        ))}
      </div>
    </section>
  );
}

function RiskUserList({ users, onInsight, onLeave }: { users: DashboardData["top_risk_users"] } & InsightEvents) {
  return (
    <section className="dashboard-panel">
      <div className="panel-title-row"><h2>用户风险排行</h2></div>
      <div className="risk-user-list">
        {!users.length && <p className="empty-state">暂无用户风险记录</p>}
        {users.map((user, index) => (
          <button
            key={user.username}
            onClick={() => onInsight(userInsight(user), true)}
            onMouseEnter={() => onInsight(userInsight(user))}
            onMouseLeave={onLeave}
          >
            <span className="rank">#{index + 1}</span>
            <span><strong>{user.username}</strong><small>拦截 {user.blocked_events} · 复核 {user.review_events} · 文件 {user.file_uploads}</small></span>
            <em>{user.total_events}</em>
          </button>
        ))}
      </div>
    </section>
  );
}

function WeeklyTrend({ data, onInsight, onLeave }: { data: DashboardData } & InsightEvents) {
  const week = data.trend.slice(-7);
  const maximum = Math.max(1, ...week.map((day) => day.total));
  return (
    <section className="dashboard-panel">
      <div className="panel-title-row"><h2>近 7 天安全扫描</h2></div>
      <div className="chart-legend">
        <span><i style={{ backgroundColor: "var(--accent-ink)" }} />请求量</span>
        <span><i style={{ backgroundColor: "#c94b4b" }} />已拦截</span>
        <span><i style={{ backgroundColor: "#d58b30" }} />需复核</span>
      </div>
      <div className="weekly-bars">
        {week.map((day) => (
          <button
            key={day.label}
            aria-label={`${day.label} 请求 ${day.total}，拦截 ${day.blocked}，复核 ${day.needs_review}`}
            onClick={() => onInsight(weeklyInsight(day), true)}
            onMouseEnter={() => onInsight(weeklyInsight(day))}
            onMouseLeave={onLeave}
          >
            <div>
              <span style={{ height: `${day.total * 100 / maximum}%` }} />
              <span style={{ height: `${day.blocked * 100 / maximum}%` }} />
              <span style={{ height: `${day.needs_review * 100 / maximum}%` }} />
            </div>
            <strong>{day.label}</strong>
          </button>
        ))}
      </div>
    </section>
  );
}

function GovernanceList({ data, onInsight, onLeave }: { data: DashboardData } & InsightEvents) {
  const items = [
    { label: "运行中 / 全部检测规则", value: `${data.governance.active_scanners}/${data.governance.total_scanners}`, count: data.governance.active_scanners, summary: "已启用且可用的输入检测规则数量与输入检测规则总数。" },
    { label: "已配置提供商", value: data.governance.configured_providers, count: data.governance.configured_providers, summary: "已保存平台配置，并已填写该平台所需的密钥。连接状态请在模型与密钥页测试。" },
    { label: "对话审计记录", value: formatNumber(data.governance.audit_logs), count: data.governance.audit_logs, summary: "记录了请求及安全策略的处理结果。" },
    { label: "上传文件", value: formatNumber(data.governance.uploaded_files), count: data.governance.uploaded_files, summary: "进入网关文件审核流程的上传文件。" },
    { label: "高风险文件", value: data.governance.high_risk_files, count: data.governance.high_risk_files, summary: "文件审核中被标记为高风险的文件。" },
  ];

  return (
    <section className="dashboard-panel">
      <div className="panel-title-row"><h2>网关运行概况</h2></div>
      <div className="governance-list">
        {items.map((item) => (
          <button
            key={item.label}
            onClick={() => onInsight(governanceInsight(item), true)}
            onMouseEnter={() => onInsight(governanceInsight(item))}
            onMouseLeave={onLeave}
          >
            <span>{item.label}</span>
            <strong>{item.value}</strong>
          </button>
        ))}
      </div>
    </section>
  );
}

function ManagementActions({ data, onInsight, onLeave }: { data: DashboardData } & InsightEvents) {
  const actions = buildManagementActions(data);
  return (
    <section className="dashboard-panel">
      <div className="panel-title-row"><h2>处理建议</h2></div>
      <div className="action-list">
        {actions.map((action) => (
          <button
            key={action.title}
            onClick={() => onInsight(action, true)}
            onMouseEnter={() => onInsight(action)}
            onMouseLeave={onLeave}
          >
            <strong>{action.title}</strong>
            <span>{action.summary}</span>
            <ChevronRight size={15} aria-hidden="true" />
          </button>
        ))}
      </div>
    </section>
  );
}

function IncidentFeed({ incidents, onInsight, onLeave }: { incidents: DashboardData["incidents"] } & InsightEvents) {
  return (
    <section className="dashboard-panel">
      <div className="panel-title-row"><h2>最近安全事件</h2></div>
      <div className="incident-feed">
        {!incidents.length && <p className="empty-state">暂无安全事件</p>}
        {incidents.map((incident, index) => (
          <button
            key={`${incident.title}-${incident.created_at}-${index}`}
            className={`severity-${incident.severity}`}
            onClick={() => onInsight(incidentInsight(incident), true)}
            onMouseEnter={() => onInsight(incidentInsight(incident))}
            onMouseLeave={onLeave}
          >
            <span>{channelLabel[incident.channel]} · {statusLabel[incident.status] || incident.status}</span>
            <strong>{incident.title}</strong>
            <em>{incident.summary}</em>
            <small>{incident.actor} · {formatDateTime(incident.created_at)}</small>
          </button>
        ))}
      </div>
    </section>
  );
}

function InsightDetailPanel({ insight, onEnter, onLeave, onClose }: { insight: Insight | null; onEnter: () => void; onLeave: () => void; onClose: () => void }) {
  if (!insight) return null;

  return (
    <aside className="insight-detail-panel" onMouseEnter={onEnter} onMouseLeave={onLeave} aria-label="数据详情">
      <div className="panel-title-row">
        <span>{insight.focus}</span>
        <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭详情"><X size={16} /></button>
      </div>
      <h2>{insight.title}</h2>
      {insight.summary && <p>{insight.summary}</p>}
      <div className="insight-count">相关数量 <strong>{formatNumber(insight.relatedCount)}</strong></div>
      <ul>
        {insight.details.map((detail) => (
          <li key={detail}>{detail}</li>
        ))}
      </ul>
    </aside>
  );
}

function MiniSparkline({ points, color, width, height }: { points: number[]; color: string; width: number; height: number }) {
  const safePoints = points.length > 1 ? points : [points[0] ?? 0, points[0] ?? 0];
  const min = Math.min(...safePoints);
  const max = Math.max(...safePoints);
  const spread = max - min || 1;
  const path = safePoints
    .map((point, index) => {
      const x = (index * (width - 8)) / (safePoints.length - 1) + 4;
      const y = height - 5 - ((point - min) / spread) * (height - 10);
      return `${index === 0 ? "M" : "L"} ${x} ${y}`;
    })
    .join(" ");

  return (
    <svg className="mini-sparkline" width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img" aria-label="趋势">
      <path d={path} fill="none" stroke={color} strokeLinecap="round" strokeLinejoin="round" strokeWidth="2.5" />
    </svg>
  );
}

const channelLabel = { chat: "对话", file: "文件", audit: "审计" };
const severityLabel = { high: "高风险", medium: "中风险", low: "低风险" };
const statusLabel: Record<string, string> = {
  confirmed_sent: "已确认发送", needs_confirmation: "待确认", blocked: "已拦截", rejected: "已拒绝",
  logged: "已记录", failed: "审核失败", processing: "审核中", completed: "已完成", reviewed: "已审核",
};
const incidentTitles: Record<string, string> = {
  "Prompt blocked by policy": "请求已被策略拦截",
  "Business-sensitive prompt entered review": "商务敏感请求进入复核",
  "PII or secrets detected before send": "检测到个人信息或凭据",
  "Prompt entered guardrail review": "请求进入安全复核",
  "Sensitive content was sent after confirmation": "敏感请求已确认发送",
};

function normalizeDashboardData(data: DashboardData): DashboardData {
  const trend = data.trend.length > 0 ? data.trend : buildEmptyTrend();
  const requestWindows = data.request_windows.length > 0 ? data.request_windows : buildEmptyRequestWindows();
  return {
    ...data,
    trend,
    use_cases: data.use_cases.map((item) => ({ ...item, title: useCaseTitles[item.key] ?? item.title })),
    incidents: data.incidents.map((item) => ({
      ...item,
      title: incidentTitles[item.title] ?? item.title.replace(/^File review: /, "文件审核 · "),
    })),
    request_windows: requestWindows.map((windowItem) => ({
      ...windowItem,
      sparkline: windowItem.sparkline.length ? windowItem.sparkline : [0, 0],
    })),
    intervention_trend: data.intervention_trend.map((series) => ({
      ...series,
      label: categories[series.key]?.[0] ?? series.label,
      points: series.points.length ? series.points : [0, 0],
    })),
  };
}

function buildEmptyTrend() {
  return Array.from({ length: 14 }, (_, index) => ({
    label: index === 13 ? "今天" : `${13 - index} 天前`,
    total: 0,
    blocked: 0,
    needs_review: 0,
  }));
}

function buildEmptyRequestWindows(): DashboardData["request_windows"] {
  return (Object.keys(windowLabels) as RequestWindowKey[]).map((key) => ({
    key, label: windowLabels[key],
    total: 0,
    blocked: 0,
    needs_review: 0,
    risk_count: 0,
    requests_per_minute: 0,
    sparkline: [0, 0],
  }));
}

function buildRiskCategoryData(data: DashboardData): RiskCategoryDatum[] {
  const total = data.intervention_types.reduce((sum, item) => sum + item.count, 0);
  if (total <= 0) {
    return [];
  }
  return data.intervention_types.map((item) => ({
    key: item.key,
    label: categories[item.key]?.[0] ?? item.label,
    value: (item.count / total) * 100,
    count: item.count,
    description: categories[item.key]?.[1] ?? item.description,
  }));
}

function zeroLike(points: number[]) {
  return Array.from({ length: Math.max(points.length, 2) }, () => 0);
}

const scannerLabels = { Disabled: "已停用", Active: "运行中", Unavailable: "不可用", Empty: "未选类别" };

function getScannerStatus(scanner: GovernanceRule) {
  if (!scanner.enabled) {
    return "Disabled";
  }
  if (!scanner.available || !scanner.active) {
    return "Unavailable";
  }
  return scanner.coverage.items.length ? "Active" : "Empty";
}

function getRiskPosture(windowItem: DashboardData["request_windows"][number]) {
  if (windowItem.blocked > 0 || windowItem.risk_count >= 3) {
    return { label: "风险较高", className: "elevated" };
  }
  if (windowItem.needs_review > 0 || windowItem.risk_count > 0) {
    return { label: "需关注", className: "watch" };
  }
  return { label: "正常", className: "nominal" };
}

function deltaPercent(points: number[]) {
  const midpoint = Math.floor(points.length / 2);
  const previous = points.slice(0, midpoint).reduce((sum, point) => sum + point, 0);
  const current = points.slice(midpoint).reduce((sum, point) => sum + point, 0);
  return Math.round(((current - previous) / Math.max(previous, 1)) * 100);
}

function deltaLabel(points: number[]) {
  const delta = deltaPercent(points);
  return `${delta > 0 ? "+" : ""}${delta}%`;
}

function formatShare(percent: number) {
  return percent > 0 && percent < 0.1 ? "<0.1%" : `${Number(percent.toFixed(1))}%`;
}

function ratio(count: number, total: number) {
  return total ? formatShare(count / total * 100) : "—";
}

function seriesColor(key: string) {
  if (key === "prompt_injection" || key === "blocked") {
    return "#c94b4b";
  }
  if (key === "pii_or_secret" || key === "pii") {
    return riskColors.pii_or_secret;
  }
  if (key === "business_sensitive" || key === "business") {
    return "#d58b30";
  }
  return riskColors[key] ?? "var(--green)";
}

function formatNumber(value: number) {
  return new Intl.NumberFormat("en-US").format(value);
}

function windowInsight(item: DashboardData["request_windows"][number]): Insight {
  return {
    title: `近 ${windowLabels[item.key]}请求监测`,
    focus: getRiskPosture(item).label,
    summary: `共 ${formatNumber(item.total)} 次请求，平均每分钟 ${item.requests_per_minute} 次。`,
    relatedCount: item.risk_count,
    details: [`已拦截 ${item.blocked} 次`, `需复核 ${item.needs_review} 次（含已确认发送）`],
  };
}

function riskCategoryInsight(item: RiskCategoryDatum): Insight {
  return {
    title: item.label,
    focus: "风险分布",
    summary: item.description,
    relatedCount: item.count,
    details: [`占全部风险命中次数的 ${formatShare(item.value)}`, "一次请求可能命中多个风险类别。"],
  };
}

function seriesInsight(label: string, points: number[], period: string): Insight {
  return {
    title: label,
    focus: period,
    summary: `后半段与前半段相比变化 ${deltaLabel(points)}。`,
    relatedCount: points.reduce((sum, value) => sum + value, 0),
    details: [`最高值 ${formatNumber(Math.max(...points))}`, `最低值 ${formatNumber(Math.min(...points))}`],
  };
}

function linePointInsight(point: DashboardData["trend"][number], item: { label: string; key: string }): Insight {
  const value = item.key === "total" ? point.total : item.key === "blocked" ? point.blocked : point.needs_review;
  return {
    title: `${point.label} · ${item.label}`,
    focus: "每日统计",
    summary: `当天共收到 ${formatNumber(point.total)} 次请求。`,
    relatedCount: value,
    details: [`已拦截 ${point.blocked} 次`, `需复核 ${point.needs_review} 次`],
  };
}

function dailyRiskInsight(card: { label: string; value: number; points: number[]; period: string }): Insight {
  const midpoint = Math.floor(card.points.length / 2);

  return {
    title: card.label,
    focus: "风险变化",
    summary: `累计 ${formatNumber(card.value)} 次。${card.period}的后半段与前半段相比变化 ${deltaLabel(card.points)}。`,
    relatedCount: card.value,
    details: [`前半段 ${card.points.slice(0, midpoint).reduce((sum, value) => sum + value, 0)} 次`, `后半段 ${card.points.slice(midpoint).reduce((sum, value) => sum + value, 0)} 次`],
  };
}

function useCaseInsight(item: DashboardData["use_cases"][number]): Insight {
  return {
    title: item.title,
    focus: "业务场景",
    summary: item.description,
    relatedCount: item.total,
    details: [`已拦截 ${item.blocked} 次`, `需复核 ${item.review_needed} 次`, `复核比例 ${ratio(item.review_needed, item.total)}`],
  };
}

function userInsight(user: DashboardData["top_risk_users"][number]): Insight {
  return {
    title: user.username,
    focus: "用户风险排行",
    summary: `共关联 ${user.total_events} 个风险事件。`,
    relatedCount: user.total_events,
    details: [`拦截 ${user.blocked_events} · 复核 ${user.review_events} · 文件 ${user.file_uploads}`, `最近活动 ${formatDateTime(user.latest_activity)}`],
  };
}

function weeklyInsight(day: DashboardData["trend"][number]): Insight {
  return {
    title: day.label,
    focus: "每日安全扫描",
    summary: `共扫描 ${formatNumber(day.total)} 次，拦截 ${day.blocked} 次，复核 ${day.needs_review} 次。`,
    relatedCount: day.total,
    details: [`拦截比例 ${ratio(day.blocked, day.total)}`, `复核比例 ${ratio(day.needs_review, day.total)}`],
  };
}

function governanceInsight(item: { label: string; summary: string; count: number; value: string | number }): Insight {
  return {
    title: item.label,
    focus: "网关运行概况",
    summary: item.summary,
    relatedCount: item.count,
    details: [`当前值 ${item.value}`],
  };
}

function buildManagementActions(data: DashboardData): Insight[] {
  const actions: Insight[] = [];
  const focus = "处理建议";
  if (data.blocked_requests >= 3) {
    actions.push({ title: "排查反复拦截的请求", focus, summary: "已拦截至少 3 次请求，请检查是否有重复触发。", relatedCount: data.blocked_requests, details: ["核对触发账号及主要风险类别。", "与业务负责人复核典型样本并说明策略。"] });
  }
  if (data.business_sensitive_requests > 0) {
    actions.push({ title: "复核商务敏感内容", focus, summary: "请求中涉及商务敏感信息，建议核对外发审批。", relatedCount: data.business_sensitive_requests, details: ["检查报价、合同等内容的外发权限。", "与审批负责人定期抽查确认记录。"] });
  }
  if (data.confirmed_sensitive_sends > 0) {
    actions.push({ title: "抽查确认发送记录", focus, summary: "已有用户确认发送敏感请求。", relatedCount: data.confirmed_sensitive_sends, details: ["核对确认流程是否符合要求。", "检查脱敏效果及重复确认情况。"] });
  }
  if (data.governance.configured_providers === 0) {
    actions.push({ title: "配置模型提供商", focus, summary: "尚无已配置的模型提供商。", relatedCount: 0, details: ["配置至少一个提供商。", "上线前验证模型访问和审计记录。"] });
  }
  if (data.governance.high_risk_files > 0) {
    actions.push({ title: "调查高风险文件", focus, summary: "部分上传文件被标记为高风险。", relatedCount: data.governance.high_risk_files, details: ["与文件所有者核对内容和留存要求。", "检查文件审核规则。"] });
  }
  return actions.length ? actions : [{ title: "暂无待处理事项", focus, summary: "当前未触发处理建议。", relatedCount: 0, details: ["定期查看网关运行状态和检测规则覆盖情况。"] }];
}

function incidentInsight(incident: DashboardData["incidents"][number]): Insight {
  return {
    title: incident.title,
    focus: `${severityLabel[incident.severity]} · ${channelLabel[incident.channel]}`,
    summary: incident.summary,
    relatedCount: 1,
    details: [`操作人 ${incident.actor}`, `状态 ${statusLabel[incident.status] || incident.status}`, `发生时间 ${formatDateTime(incident.created_at)}`],
  };
}
