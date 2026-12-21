import { afterEach, describe, expect, it, vi } from "vitest";
import { apiRequest, checkService } from "./api";
import { CLIENT_VERSION } from "./version";

describe("desktop connection checks", () => {
  const base = "https://firm.example";
  const health = { status: "ok", database: "ok", service_version: "0.1.0" };
  const allowed = {
    client_version: CLIENT_VERSION,
    min_client_version: "0.1.0",
    service_version: health.service_version,
    compatible: true,
    write_allowed: true,
  };
  afterEach(() => vi.unstubAllGlobals());

  function mockServer(reply: Response) {
    const fetch = vi.fn().mockResolvedValueOnce(Response.json(health)).mockResolvedValueOnce(reply);
    vi.stubGlobal("fetch", fetch);
    return fetch;
  }

  it("checks this build against the selected server before sign-in", async () => {
    const fetch = mockServer(Response.json(allowed));
    await expect(checkService(base)).resolves.toEqual(health);
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([
      base + "/health/",
      base + "/api/v1/compatibility/?client_version=" + CLIENT_VERSION,
    ]);
    for (const [, options] of fetch.mock.calls) {
      expect(options).toMatchObject({ cache: "no-store", redirect: "error" });
    }
  });

  it("reports the required upgrade without attempting login", async () => {
    const fetch = mockServer(Response.json({ ...allowed, min_client_version: "0.2.0", compatible: false, write_allowed: false }));
    await expect(checkService(base)).rejects.toThrow("请升级至 0.2.0");
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it.each([
    { write_allowed: false }, { write_allowed: undefined }, { compatible: "true" },
    { client_version: "0.0.1" }, { service_version: "0.2.0" }, { min_client_version: null },
  ])("blocks an unconfirmed response %j", async (change) => {
    mockServer(Response.json({ ...allowed, ...change }));
    await expect(checkService(base)).rejects.toThrow();
  });

  it("blocks an unavailable check even with a healthy database", async () => {
    mockServer(new Response("", { status: 503 }));
    await expect(checkService(base)).rejects.toThrow("无法确认服务版本");
  });

  it("stops before checking versions when health fails", async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json({ ...health, database: "unavailable" }));
    vi.stubGlobal("fetch", fetch);
    await expect(checkService(base)).rejects.toThrow("尚未就绪");
    expect(fetch).toHaveBeenCalledTimes(1);
  });
});

describe("desktop responses", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reports a disconnected read without an unhandled rejection", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const result = await apiRequest("", "/api/v1/agent/capability/", "");
    expect(result.ok).toBe(false);
    expect(result.body.detail).toContain("检查连接");
  });

  it("preserves unauthorized status even when the gateway sends a non-JSON response", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("Unauthorized", { status: 401 })));
    const result = await apiRequest("", "/api/v1/reviews/", "");
    expect(result).toMatchObject({ ok: false, status: 401 });
  });

  it("does not retry a write whose receipt cannot be read", async () => {
    const fetch = vi.fn().mockResolvedValue(new Response("{", { status: 201 }));
    vi.stubGlobal("fetch", fetch);
    const result = await apiRequest("", "/api/v1/matters/1/decisions/", "", { method: "POST" });
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(result.ok).toBe(false);
    expect(result.body.detail).toContain("提交结果待核实");
  });
});
