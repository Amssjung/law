import { version } from "../src-tauri/tauri.conf.json";

export const CLIENT_VERSION = version;
export const SERVICE_URL_STORAGE_KEY = "lawfirm.serviceUrl";
export const DEV_LOOPBACK_SERVICE_URL = "http://127.0.0.1:8000";

export function isAllowedServiceUrl(raw: string, debugBuild: boolean): boolean {
  const value = raw.trim().replace(/\/+$/, "");
  if (
    !value ||
    value.includes("@") ||
    value.includes("\\") ||
    value.includes("?") ||
    value.includes("#") ||
    /\s/.test(value)
  ) {
    return false;
  }
  let scheme: "http" | "https";
  let rest: string;
  if (value.startsWith("https://")) {
    scheme = "https";
    rest = value.slice("https://".length);
  } else if (value.startsWith("http://")) {
    scheme = "http";
    rest = value.slice("http://".length);
  } else {
    return false;
  }
  if (!rest || rest.includes("/")) {
    return false;
  }
  if (scheme === "http" && !debugBuild) {
    return false;
  }
  return hasHostAndOptionalPort(rest);
}

function hasHostAndOptionalPort(rest: string): boolean {
  if (rest.startsWith("[")) {
    const end = rest.indexOf("]");
    if (end <= 1) {
      return false;
    }
    const host = rest.slice(1, end);
    if (!/^[0-9A-Fa-f:]+$/.test(host) || !host.includes(":")) {
      return false;
    }
    const after = rest.slice(end + 1);
    return after === "" || isPortSuffix(after);
  }
  const colon = rest.lastIndexOf(":");
  if (colon === -1) {
    return isHost(rest);
  }
  return isHost(rest.slice(0, colon)) && isPort(rest.slice(colon + 1));
}

function isHost(host: string): boolean {
  return /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$/.test(
    host,
  );
}

function isPortSuffix(value: string): boolean {
  return value.startsWith(":") && isPort(value.slice(1));
}

function isPort(value: string): boolean {
  if (!/^[1-9][0-9]{0,4}$/.test(value)) {
    return false;
  }
  const port = Number(value);
  return port >= 1 && port <= 65535;
}
