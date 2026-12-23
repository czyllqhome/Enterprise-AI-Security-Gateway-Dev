import type { ChatPreview, LogEntry } from "../src/api/types";
import { detectionLabel } from "../src/pages/admin/ruleCoverage";

type Probe = { preview?: ChatPreview; log?: LogEntry; failed?: boolean };
type Result = { label: string; matches: boolean };
const decisions = { allowed: "放行", review: "需审查", blocked: "拦截" };

export function compareProbe({ preview, log, failed }: Probe, expected: string[]): Result {
  const fail = (label: string) => ({ label, matches: false });
  if (failed || !preview) return fail("预检失败");
  if (!log || log.session_id !== preview.session_id || !preview.scan_event_id ||
      log.scan_event_id !== preview.scan_event_id || log.sanitized_content !== preview.sanitized_message) {
    return fail("日志不匹配");
  }
  if (!preview.enabled_scanners.includes("ban_topics") || preview.degraded_scanners.length) {
    return fail("检测未完整运行");
  }
  const labels = log.detected_entity_types ?? [];
  const topics = labels.filter((item) => item.startsWith("BAN_TOPIC:"));
  const decision = expected.length ? "blocked" : "allowed";
  const matches = log.decision === decision && preview.status === (expected.length ? "blocked" : "clean")
    && topics.length === expected.length && expected.every((item) => topics.includes("BAN_TOPIC:" + item));
  return { label: [decisions[log.decision], ...labels.map(detectionLabel)].join(" · "), matches };
}
