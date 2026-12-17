import { CLIENT_VERSION } from "@/version";

export type ApiResult = {
  ok: boolean;
  status: number;
  body: Record<string, unknown>;
};

export async function apiRequest(
  base: string,
  path: string,
  token: string,
  init: RequestInit = {},
): Promise<ApiResult> {
  const headers = new Headers(init.headers);
  headers.set("X-Client-Version", CLIENT_VERSION);
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (init.body) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`${base}${path}`, {
    ...init,
    headers,
    cache: "no-store",
  });
  const body = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  return { ok: response.ok, status: response.status, body };
}

export async function apiUpload(
  base: string,
  path: string,
  token: string,
  file: { name: string; bytes: Uint8Array },
  fields: Record<string, string>,
): Promise<ApiResult> {
  const body = new FormData();
  const copy = new Uint8Array(file.bytes.byteLength);
  copy.set(file.bytes);
  body.set("file", new Blob([copy.buffer], { type: "application/octet-stream" }), file.name);
  for (const [key, value] of Object.entries(fields)) {
    body.set(key, value);
  }
  const headers = new Headers();
  headers.set("X-Client-Version", CLIENT_VERSION);
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const response = await fetch(`${base}${path}`, { method: "POST", headers, body, cache: "no-store" });
  const payload = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  return { ok: response.ok, status: response.status, body: payload };
}

export function detailOf(body: Record<string, unknown>): string {
  return typeof body.detail === "string" && body.detail.trim() ? body.detail : "请求没有完成";
}
