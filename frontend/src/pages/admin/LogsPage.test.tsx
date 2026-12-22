import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { LogEntry } from "../../api/types";
import { apiFetch } from "../../api/client";
import { LogsPage } from "./LogsPage";

vi.mock("../../api/client", () => ({ apiFetch: vi.fn() }));
vi.mock("../../state/AuthContext", () => ({ useDemoAdmin: () => false }));
const api = vi.mocked(apiFetch);
const base: LogEntry = {
  id: 1, session_id: 1, message_id: null, scan_event_id: null,
  username: "ms_c86fad7983c44359aaeba2a40c7f1f6f", display_name: "Erik Z Chen", auth_source: "microsoft",
  decision: "blocked", sanitized_content: "SSO user prompt", detected_entity_types: [], created_at: "2026-12-09T02:38:05Z",
};
const logs: LogEntry[] = [
  base,
  { ...base, id: 2, username: "admin", display_name: "Administrator", auth_source: "local", sanitized_content: "Local user prompt" },
  { ...base, id: 3, username: "ms_legacy", display_name: null, auth_source: null, sanitized_content: "Legacy prompt" },
];

beforeEach(() => { api.mockReset(); api.mockResolvedValue(logs); });
afterEach(cleanup);

it("shows readable names and explicit login methods with a fallback for historical users", async () => {
  render(<LogsPage />);
  const microsoftName = await screen.findByText("Erik Z Chen");
  const microsoftRow = microsoftName.closest(".log-row") as HTMLElement;
  expect(within(microsoftRow).getByText("Microsoft SSO")).toBeTruthy();
  expect(within(microsoftRow).queryByText(base.username)).toBeNull();
  expect(screen.getByTitle(base.username).textContent).toContain("Erik Z Chen");
  const localRow = screen.getByText("Administrator").closest(".log-row") as HTMLElement;
  expect(within(localRow).getByText("账密登录")).toBeTruthy();
  const legacyRow = screen.getByText("ms_legacy").closest(".log-row") as HTMLElement;
  expect(within(legacyRow).getByText("登录方式未知")).toBeTruthy();
});

it.each([
  ["erik", "SSO user prompt"],
  [base.username, "SSO user prompt"],
  ["microsoft sso", "SSO user prompt"],
  ["账密登录", "Local user prompt"],
  ["登录方式未知", "Legacy prompt"],
])("filters by display name, original username or login method: %s", async (keyword, prompt) => {
  render(<LogsPage />);
  await screen.findByText("Erik Z Chen");
  fireEvent.change(screen.getByLabelText("搜索 Prompt 日志"), { target: { value: keyword } });
  expect(screen.getByText(prompt)).toBeTruthy();
  for (const log of logs.filter((log) => log.sanitized_content !== prompt)) {
    expect(screen.queryByText(log.sanitized_content)).toBeNull();
  }
});

it("accepts older API responses without identity fields", async () => {
  const { display_name: _name, auth_source: _source, ...legacy } = base;
  api.mockResolvedValue([legacy]);
  render(<LogsPage />);
  expect(await screen.findByText(base.username)).toBeTruthy();
  expect(screen.getByText("登录方式未知")).toBeTruthy();
});
