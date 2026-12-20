import { afterEach, describe, expect, it, vi } from "vitest";
import { apiRequest } from "./api";

describe("desktop responses", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reports a disconnected read without an unhandled rejection", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const result = await apiRequest("", "/api/v1/agent/capability/", "");
    expect(result.ok).toBe(false);
    expect(result.body.detail).toContain("检查连接");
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
