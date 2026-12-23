import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ScannersPage } from "./ScannersPage";
import { apiFetch } from "../../api/client";
import type { ImageRecognitionSettings } from "../../api/types";

vi.mock("../../api/client", () => ({ apiFetch: vi.fn() }));
vi.mock("../../state/AuthContext", () => ({ useDemoAdmin: () => false }));
const api = vi.mocked(apiFetch);
const initial = { scanners: [], enabled_scanners: ["pii"], strict_mode: true,
  pii_config: { engine: "presidio", threshold: 0.5, models: { en_core_web_sm: "3.8.0" }, available: true } };
const imageEndpoint = "/api/console/scanners/image-recognition";
const image: ImageRecognitionSettings = {
  configured: false,
  config: {
    mode: "both", provider: "ollama", model: "local:8b",
    thresholds: { BUSINESS: "low", HATE: "medium", INSULTS: "none", SEXUAL: "high",
      VIOLENCE: "low", MISCONDUCT: "none", PROMPT_ATTACK: "medium" },
  },
  providers: [{ provider: "ollama", models: ["local:8b"] }, { provider: "openai", models: ["vision-model", "vision-small"] }],
};
const savePii = vi.fn();
const saveImage = vi.fn();
let activeImage: ImageRecognitionSettings;
beforeEach(() => {
  activeImage = image;
  savePii.mockReset();
  saveImage.mockReset();
  api.mockReset().mockImplementation(async (path, options) => {
    if (path === imageEndpoint) {
      if (options?.method === "PUT") return saveImage(options.body);
      if (options?.method === "DELETE") return image;
      return activeImage;
    }
    if (path === "/api/console/scanners/pii" && options?.method === "PUT") return savePii();
    if (path === "/api/console/scanners") return initial;
    throw new Error("Unexpected endpoint: " + path);
  });
});
afterEach(cleanup);

it("saves the selected engine and shows the server's active configuration", async () => {
  savePii.mockResolvedValue({ ...initial, pii_config: { ...initial.pii_config, engine: "privacy_filter" } });
  render(<ScannersPage />);
  fireEvent.change(await screen.findByLabelText("全局 PII 引擎"), { target: { value: "privacy_filter" } });
  fireEvent.click(screen.getByRole("button", { name: "保存 PII 方案" }));
  await waitFor(() => expect(api).toHaveBeenCalledWith("/api/console/scanners/pii", {
    method: "PUT", body: JSON.stringify({ engine: "privacy_filter", threshold: 0.5 }),
  }));
  expect(await screen.findByText(/当前方案：OpenAI Privacy Filter/)).toBeTruthy();
});

it("keeps the current engine visible when warmup fails", async () => {
  savePii.mockRejectedValue(new Error("Local checkpoint unavailable"));
  render(<ScannersPage />);
  fireEvent.change(await screen.findByLabelText("全局 PII 引擎"), { target: { value: "privacy_filter" } });
  fireEvent.click(screen.getByRole("button", { name: "保存 PII 方案" }));
  expect(await screen.findByText("Local checkpoint unavailable")).toBeTruthy();
  expect(screen.getByText(/当前方案：Presidio/)).toBeTruthy();
});

it("saves recognition mode, provider, custom model, and independent filter strengths", async () => {
  saveImage.mockImplementation(async (body: string) => ({ ...image, configured: true, config: JSON.parse(body) }));
  render(<ScannersPage />);
  expect(await screen.findByText(/目前沿用原有图片审核流程/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("识别模式"), { target: { value: "ocr" } });
  expect(screen.getByText(/仅将 OCR 提取的文字交给分类模型/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("图像审核提供商"), { target: { value: "openai" } });
  const model = screen.getByRole("combobox", { name: "图像审核模型" }) as HTMLSelectElement;
  expect(model.value).toBe("vision-model");
  expect(within(model).getByRole("option", { name: "vision-small" })).toBeTruthy();
  fireEvent.change(model, { target: { value: "vision-small" } });
  expect(model.value).toBe("vision-small");
  fireEvent.change(model, { target: { value: "" } });
  fireEvent.change(screen.getByLabelText("自定义模型名称"), { target: { value: "private-deployment" } });
  fireEvent.change(screen.getByLabelText(/仇恨（HATE）/), { target: { value: "high" } });
  fireEvent.click(screen.getByRole("button", { name: "保存图像识别配置" }));
  expect(await screen.findByText("图像识别配置已保存。")).toBeTruthy();
  expect(screen.queryByText(/目前沿用原有图片审核流程/)).toBeNull();
  expect(JSON.parse(saveImage.mock.calls[0][0])).toEqual({
    mode: "ocr", provider: "openai", model: "private-deployment",
    thresholds: { ...image.config.thresholds, HATE: "high" },
  });
});

it("explains Bailian image inputs, preventing text-only selections only for modes that send pixels", async () => {
  activeImage = {
    ...image, configured: true, config: { ...image.config, provider: "qwen", model: "qwen3.8-flash" },
    providers: [{ provider: "qwen", models: ["qwen3.8-flash", "deepseek-v4-flash", "deepseek-v4-pro"] }],
    image_input_support: { qwen: { "qwen3.8-flash": true, "deepseek-v4-flash": false, "deepseek-v4-pro": false } },
  };
  render(<ScannersPage />);
  await screen.findByText("支持图片输入");
  expect(screen.getByText(/图片和提取到的 OCR 文字/)).toBeTruthy();
  const save = screen.getByText<HTMLButtonElement>("保存图像识别配置");
  const model = screen.getByLabelText("图像审核模型");
  const mode = screen.getByLabelText("识别模式");
  fireEvent.change(model, { target: { value: "deepseek-v4-flash" } });
  expect(screen.getByText(/仅支持文本/)).toBeTruthy();
  expect(save.disabled).toBe(true);
  fireEvent.change(mode, { target: { value: "ocr" } });
  expect(save.disabled).toBe(false);
  expect(screen.getByText(/不发送图片/)).toBeTruthy();
  fireEvent.change(mode, { target: { value: "multimodal" } });
  expect(save.disabled).toBe(true);
  fireEvent.change(model, { target: { value: "" } });
  fireEvent.change(screen.getByLabelText("自定义模型名称"), { target: { value: "vision-custom" } });
  expect(screen.getByText(/请确认所选模型支持图片输入/)).toBeTruthy();
  expect(save.disabled).toBe(false);
});

it("keeps a custom Ollama model editable when saving fails", async () => {
  saveImage.mockRejectedValue(new Error("保存失败"));
  render(<ScannersPage />);
  fireEvent.change(await screen.findByRole("combobox", { name: "图像审核模型" }), { target: { value: "" } });
  const model = screen.getByLabelText("自定义模型名称") as HTMLInputElement;
  fireEvent.change(model, { target: { value: "other:8b" } });
  fireEvent.click(screen.getByRole("button", { name: "保存图像识别配置" }));
  expect(await screen.findByText("保存失败")).toBeTruthy();
  expect(model.value).toBe("other:8b");
  expect(screen.getByText(/目前沿用原有图片审核流程/)).toBeTruthy();
});

it("restores the original OCR workflow and shows the server's default settings", async () => {
  activeImage = { ...image, configured: true, config: { ...image.config, mode: "multimodal", model: "private:8b" } };
  render(<ScannersPage />);
  expect((await screen.findByLabelText("自定义模型名称") as HTMLInputElement).value).toBe("private:8b");
  fireEvent.click(screen.getByRole("button", { name: "恢复原 OCR 审核" }));
  expect(await screen.findByText("已恢复原 OCR 审核。")).toBeTruthy();
  expect(api).toHaveBeenCalledWith(imageEndpoint, { method: "DELETE" });
  expect(screen.queryByRole("button", { name: "恢复原 OCR 审核" })).toBeNull();
  expect(screen.getByText(/目前沿用原有图片审核流程/)).toBeTruthy();
  expect((screen.getByLabelText("识别模式") as HTMLSelectElement).value).toBe(image.config.mode);
  expect((screen.getByLabelText("图像审核模型") as HTMLSelectElement).value).toBe(image.config.model);
  expect(screen.queryByLabelText("自定义模型名称")).toBeNull();
});
