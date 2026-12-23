import { StrictMode } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { apiFetch } from "../api/client";
import { PersonalRulesDialog } from "./PersonalRulesDialog";

vi.mock("../api/client", () => ({ apiFetch: vi.fn() }));
const api = vi.mocked(apiFetch);
const endpoint = "/api/chat/business-rules";
const first = { name: "内部编号", keywords: ["EXAMPLE-1"], enabled: true };

beforeEach(() => { api.mockReset(); });
afterEach(cleanup);

function show() {
  const onSaved = vi.fn();
  const onClose = vi.fn();
  render(<StrictMode><PersonalRulesDialog onSaved={onSaved} onClose={onClose} hasAttachment /></StrictMode>);
  return { onSaved, onClose };
}

function button(name: string) {
  return screen.getByRole("button", { name }) as HTMLButtonElement;
}

function fill(label: string, value: string) {
  fireEvent.change(screen.getByRole("textbox", { name: label }), { target: { value } });
}

it("loads once per open and saves only the user's toggled, edited and added rules", async () => {
  api.mockResolvedValueOnce({ rules: [first, { ...first, name: "删除这条" }] }).mockResolvedValueOnce({ rules: [] });
  const { onSaved } = show();
  const toggle = await screen.findByRole("checkbox", { name: "启用规则 内部编号" });
  expect(api).toHaveBeenCalledExactlyOnceWith(endpoint);
  expect(screen.getByText(/草稿中的附件需要重新审核/)).toBeTruthy();
  expect(button("保存个人规则").disabled).toBe(true);
  fireEvent.click(toggle);
  fireEvent.click(button("删除规则 删除这条"));
  fireEvent.click(button("编辑规则 内部编号"));
  expect(screen.getByText(/审计日志/)).toBeTruthy();
  expect(screen.getByLabelText("规则名称").getAttribute("maxlength")).toBe("37");
  fill("关键词", " A-1\n A-2\n");
  fireEvent.click(button("新增规则"));
  expect(button("保存个人规则").disabled).toBe(true);
  fill("规则名称", " 方案代号 ");
  fill("关键词", " 星蓝 ");
  fireEvent.click(button("保存个人规则"));
  await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
  expect(api).toHaveBeenLastCalledWith(endpoint, { method: "PUT", body: JSON.stringify({ rules: [
    { name: first.name, keywords: ["A-1", "A-2"], enabled: false },
    { name: "方案代号", keywords: ["星蓝"], enabled: true },
  ] }) });
});

it("checks keyword length, duplicates and the ten rule limit before saving", async () => {
  api.mockResolvedValueOnce({ rules: Array.from({ length: 9 }, (_, i) => ({ ...first, name: "Rule" + i })) });
  show();
  fireEvent.click(await screen.findByRole("button", { name: "新增规则" }));
  expect(button("新增规则").disabled).toBe(true);
  fill("规则名称", "ＲＵＬＥ0");
  expect(screen.getByRole("alert").textContent).toContain("名称重复");
  fill("规则名称", "test");
  fill("关键词", "x\nＸ");
  expect(screen.getByRole("alert").textContent).toContain("重复的关键词");
  fill("关键词", "x".repeat(65));
  expect(screen.getByRole("alert").textContent).toContain("64 字");
  fill("关键词", Array.from({ length: 13 }, (_, i) => "key" + i).join("\n"));
  expect(screen.getByRole("alert").textContent).toContain("12 个关键词");
  expect(button("保存个人规则").disabled).toBe(true);
  expect(api).toHaveBeenCalledOnce();
});

it("does not overwrite unknown rules after a load error, or clear edits after a save error", async () => {
  api.mockRejectedValueOnce(new Error("unavailable")).mockResolvedValueOnce({ rules: [first] })
    .mockRejectedValueOnce(new Error("invalid")).mockResolvedValueOnce({ rules: [] });
  const { onSaved } = show();
  await screen.findByText("无法加载个人规则，请重试。");
  expect(button("保存个人规则").disabled).toBe(true);
  fireEvent.click(button("重新加载"));
  fireEvent.click(await screen.findByRole("button", { name: "删除规则 内部编号" }));
  fireEvent.click(button("保存个人规则"));
  await screen.findByText(/保存失败/);
  expect(onSaved).not.toHaveBeenCalled();
  fireEvent.click(button("保存个人规则"));
  await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
  expect(api).toHaveBeenLastCalledWith(endpoint, { method: "PUT", body: '{"rules":[]}' });
});
