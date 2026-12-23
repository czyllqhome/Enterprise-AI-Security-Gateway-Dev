import type { PiiConfig } from "../../api/types";
import { imageProviderLabels } from "../../utils/imageRecognition";

const platforms: Record<string, string> = {
  ...imageProviderLabels,
  qwen: "阿里云百炼",
  bedrock: "AWS Bedrock",
  enterprise: "企业自定义微调模型",
};

export function platformName(provider: string) {
  return platforms[provider.toLowerCase()] ?? provider;
}

export const piiPlatforms: Record<PiiConfig["engine"], string> = {
  presidio: "Microsoft",
  privacy_filter: "OpenAI",
};
