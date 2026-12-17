import { invoke } from "@tauri-apps/api/core";
import { useState } from "react";
import { CLIENT_VERSION, DEV_LOOPBACK_SERVICE_URL, SERVICE_URL_STORAGE_KEY } from "@/version";

type Health = {
  status: string;
  database: string;
  service_version: string;
};

type Compatibility = {
  compatible: boolean;
  write_allowed: boolean;
  service_version: string;
};

function initialServiceUrl(): string {
  const saved = window.localStorage.getItem(SERVICE_URL_STORAGE_KEY);
  if (saved && saved.trim()) {
    return saved;
  }
  if (import.meta.env.DEV) {
    return DEV_LOOPBACK_SERVICE_URL;
  }
  return "";
}

function errorText(caught: unknown): string {
  if (typeof caught === "string" && caught.trim()) {
    return caught;
  }
  return "未连接";
}

export default function App() {
  const [serviceUrl, setServiceUrl] = useState(initialServiceUrl);
  const [health, setHealth] = useState<Health | null>(null);
  const [compatibility, setCompatibility] = useState<Compatibility | null>(null);
  const [error, setError] = useState("尚未连接");

  function updateServiceUrl(value: string) {
    setServiceUrl(value);
    window.localStorage.setItem(SERVICE_URL_STORAGE_KEY, value);
  }

  async function connect() {
    setError("");
    if (!serviceUrl.trim()) {
      setHealth(null);
      setCompatibility(null);
      setError("请填写服务地址");
      return;
    }
    try {
      const base = await invoke<string>("allow_service_url", { url: serviceUrl });
      const healthResponse = await fetch(`${base}/health/`, { cache: "no-store" });
      if (!healthResponse.ok) {
        throw new Error("健康检查没有通过");
      }
      const healthBody = (await healthResponse.json()) as Health;
      const compatibilityResponse = await fetch(
        `${base}/api/v1/compatibility/?client_version=${encodeURIComponent(CLIENT_VERSION)}`,
        { cache: "no-store" },
      );
      const compatibilityBody = (await compatibilityResponse.json()) as Compatibility;
      setHealth(healthBody);
      setCompatibility(compatibilityBody);
    } catch (caught) {
      setHealth(null);
      setCompatibility(null);
      setError(errorText(caught));
    }
  }

  return (
    <main className="mx-auto flex min-h-screen max-w-xl flex-col justify-center gap-4 px-6">
      <p className="text-sm tracking-widest text-amber-900">桌面 APP</p>
      <h1 className="text-3xl font-semibold">律所办案</h1>
      <p className="text-stone-600">客户端 {CLIENT_VERSION}</p>
      <label className="flex flex-col gap-2 text-stone-600">
        服务地址
        <input
          className="rounded-lg border border-stone-300 bg-white px-3 py-2 text-stone-900"
          value={serviceUrl}
          placeholder="https://firm.example"
          autoCapitalize="off"
          autoCorrect="off"
          spellCheck={false}
          onChange={(event) => updateServiceUrl(event.target.value)}
        />
      </label>
      <p className="text-sm text-stone-500">
        地址保存在这台电脑上。开发构建可以填写另一台电脑上的 http 服务。正式版本只接受 https。
      </p>
      <button
        className="w-fit rounded-lg bg-stone-800 px-4 py-2 text-stone-50"
        type="button"
        onClick={() => void connect()}
      >
        连接本所服务
      </button>
      {error ? <p className="text-red-800">{error}</p> : null}
      {health ? (
        <dl className="grid grid-cols-[8rem_1fr] gap-2 rounded-xl border border-stone-300 bg-white p-4">
          <dt>服务版本</dt>
          <dd>{health.service_version}</dd>
          <dt>数据库</dt>
          <dd>{health.database}</dd>
          <dt>客户端兼容</dt>
          <dd>{compatibility?.compatible ? "可以写入" : "需要升级后才能写入"}</dd>
        </dl>
      ) : null}
      <p className="text-sm text-stone-500">此窗口不展示案件内容。通知也不会带出案名或正文。</p>
    </main>
  );
}
