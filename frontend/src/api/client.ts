const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "";
const TOKEN_KEY = "gateway_access_token";

export function getStoredToken() {
  return window.localStorage.getItem(TOKEN_KEY);
}

export function setStoredToken(token: string | null) {
  if (token) {
    window.localStorage.setItem(TOKEN_KEY, token);
  } else {
    window.localStorage.removeItem(TOKEN_KEY);
  }
}

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export class ApiConnectionError extends Error {
  constructor() {
    super("无法连接到服务，请检查网络或联系管理员。");
  }
}

async function request(path: string, options: RequestInit): Promise<Response> {
  const token = getStoredToken();
  const headers = new Headers(options.headers);
  if (!headers.has("Content-Type") && options.body && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  try {
    return await fetch(`${API_BASE_URL}${path}`, {
      ...options,
      headers,
    });
  } catch {
    throw new ApiConnectionError();
  }
}

export async function fetchChatImage(path: string, signal: AbortSignal): Promise<Blob> {
  const response = await request(path, { signal, cache: "no-store", redirect: "error" });
  const mime = response.headers.get("content-type")?.split(";")[0].trim().toLowerCase();
  if (!response.ok || !mime || !["image/png", "image/jpeg", "image/webp", "image/bmp"].includes(mime)) {
    throw new ApiError(response.status, "图片预览不可用");
  }
  return response.blob();
}

export async function apiFetch<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await request(path, options);
  if (response.status === 204) {
    return undefined as T;
  }

  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json") ? await response.json() : await response.text();

  if (!response.ok) {
    const detail = typeof payload === "object" && payload && "detail" in payload ? String(payload.detail) : String(payload);
    throw new ApiError(response.status, detail || "请求失败，请稍后重试。");
  }

  return payload as T;
}

export async function apiStream<T>(
  path: string,
  options: RequestInit,
  onEvent: (event: T) => void | Promise<void>,
): Promise<void> {
  const headers = new Headers(options.headers);
  headers.set("Accept", "application/x-ndjson");
  const response = await request(path, { ...options, headers });

  if (!response.ok) {
    const contentType = response.headers.get("content-type") || "";
    const payload = contentType.includes("application/json") ? await response.json() : await response.text();
    const detail = typeof payload === "object" && payload && "detail" in payload ? String(payload.detail) : String(payload);
    throw new ApiError(response.status, detail || "请求失败，请稍后重试。");
  }
  if (!response.body) {
    throw new ApiConnectionError();
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    buffer += decoder.decode(value, { stream: !done });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";
    for (const line of lines) {
      if (line.trim()) {
        await onEvent(JSON.parse(line) as T);
      }
    }
    if (done) {
      break;
    }
  }
  if (buffer.trim()) {
    await onEvent(JSON.parse(buffer) as T);
  }
}

export const apiBaseUrl = API_BASE_URL;
