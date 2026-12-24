import { useEffect, useRef, useState } from "react";
import { apiRequest, detailOf } from "@/api";

type Hit = {
  id: number; version: number; page: number | null; name: string; quote: string;
  offset: number; caution: boolean; template: boolean;
  duplicates?: { id: number; version: number; page: number | null; offset: number }[];
};
type Report = {
  results: Hit[]; complete: boolean; skipped: number; vector_used: boolean; notice: string;
};
const control = "rounded-lg border border-stone-300 bg-white px-3 py-2 disabled:opacity-50";

export function Retrieval({ base, token, matterId }: { base: string; token: string; matterId: number }) {
  const [scope, setScope] = useState("matter");
  const [mode, setMode] = useState("hybrid");
  const [query, setQuery] = useState("");
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const request = useRef<AbortController | null>(null);
  const timer = useRef<number | undefined>(undefined);

  function reset() {
    request.current?.abort();
    request.current = null;
    window.clearTimeout(timer.current);
    setReport(null);
    setError("");
    setBusy(false);
  }

  function clear() {
    reset();
    setQuery("");
  }

  useEffect(() => {
    clear();
    window.addEventListener("blur", clear);
    document.addEventListener("visibilitychange", clear);
    return () => {
      request.current?.abort();
      window.clearTimeout(timer.current);
      window.removeEventListener("blur", clear);
      document.removeEventListener("visibilitychange", clear);
    };
  }, [base, token, matterId]);

  async function search() {
    reset();
    const current = new AbortController();
    request.current = current;
    setBusy(true);
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/retrieve/`, token, {
      method: "POST", body: JSON.stringify({ query, scope, mode }),
      signal: AbortSignal.any([current.signal, AbortSignal.timeout(75000)]),
    });
    if (current.signal.aborted) return;
    setBusy(false);
    timer.current = window.setTimeout(clear, 60000);
    if (!result.ok || !Array.isArray(result.body.results)) {
      setError(result.status ? detailOf(result.body) : "检索超时或连接中断，请重新检索。");
      return;
    }
    setReport(result.body as Report);
  }

  return (
    <section aria-label="检索线索" className="grid gap-2 rounded-lg border border-stone-300 bg-stone-50 p-3 text-sm">
      <h3 className="font-semibold">检索线索</h3>
      <form className="flex flex-wrap gap-2" onSubmit={(event) => { event.preventDefault(); if (query.trim() && !busy) void search(); }}>
        <select className={control} aria-label="检索范围" value={scope} onChange={(e) => { clear(); setScope(e.target.value); }}>
          <option value="matter">本案当前材料</option>
          <option value="cards">获准复用的脱敏案例卡</option>
        </select>
        <select className={control} aria-label="检索方式" value={mode} onChange={(e) => { reset(); setMode(e.target.value); }}>
          <option value="hybrid">混合检索</option>
          <option value="exact">精确匹配</option>
          <option value="keyword">关键词</option>
          <option value="vector">本地向量</option>
        </select>
        <input className={control + " min-w-0 grow"} aria-label="检索内容" placeholder="输入主体、金额或争议问题"
          maxLength={128} autoComplete="off" spellCheck={false} value={query}
          onChange={(e) => { reset(); setQuery(e.target.value); }} />
        <button className={control} disabled={busy || !query.trim()}>{busy ? "检索中…" : "查找线索"}</button>
        <button type="button" className={control} onClick={clear}>清除检索</button>
      </form>
      <p className="text-stone-600">{scope === "matter" ? "只查已提取文本，命中与否均须核对原件。" : "仅供类案参考，不得用作本案事实。"}
        结果仅显示一分钟，离开窗口即清除。</p>
      {error && <p role="alert" className="text-red-700">{error}</p>}
      {report && <>
        {report.notice && <p className="text-amber-800">{report.notice}</p>}
        {report.vector_used && <p>已使用本地向量</p>}
        {!report.complete && <p className="text-amber-800">材料覆盖不完整，跳过 {report.skipped} 个待核页或空页。请另查缺页及解析状态。</p>}
        {!report.results.length && <p>当前范围未找到线索</p>}
        {report.results.map((hit) => (
          <article key={`${hit.id}/${hit.page}/${hit.offset}`} className="grid gap-1 break-words rounded-lg border border-stone-200 bg-white p-3">
            <h4 className="font-medium">{hit.name} · {hit.page === null ? "案例卡" : "材料"} #{hit.id} · 第 {hit.version} 版
              {hit.page !== null && ` · 第 ${hit.page} 页`} · 从第 {hit.offset + 1} 字起</h4>
            {hit.caution && <p className="text-amber-800">含否定或差异措辞，请与其他记录对照</p>}
            {hit.template && <p className="text-amber-800">可能是模板或说明，注意核实</p>}
            <blockquote className="whitespace-pre-wrap">{hit.quote}</blockquote>
            {hit.duplicates?.length ? <details>
              <summary className="cursor-pointer">另有 {hit.duplicates.length} 处相同原文，不能据此重复计证</summary>
              {hit.duplicates.map(d => <p key={d.id + "/" + d.page + "/" + d.offset}>
                {d.page === null ? "案例卡" : "材料"} #{d.id} · 第 {d.version} 版
                {d.page !== null && <> · 第 {d.page} 页</>} · 第 {d.offset + 1} 字起
              </p>)}
            </details> : null}
          </article>
        ))}
      </>}
    </section>
  );
}
