import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ImageReviewDetails } from "./ImageReviewDetails";

const demo = vi.hoisted(() => vi.fn(() => false));
vi.mock("../state/AuthContext", () => ({ useDemoAdmin: demo }));

afterEach(cleanup);

it("shows the review platform without the image model in demo mode", () => {
  demo.mockReturnValueOnce(true);
  render(<ImageReviewDetails result={{ mode: "both", provider: "ollama", model: "private:8b", findings: [] }} />);
  expect(screen.getByText(/Ollama/)).toBeTruthy();
  expect(screen.queryByText(/private:8b/)).toBeNull();
});

it("shows each category's confidence and its own filter decision", () => {
  render(<ImageReviewDetails result={{ mode: "both", provider: "ollama", model: "local:8b", findings: [
    { type: "HATE", confidence: "MEDIUM", blocked: true },
    { type: "VIOLENCE", confidence: "LOW", blocked: false },
  ] }} />);
  expect(screen.getByText(/Ollama \/ local:8b/)).toBeTruthy();
  expect(screen.getByText("仇恨 · 置信度 MEDIUM · 已阻断")).toBeTruthy();
  expect(screen.getByText("暴力 · 置信度 LOW · 未触发阻断")).toBeTruthy();
});
