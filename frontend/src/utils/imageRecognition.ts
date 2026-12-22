import type { ImageFilterCategory, ImageRecognitionConfig } from "../api/types";

export const imageCategoryLabels: Record<ImageFilterCategory, string> = {
  BUSINESS: "商务敏感",
  HATE: "仇恨",
  INSULTS: "侮辱",
  SEXUAL: "性内容",
  VIOLENCE: "暴力",
  MISCONDUCT: "违规行为",
  PROMPT_ATTACK: "提示词攻击",
};

export const imageModeLabels: Record<ImageRecognitionConfig["mode"], string> = {
  ocr: "仅 OCR 文字识别",
  multimodal: "仅多模态图像识别",
  both: "OCR 与多模态图像识别",
};

export const imageProviderLabels: Record<ImageRecognitionConfig["provider"], string> = {
  ollama: "Ollama",
  openai: "OpenAI",
  qwen: "阿里云百炼 / Qwen",
  openrouter: "OpenRouter",
};
