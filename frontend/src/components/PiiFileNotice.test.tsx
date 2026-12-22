import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { PiiFileNotice, attachmentPiiPassed } from "./PiiFileNotice";
import type { FilePiiResult, UploadedFile } from "../api/types";

afterEach(cleanup);
const result: FilePiiResult = { status: "blocked", engine: "presidio", hit_count: 1, failed_locations: [],
  findings: [{ type: "EMAIL_ADDRESS", masked: "a***@example.com", location: "Page 1", start: 0, end: 17, source: "presidio" }] };

it("shows locations and closes without offering a send override", () => {
  const close = vi.fn();
  render(<PiiFileNotice result={result} filename="private.pdf" onClose={close} onRemove={vi.fn()} onUpload={vi.fn()} />);
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect(screen.getByText(/a\*\*\*@example.com/)).toBeTruthy();
  expect(screen.getByText(/Page 1/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /发送/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "关闭" }));
  expect(close).toHaveBeenCalledOnce();
  expect(attachmentPiiPassed({ review_result: { pii_result: result } } as UploadedFile)).toBe(false);
});

it("requires a new passed PII result even if the overall decision claims allow", () => {
  for (const pii_result of [undefined, result, { ...result, status: "incomplete" }]) {
    expect(attachmentPiiPassed({ review_result: { review_decision: "allow", pii_result } } as UploadedFile)).toBe(false);
  }
  expect(attachmentPiiPassed({ review_result: { pii_result: { ...result, status: "passed" } } } as UploadedFile)).toBe(true);
});
