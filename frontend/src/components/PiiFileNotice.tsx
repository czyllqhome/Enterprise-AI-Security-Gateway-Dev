import { ActionDialog } from "./ActionDialog";
import type { FilePiiResult, UploadedFile } from "../api/types";

export function attachmentPiiPassed(file: UploadedFile): boolean {
  return file.review_result?.pii_result?.status === "passed";
}

export function PiiFileNotice({ result, filename, onClose, onRemove, onUpload }: {
  result: FilePiiResult;
  filename: string;
  onClose: () => void;
  onRemove: () => void;
  onUpload: () => void;
}) {
  return (
    <ActionDialog title="文件含有个人身份信息" busy={false} cancel="关闭" confirm="重新上传"
      onClose={onClose} onConfirm={onUpload}
      secondary={<button type="button" className="secondary-btn" onClick={onRemove}>移除附件</button>}>
      <p><strong>{filename}</strong></p>
      <p>请修改文件后重新上传。关闭提示不会解除阻断。</p>
      {result.findings.length ? <ul>{result.findings.map((finding, index) => (
        <li key={`${finding.location}-${index}`}>
          <strong>{finding.type}</strong> · {finding.masked} · {finding.location}
        </li>
      ))}</ul> : <p>检测到敏感信息，请检查文件内容。</p>}
    </ActionDialog>
  );
}
