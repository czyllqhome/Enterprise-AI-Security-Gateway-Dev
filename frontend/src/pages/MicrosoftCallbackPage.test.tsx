import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { AuthProvider } from "../state/AuthContext";
import { MicrosoftCallbackPage } from "./MicrosoftCallbackPage";
import { LoginPage } from "./LoginPage";

const user = { id: 7, username: "ms_user", display_name: "User", role: "user", auth_source: "microsoft" };
const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { "Content-Type": "application/json" },
});

beforeEach(() => {
  localStorage.clear();
  window.history.replaceState(null, "", "/auth/microsoft/callback#code=single-use-code");
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function renderCallback() {
  return render(<StrictMode><AuthProvider><MemoryRouter initialEntries={["/auth/microsoft/callback"]}>
    <Routes>
      <Route path="/auth/microsoft/callback" element={<MicrosoftCallbackPage />} />
      <Route path="/app/chat" element={<p>Chat destination</p>} />
      <Route path="/admin" element={<p>Admin destination</p>} />
    </Routes>
  </MemoryRouter></AuthProvider></StrictMode>);
}

describe("Microsoft login callback", () => {
  it.each(["user", "admin", "admin_demo"])("exchanges once in StrictMode and routes %s", async (role) => {
    const fetchMock = vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith("/exchange")) return response({ access_token: "gateway-token" });
      return new Headers(options?.headers).has("Authorization") ? response({ ...user, role }) : response({}, 401);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderCallback();
    await screen.findByText(role === "user" ? "Chat destination" : "Admin destination");
    const exchanges = fetchMock.mock.calls.filter(([url]) => url.endsWith("/exchange"));
    expect(exchanges).toHaveLength(1);
    expect(exchanges[0][1]?.credentials).toBe("include");
    expect(window.location.hash).toBe("");
    expect(localStorage.getItem("gateway_access_token")).toBe("gateway-token");
  });

  it("clears tokens when the exchanged session fails /me", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => url.endsWith("/exchange")
      ? response({ access_token: "bad-token" }) : response({ detail: "认证失败" }, 401)));
    renderCallback();
    await screen.findByRole("alert");
    expect(localStorage.getItem("gateway_access_token")).toBeNull();
  });

  it.each(["cancelled", "not_authorized", ""])("handles error or consumed refresh %s without exchange", async (error) => {
    window.history.replaceState(null, "", `/auth/microsoft/callback${error ? `#error=${error}` : ""}`);
    const fetchMock = vi.fn(async (_url: string) => response({}, 401));
    vi.stubGlobal("fetch", fetchMock);
    renderCallback();
    await screen.findByRole("alert");
    expect(fetchMock.mock.calls.some((args) => String(args[0]).endsWith("/exchange"))).toBe(false);
  });

  it("ignores a delayed bootstrap failure after a new login", async () => {
    let rejectBootstrap: (() => void) | undefined;
    let initial = 0;
    vi.stubGlobal("fetch", vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith("/exchange")) return response({ access_token: "gateway-token" });
      if (new Headers(options?.headers).has("Authorization")) return response(user);
      initial += 1;
      if (initial === 2) return new Promise<Response>((resolve) => { rejectBootstrap = () => resolve(response({}, 401)); });
      return response({}, 401);
    }));
    renderCallback();
    await screen.findByText("Chat destination");
    rejectBootstrap?.();
    await waitFor(() => expect(localStorage.getItem("gateway_access_token")).toBe("gateway-token"));
  });

  it("keeps password login visible with Microsoft disabled", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => url.endsWith("/methods")
      ? response({ password: true, microsoft: false }) : response({}, 401)));
    render(<AuthProvider><MemoryRouter><LoginPage /></MemoryRouter></AuthProvider>);
    expect(screen.getByLabelText("密码")).toBeTruthy();
    await waitFor(() => expect(screen.queryByText("使用 Microsoft 登录")).toBeNull());
  });
});
