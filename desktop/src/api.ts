import { CLIENT_VERSION } from "@/version";

export type Health = {
  status: string;
  database: string;
  service_version: string;
};

export async function checkService(base: string): Promise<Health> {
  const options: RequestInit = { cache: "no-store", redirect: "error", signal: AbortSignal.timeout(12000) };
  const healthResponse = await fetch(`${base}/health/`, options);
  const health = healthResponse.ok ? await healthResponse.json() : null;
  if (health?.status !== "ok" || health.database !== "ok" || typeof health.service_version !== "string" || !health.service_version) {
    throw new Error("服务或数据库尚未就绪，请稍后重新连接");
  }
  const query = new URLSearchParams({ client_version: CLIENT_VERSION });
  const response = await fetch(`${base}/api/v1/compatibility/?${query}`, options);
  const info = response.ok ? await response.json() : null;
  if (
    info?.client_version !== CLIENT_VERSION ||
    info.service_version !== health.service_version ||
    typeof info.min_client_version !== "string" ||
    !/^\d+(\.\d+)*$/.test(info.min_client_version)
  ) {
    throw new Error("无法确认服务版本，请重新连接或联系管理员");
  }
  if (info.compatible === false) {
    throw new Error(`客户端版本过低，请升级至 ${info.min_client_version} 或更高版本后重新连接`);
  }
  if (info.compatible !== true || info.write_allowed !== true) {
    throw new Error("服务未允许此客户端写入，请联系管理员");
  }
  return health;
}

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
  try {
    const response = await fetch(`${base}${path}`, { ...init, headers, cache: "no-store", redirect: "error" });
    if (response.status === 204) return { ok: true, status: response.status, body: {} };
    const body: unknown = await response.json().catch(() => null);
    if (!body || typeof body !== "object" || Array.isArray(body)) {
      if (response.status === 401) return { ok: false, status: 401, body: { detail: "登录已失效，请重新验证" } };
      throw new Error("无法确认服务响应");
    }
    return { ok: response.ok, status: response.status, body: body as Record<string, unknown> };
  } catch {
    const reading = (init.method ?? "GET").toUpperCase() === "GET";
    const detail = reading ? "未能读取服务响应，请检查连接后刷新。" : "提交结果待核实，请重新连接并核对记录后再试。";
    return { ok: false, status: 0, body: { detail } };
  }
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
