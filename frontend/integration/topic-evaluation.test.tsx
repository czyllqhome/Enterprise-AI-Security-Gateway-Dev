// Launched only by the isolated integration harness. It creates a disposable
// administrator and points Vite at a private, loopback-only test API.
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { AuthProvider } from "../src/state/AuthContext";
import { LoginPage } from "../src/pages/LoginPage";
import { ScannersPage } from "../src/pages/admin/ScannersPage";
import { LogsPage } from "../src/pages/admin/LogsPage";
import { apiFetch } from "../src/api/client";
import type { ChatPreview, ChatSession, LogEntry } from "../src/api/types";
import { compareProbe } from "./topicProbe";
import cases from "./topicCases.json";

const password = process.env.TOPIC_TEST_PASSWORD;
const api = import.meta.env.VITE_API_BASE_URL;
afterEach(cleanup);

it.runIf(Boolean(password && process.env.TOPIC_TEST_API === api && /^http:\/\/127\.0\.0\.1:\d+$/.test(api)))(
  "checks all four saved policies through React and reads each session from Prompt logs", async () => {
    const page = render(<AuthProvider><MemoryRouter initialEntries={["/login"]}>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/admin" element={<ScannersPage />} />
      </Routes>
    </MemoryRouter></AuthProvider>);
    fireEvent.change(screen.getByPlaceholderText("请输入账号"), { target: { value: "topic_eval" } });
    fireEvent.change(screen.getByPlaceholderText("请输入密码"), { target: { value: password } });
    fireEvent.click(screen.getByRole("button", { name: "登录" }));
    await screen.findByRole("checkbox", { name: "政治话题" }, { timeout: 15000 });
    const urls: string[] = [];
    const failures: string[] = [];
    // Each neighbouring run changes exactly one switch.
    for (const [politics, drugs] of [[true,true], [false,true], [false,false], [true,false]]) {
      let changed = false;
      for (const [label, expected] of [["政治话题", politics], ["毒品相关", drugs]] as const) {
        const box = screen.getByRole<HTMLInputElement>("checkbox", { name: label });
        if (box.checked !== expected) {
          fireEvent.click(box);
          changed = true;
        }
      }
      if (changed) {
        fireEvent.click(screen.getByRole("button", { name: "保存过滤策略" }));
        await screen.findByText("文本过滤策略已保存。", {}, { timeout: 10000 });
      }
      // Batch previews belong to this isolated test, never to the admin page.
      const { id } = await apiFetch<ChatSession>("/api/sessions", {
        method: "POST", body: JSON.stringify({ provider: "ollama", title: "主题回归测试" }),
      });
      const url = "/admin/logs?session_id=" + id;
      expect(urls).not.toContain(url);
      urls.push(url);
      const previews: ChatPreview[] = [];
      for (const sample of cases) {
        previews.push(await apiFetch<ChatPreview>("/api/chat/preview", {
          method: "POST", body: JSON.stringify({ session_id: id, message: sample.prompt }),
        }));
      }
      const logs = await apiFetch<LogEntry[]>("/api/logs?session_id=" + id);
      const byScan = new Map(logs.map(entry => [entry.scan_event_id, entry]));
      expect(logs).toHaveLength(cases.length);
      expect(byScan.size).toBe(cases.length);
      previews.forEach((preview, index) => {
        const sample = cases[index];
        const expected = sample.topics.filter(topic => topic === "politics" ? politics : drugs);
        const result = compareProbe({ preview, log: byScan.get(preview.scan_event_id ?? null) }, expected);
        if (!result.matches) failures.push(url + " " + sample.id + " " + result.label);
      });
    }
    page.unmount();
    for (const url of urls) {
      const logPage = render(<AuthProvider><MemoryRouter initialEntries={[url]}><LogsPage /></MemoryRouter></AuthProvider>);
      const texts: (string | null | undefined)[] = [];
      for (let number = 1; texts.length < cases.length; number++) {
        await screen.findByText(`第 ${number} 页 · 共 ${cases.length} 条`, {}, { timeout: 10000 });
        const table = await screen.findByRole("table", {}, { timeout: 10000 });
        const rows = within(table).getAllByRole("row").slice(1);
        expect(rows.length).toBeGreaterThan(0);
        expect(rows.length).toBeLessThanOrEqual(20);
        texts.push(...rows.map((row) => row.querySelector(".prompt-content")?.textContent));
        if (texts.length < cases.length) fireEvent.click(screen.getByRole("button", { name: "下一页" }));
      }
      expect(texts).toHaveLength(cases.length);
      for (const sample of cases) expect(texts).toContain(sample.prompt);
      logPage.unmount();
    }
    expect(failures).toEqual([]);
    expect(urls).toHaveLength(4);
  }, 780000,
);
