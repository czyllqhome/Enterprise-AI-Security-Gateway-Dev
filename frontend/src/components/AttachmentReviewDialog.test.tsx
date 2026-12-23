import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { AttachmentReviewDialog, attachmentState } from "./AttachmentReviewDialog";
import type { FilePiiResult, UploadedFile } from "../api/types";

afterEach(cleanup);
const result: FilePiiResult = { status: "blocked", engine: "presidio", hit_count: 1, failed_locations: [],
  findings: [{ type: "EMAIL_ADDRESS", masked: "a***@example.com", location: "Page 1", start: 0, end: 17, source: "presidio" }] };

function documentFile(review: Partial<NonNullable<UploadedFile["review_result"]>>): UploadedFile {
  return {
    id: 2, status: "completed", original_filename: "private.pdf", size_bytes: 1024,
    stored_filename: "private.pdf", file_type: "pdf", content_type: "application/pdf", extension: ".pdf",
    storage_path: "", uploaded_by: "test", extraction_summary: null, review_fingerprint: null, error_message: null,
    created_at: "2026-10-01T12:34:56.000Z", updated_at: "2026-10-01T12:34:57.100Z",
    extracted_text: "RAW_EXTRACT", extracted_segments: [{
      location: "PDF", text: "RAW_SEGMENT", page_number: 1, sheet_name: null, slide_number: null, source_kind: "text",
    }],
    processing_started_at: "2026-10-01T12:34:56.000Z", completed_at: "2026-10-01T12:34:57.100Z",
    review_result: {
      summary: "RAW_SUMMARY", review_decision: "block", pii_result: result, total_chunks: 1, reviewed_chunks: 1,
      failed_locations: [], contains_business_sensitive: false, risk_level: "high", ...review,
    },
  };
}

const actions = { onRemove: vi.fn(), onUpload: vi.fn(), onAcknowledge: vi.fn(), onRetry: vi.fn(), onClose: vi.fn() };

it("shows locations and closes without offering a send override", () => {
  const close = vi.fn();
  render(<AttachmentReviewDialog file={documentFile({})} acknowledged={false} unsupported={false} {...actions} onClose={close} />);
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect(screen.getByText(/a\*\*\*@example.com/)).toBeTruthy();
  expect(screen.getByText("电子邮箱")).toBeTruthy();
  expect(screen.getByText("第 1 页")).toBeTruthy();
  expect(screen.getByText("审核耗时 1.10 秒")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /发送|确认|重新审核/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "关闭" }));
  expect(close).toHaveBeenCalledOnce();
});

it("warns about incomplete coverage without exposing diagnostics for a blocked file", () => {
  const file = documentFile({ failed_locations: ["RAW_DIAGNOSTICS"] });
  render(<AttachmentReviewDialog file={file} acknowledged={false} unsupported={false} {...actions} />);
  expect(screen.getByText(/部分内容未能完成审核/)).toBeTruthy();
  expect(screen.getByText("电子邮箱")).toBeTruthy();
  expect(screen.getByRole("dialog").innerHTML).not.toContain("RAW_");
});

it("requires a new passed PII result even if the overall decision claims allow", () => {
  for (const pii_result of [undefined, result, { ...result, status: "incomplete" as const }]) {
    expect(attachmentState(documentFile({ review_decision: "allow", pii_result }))).not.toBe("passed");
  }
  const pii_result = { ...result, status: "passed" as const, findings: [], hit_count: 0 };
  expect(attachmentState(documentFile({ review_decision: "allow", pii_result }))).toBe("passed");
  expect(attachmentState(documentFile({ review_decision: "needs_confirmation", pii_result }))).toBe("incomplete");
});

it("shows mixed personal, business and policy findings without rendering raw evidence", () => {
  const item = { matched_text: "RAW_MATCH", risk_level: "high", reason: "RAW_REASON" };
  const file = documentFile({
    duration_ms: 386,
    hits: [
      { ...item, category: "custom:研发代号", masked_text: "青***7", location: "清单!Row 5" },
      { ...item, category: "pricing", location: "Paragraph 3" },
      { ...item, category: "safety:bancode", location: "Slide 2 Shape 4" },
    ],
  });
  render(<AttachmentReviewDialog file={file} acknowledged={false} unsupported={false} {...actions} />);
  expect(screen.getByText("审核耗时 386 ms")).toBeTruthy();
  expect(screen.getByText("电子邮箱")).toBeTruthy();
  expect(screen.getByText("研发代号")).toBeTruthy();
  expect(screen.getByText("青***7")).toBeTruthy();
  expect(screen.getByText("清单 第 5 行")).toBeTruthy();
  expect(screen.getByText("价格与折扣")).toBeTruthy();
  expect(screen.getByText("第 3 段")).toBeTruthy();
  expect(screen.getByText("源代码")).toBeTruthy();
  expect(screen.getByText("第 2 张幻灯片 对象 4")).toBeTruthy();
  expect(screen.getByRole("dialog").innerHTML).not.toContain("RAW_");
});

it.each([
  ["Section 1 Header", "第 1 节页眉"],
  ["Header 1", "页眉 1"],
  ["word/footer2.xml", "页脚 2"],
  ["ppt/notesSlides/notesSlide1.xml", "幻灯片备注 1"],
  ["巡查记录!Row 1–16", "巡查记录 第 1–16 行"],
  ["Image OCR", "图片文字识别（OCR）"],
  ["Page 2 OCR", "第 2 页文字识别（OCR）"],
])("localizes the evidence location %s, keeping its original identifier available", (location, label) => {
  const file = documentFile({ pii_result: { ...result, findings: [{ ...result.findings[0], location }] } });
  render(<AttachmentReviewDialog file={file} acknowledged={false} unsupported={false} {...actions} />);
  expect(screen.getByText(label).getAttribute("title")).toBe(location);
});

it("limits long finding lists and distinguishes undisclosed matches", () => {
  const findings = Array.from({ length: 14 }, (_, i) => ({ ...result.findings[0], location: "Page " + (i + 1) }));
  const file = documentFile({ pii_result: { ...result, findings, hit_count: 17 } });
  render(<AttachmentReviewDialog file={file} acknowledged={false} unsupported={false} {...actions} />);
  expect(screen.getAllByRole("listitem")).toHaveLength(5);
  expect(screen.getByText(/另有 3 处/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "展开其余 9 处" }));
  expect(screen.getAllByRole("listitem")).toHaveLength(14);
  expect(screen.getByText("第 14 页")).toBeTruthy();
});
