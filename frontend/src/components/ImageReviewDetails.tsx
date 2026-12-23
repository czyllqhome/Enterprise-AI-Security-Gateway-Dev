import type { ImageRecognitionResult } from "../api/types";
import { useDemoAdmin } from "../state/AuthContext";
import { imageCategoryLabels, imageModeLabels, imageProviderLabels } from "../utils/imageRecognition";

export function ImageReviewDetails({ result }: { result: ImageRecognitionResult }) {
  const demo = useDemoAdmin();
  return <div className="attachment-image">
    <h3>图像分类结果</h3>
    <p>{imageModeLabels[result.mode]} · {imageProviderLabels[result.provider]}{!demo && result.model && ` / ${result.model}`}</p>
    {result.findings.length ? <ul>
      {[...result.findings].sort((a, b) => Number(b.blocked) - Number(a.blocked)).map((finding) => <li key={finding.type} data-blocked={finding.blocked}>
        {imageCategoryLabels[finding.type] ?? finding.type} · 置信度 {finding.confidence} · {finding.blocked ? "已阻断" : "未触发阻断"}
      </li>)}
    </ul> : <p>本次审核没有分类结果。</p>}
  </div>;
}
