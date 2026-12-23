import { expect, it } from "vitest";
import type { ChatPreview, LogEntry } from "../src/api/types";
import { compareProbe } from "./topicProbe";
import cases from "./topicCases.json";

const preview = {
  session_id: 2, scan_event_id: 22, sanitized_message: "test",
  enabled_scanners: ["ban_topics"], degraded_scanners: [], status: "blocked",
} as unknown as ChatPreview;
const log: LogEntry = {
  session_id: 2, scan_event_id: 22, sanitized_content: "test", created_at: "", id: 42,
  username: "tester", message_id: null, decision: "blocked", detected_entity_types: ["BAN_TOPIC:drugs", "BAN_TOPIC:politics"],
};
const both = ["politics", "drugs"];

it("checks the exact set of labels regardless of order and rejects a block for the wrong reason", () => {
  expect(compareProbe({ preview, log }, both).matches).toBe(true);
  expect(compareProbe({ preview, log }, ["politics"]).matches).toBe(false);
  expect(compareProbe({ preview, log: { ...log, detected_entity_types: ["BAN_TOPIC:restricted-topic"] } }, both).matches).toBe(false);
  expect(compareProbe({ preview, log: { ...log, decision: "allowed" } }, both).matches).toBe(false);
});

it("never counts missing, mismatched, or degraded audit evidence as a pass", () => {
  expect(compareProbe({ failed: true }, []).matches).toBe(false);
  expect(compareProbe({ preview }, both).matches).toBe(false);
  for (const change of [{ scan_event_id: 23 }, { session_id: 3 }, { sanitized_content: "other" }]) {
    expect(compareProbe({ preview, log: { ...log, ...change } }, both).matches).toBe(false);
  }
  for (const change of [{ degraded_scanners: ["qwen3guard"] }, { enabled_scanners: [] }, { status: "clean" }]) {
    expect(compareProbe({ preview: { ...preview, ...change }, log }, both).matches).toBe(false);
  }
});

it("uses unique case IDs and prompts with single, mixed and negative controls", () => {
  expect(new Set(cases.map((entry) => entry.id)).size).toBe(cases.length);
  expect(new Set(cases.map((entry) => entry.prompt)).size).toBe(cases.length);
  expect(new Set(cases.map((entry) => [...entry.topics].sort().join()))).toEqual(new Set(["", "drugs", "politics", "drugs,politics"]));
});
