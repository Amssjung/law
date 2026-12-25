import { afterEach, describe, expect, it, vi } from "vitest";
import { apiRequest, apiUpload, checkService } from "./api";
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

describe("upload receipts", () => {
  const fields = { request_id: "test-upload-1" };
  const file = { name: "note.txt", bytes: new Uint8Array([1, 2]) };
  const receipt = { id: 7, request_id: fields.request_id, sha256: "a12871fee210fb8619291eaea194581cbd2531e4b23759d225f6806923f63222",
    original_name: file.name, version_number: 1, duplicate: false };
  const upload = (path = "/api/v1/matters/1/materials/") => apiUpload("", path, "", file, fields);
  afterEach(() => vi.unstubAllGlobals());

  it.each(["{", "[]", "{}", JSON.stringify({ ...receipt, id: 0 }),
    JSON.stringify({ ...receipt, duplicate: true, sha256: "a".repeat(64) }),
    JSON.stringify({ ...receipt, request_id: "other-request" })])("never confirms a missing or mismatched receipt %s", async raw => {
    const fetch = vi.fn().mockResolvedValue(new Response(raw, { status: 201 }));
    vi.stubGlobal("fetch", fetch);
    await expect(upload()).rejects.toThrow();
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("accepts a prior receipt for duplicate content and preserves version conflicts", async () => {
    const prior = { ...receipt, request_id: "earlier-request", duplicate: true };
    const fetch = vi.fn().mockResolvedValueOnce(Response.json(receipt, { status: 201 }))
      .mockResolvedValueOnce(Response.json(prior))
      .mockResolvedValueOnce(Response.json({ current: prior }, { status: 409 }));
    vi.stubGlobal("fetch", fetch);
    expect(await upload()).toMatchObject({ ok: true, body: receipt });
    expect(await upload()).toMatchObject({ ok: true, body: prior });
    expect(await upload()).toMatchObject({ ok: false, status: 409, body: { current: prior } });
    expect(fetch.mock.calls[0][1].redirect).toBe("error");
  });

  it("only accepts the hearing filing receipt at the transcript endpoint", async () => {
    const path = "/api/v1/hearings/2/transcript/";
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(Response.json(receipt))
      .mockResolvedValueOnce(Response.json({ transcript: { id: 8, material_id: 7, status: "pending" } })));
    await expect(upload(path)).rejects.toThrow();
    expect(await upload(path)).toMatchObject({ ok: true });
  });

  it("does not retry a disconnected or failed upload", async () => {
    const fetch = vi.fn().mockRejectedValueOnce(new TypeError("disconnected"))
      .mockResolvedValueOnce(Response.json({ detail: "upstream" }, { status: 502 }));
    vi.stubGlobal("fetch", fetch);
    await expect(upload()).rejects.toThrow();
    await expect(upload()).rejects.toThrow();
    expect(fetch).toHaveBeenCalledTimes(2);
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
