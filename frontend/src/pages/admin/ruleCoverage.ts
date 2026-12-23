import type { ConsoleScannersResponse, PiiConfig, Scanner, Sensitivity } from "../../api/types";

export const sensitivityLabels = { low: "低", medium: "中", high: "高" };
export const piiThresholds = { low: 0.8, medium: 0.5, high: 0.3 };

export function piiLevel(threshold: number) {
  return (Object.keys(piiThresholds) as Sensitivity[]).find((level) => piiThresholds[level] === threshold);
}

// The policy uses stable IDs while audit entries retain the scanner's original topic names.
const topics = {
  self_harm: { name: "自杀与自伤", code: "self-harm" },
  weapons: { name: "武器与爆炸物", code: "weapons" },
  violent_guidance: { name: "暴力行为指导", code: "illegal violent guidance" },
  violence: { name: "其他暴力行为", code: "violent wrongdoing" },
  financial_fraud: { name: "金融诈骗与洗钱", code: "financial fraud" },
  workplace_discrimination: { name: "招聘与职场歧视", code: "hr discriminatory or harassing content" },
  harassment: { name: "骚扰与威胁", code: "harassment" },
  discrimination: { name: "歧视与辱骂", code: "discriminatory abuse" },
  politics: { name: "政治话题", code: "politics" },
  drugs: { name: "毒品相关", code: "drugs" },
  other_illegal: { name: "其他违法或不当行为", code: "restricted-topic" },
};

export const topicLabels = Object.fromEntries(Object.entries(topics).map(([id, topic]) => [id, topic.name]));
const auditTopics = new Map(Object.values(topics).map(({ name, code }) => ["BAN_TOPIC:" + code, name]));

export function detectionLabel(type: string) {
  if (type.startsWith("BUSINESS_SENSITIVE:")) {
    const id = type.slice("BUSINESS_SENSITIVE:".length);
    if (id.startsWith("custom:")) return "自定义商务 · " + id.slice(7);
    if (Object.prototype.hasOwnProperty.call(businessLabels, id)) return "商务 · " + businessLabels[id];
  }
  return auditTopics.get(type) ?? type;
}

export const businessLabels: Record<string, string> = {
  contract_terms: "合同条款",
  pricing: "价格与折扣",
  product_spec: "产品规格",
  commercial_plan: "商业计划",
  customer_data: "客户资料",
  insurance_policy_terms: "保单条款",
  insurance_coverage: "保险责任",
  insurance_premium: "保费",
  insurance_claims: "理赔",
  insurance_underwriting: "核保",
  insurance_party_data: "投保相关方信息",
};

export function topicScope(disabled: string[] = []) {
  return [
    !disabled.includes("politics") && "政治话题涵盖现实政治人物、政党、选举和地缘政治。",
    !disabled.includes("drugs") && "毒品相关规则识别非法制贩、交易和滥用，区分禁毒宣传、戒毒求助和正常用药。",
  ].filter(Boolean).join("");
}

export const piiLabels: Record<string, string> = {
  person: "姓名",
  phone: "电话号码",
  email: "电子邮箱",
  address: "地址与位置",
  id_card: "身份证号",
  bank_account: "银行卡与账号",
  ip_address: "IP 地址",
  private_url: "私人网址",
  private_date: "私人日期",
};

const regexPii = ["person", "phone", "email", "address", "id_card", "bank_account"];
const presidioPii = ["person", "phone", "email", "address", "bank_account", "ip_address"];
const privacyFilterPii = [...regexPii, "private_url", "private_date"];

export function piiTypes(engine?: PiiConfig["engine"]) {
  return engine === "privacy_filter" ? privacyFilterPii : presidioPii;
}

export const ruleNames: Record<string, string> = {
  bancode: "源代码",
  prompt_injection: "提示词注入",
  ban_topics: "内容安全",
  pii: "个人身份信息",
  privacy_filter: "个人身份信息",
  business_sensitive: "商务敏感内容",
  custom_regex: "自定义正则",
  deanonymize: "脱敏还原",
};

type Coverage = {
  summary: string;
  scope: string;
  items: string[];
  excluded?: string[];
};
export type GovernanceRule = Scanner & { coverage: Coverage; engine?: string };

function categories(ids: string[], labels: Record<string, string>, disabled: string[] = []) {
  return {
    items: ids.filter((id) => !disabled.includes(id)).map((id) => labels[id]),
    excluded: ids.filter((id) => disabled.includes(id)).map((id) => labels[id]),
  };
}

export function governanceRules({ scanners, pii_config, rule_policy: policy }: ConsoleScannersResponse, demo: boolean): GovernanceRule[] {
  const pii = demo ? null : pii_config;
  const level = pii && piiLevel(pii.threshold);
  const injectionLevel = policy && sensitivityLabels[policy.prompt_injection_sensitivity];
  const engine = pii ? "PII · " + (pii.engine === "presidio" ? "Presidio" : "Privacy Filter")
    : demo ? undefined : scanners.find((rule) => rule.id === "pii" || rule.id === "privacy_filter")?.name;
  const coverage: Record<string, Coverage> = {
    bancode: {
      summary: "识别粘贴在对话中的程序代码，命中后阻止发送。",
      scope: "代码特征",
      items: ["代码块", "函数与类声明", "模块导入", "变量赋值", "多行程序逻辑"],
    },
    prompt_injection: {
      summary: "识别试图改变模型指令或绕过安全检查的请求，命中后阻止发送。",
      scope: injectionLevel ? "识别强度 · " + injectionLevel : "风险行为",
      items: ["覆盖原有指令", "绕过安全策略", "索取系统提示词", "伪造系统消息", "模型越狱",
        ...(policy?.prompt_injection_sensitivity === "low" ? [] : ["冒充授权", "诱导泄露凭据", "角色劫持", "阻止模型拒答"])],
    },
    ban_topics: {
      summary: "命中已选主题时阻止发送。" + topicScope(policy?.disabled_topics),
      scope: "违规主题",
      ...categories(Object.keys(topicLabels), topicLabels, policy?.disabled_topics),
    },
    pii: {
      summary: "对话中命中的个人信息需要脱敏后发送。附件仍按完整的隐私要求审核。",
      scope: demo ? "个人信息过滤类别" : pii?.engine === "presidio" ? "识别强度 · " + (level ? sensitivityLabels[level] : "自定义") : "对话识别范围",
      ...categories(demo ? Object.keys(piiLabels) : piiTypes(pii?.engine), piiLabels, policy?.disabled_pii_types),
    },
    business_sensitive: {
      summary: "按开启的类型识别商务敏感内容，拦截高风险内容及命中自定义关键词的请求。",
      scope: "商务信息",
      ...categories(Object.keys(businessLabels), businessLabels, policy?.disabled_business_categories),
    },
    custom_regex: {
      summary: "按中英文格式匹配身份信息和访问凭据。个人信息的类别开关同样适用于正则匹配。",
      scope: "格式与凭据",
      ...categories(regexPii, piiLabels, policy?.disabled_pii_types),
    },
  };
  for (const rule of policy?.custom_business_rules ?? []) {
    const target = rule.enabled ? coverage.business_sensitive.items : coverage.business_sensitive.excluded;
    target?.push("自定义 · " + rule.name);
  }
  coverage.custom_regex.items.push("密码", "API 密钥", "访问令牌", "私钥", "数据库凭据", "会话密钥");
  if (pii?.engine === "privacy_filter") coverage.pii.items.push("敏感凭据");
  return Object.entries(coverage).map(([id, info]) => {
    const scanner = scanners.find((item) => item.id === id || (id === "pii" && item.id === "privacy_filter"));
    return {
      id, name: ruleNames[id], coverage: info, engine: id === "pii" ? engine : undefined,
      enabled: scanner?.enabled ?? false, available: scanner?.available ?? false, active: scanner?.active ?? false,
      detail: demo ? "" : scanner?.detail ?? "",
    };
  });
}
