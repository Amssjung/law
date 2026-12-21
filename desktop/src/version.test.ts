import { describe, expect, it } from "vitest";
import { CLIENT_VERSION, DEV_LOOPBACK_SERVICE_URL, isAllowedServiceUrl } from "./version";

describe("desktop service address", () => {
  it("matches the desktop package version", async () => {
    expect(CLIENT_VERSION).toBe((await import("../package.json")).version);
  });

  it("allows a configured server in a development build", () => {
    expect(isAllowedServiceUrl(DEV_LOOPBACK_SERVICE_URL, true)).toBe(true);
    expect(isAllowedServiceUrl("http://localhost:8000/", true)).toBe(true);
    expect(isAllowedServiceUrl("http://192.168.1.20:8000", true)).toBe(true);
    expect(isAllowedServiceUrl("http://law-server.local:8000", true)).toBe(true);
    expect(isAllowedServiceUrl("https://firm.example", true)).toBe(true);
  });

  it("accepts only https roots in a release build", () => {
    expect(isAllowedServiceUrl("https://firm.example", false)).toBe(true);
    expect(isAllowedServiceUrl("https://firm.example:8443", false)).toBe(true);
    expect(isAllowedServiceUrl("http://127.0.0.1:8000", false)).toBe(false);
    expect(isAllowedServiceUrl("http://192.168.1.20:8000", false)).toBe(false);
  });

  it("rejects paths, accounts, and query strings", () => {
    for (const debugBuild of [true, false]) {
      expect(isAllowedServiceUrl("https://firm.example/api", debugBuild)).toBe(false);
      expect(isAllowedServiceUrl("https://user:secret@firm.example", debugBuild)).toBe(false);
      expect(isAllowedServiceUrl("https://firm.example?token=1", debugBuild)).toBe(false);
      expect(isAllowedServiceUrl("https://firm.example#session", debugBuild)).toBe(false);
      expect(isAllowedServiceUrl("", debugBuild)).toBe(false);
    }
  });
});
