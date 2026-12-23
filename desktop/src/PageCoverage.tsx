import { useState } from "react";

export type StoredPage = {
  page_number: number;
  text: string;
  status: string;
  label?: string;
  reason?: string;
  rows?: { line: number; columns: number }[];
  possible_continuation?: number | null;
  ocr?: { text: string; score: number } | null;
};

export type Coverage = {
  expected: number | null;
  stored: number;
  extracted: number;
  check: number;
  reused: number;
  job: string;
  error: string;
  can_retry: boolean;
};

const button = "rounded-lg border border-stone-400 bg-white px-3 py-2 text-sm disabled:opacity-50";

export function PageCoverage({ coverage, pages, locate, refresh, retry }: {
  coverage?: Coverage;
  pages: StoredPage[];
  locate?: (n: number) => void;
  refresh: () => void;
  retry: () => Promise<void>;
}) {
  const [issuesOnly, setIssuesOnly] = useState(false);
  const [sending, setSending] = useState(false);
  const pending = coverage && ["pending", "running"].includes(coverage.job);
  const filtered = issuesOnly && coverage?.check ? pages.filter(p => p.status !== "extracted") : pages;
  return <section aria-label="逐页覆盖清单" className="flex min-w-0 flex-col gap-2 text-sm">
    {coverage && <div className="rounded-lg border border-stone-300 bg-stone-50 p-3">
      <h4 className="font-semibold">逐页覆盖清单</h4>
      <p className="mt-1">原件 {coverage.expected ?? "页数待核"}{coverage.expected != null && " 页"} · 已提取 {coverage.extracted} 页 · 待核 {coverage.check} 页</p>
      <p className="mt-1 text-stone-600">复用 {coverage.reused} 页。提取页数不代表已读懂全部内容。</p>
      {pending && <p role="status">正在排队或解析，完成后请刷新清单。</p>}
      {coverage.error && <p role="alert" className="text-red-800">{coverage.error}，请核对原件。</p>}
      <div className="mt-2 flex flex-wrap items-center gap-2">
        {coverage.check > 0 && <button type="button" className={button} onClick={() => setIssuesOnly(!issuesOnly)}>
          {issuesOnly ? "显示全部页" : "只看待核页"}
        </button>}
        <button type="button" className={button} onClick={refresh}>刷新清单</button>
        {coverage.can_retry && <button type="button" className={button} disabled={sending} onClick={async () => {
          setSending(true);
          try { await retry(); } finally { setSending(false); }
        }}>补算缺口</button>}
      </div>
    </div>}
    <div className="flex max-h-[36rem] flex-col gap-2 overflow-auto">
      {filtered.map(page => <article key={page.page_number} className="rounded-lg border border-stone-200 p-3">
        <div className="flex flex-wrap items-center justify-between gap-1">
          <p className={page.status === "extracted" ? "" : "font-medium text-amber-900"}>
            第 {page.page_number} 页 · {page.label ?? (page.status === "extracted" ? "已提取" : "待核")}
          </p>
          {locate && page.reason !== "count" && <button className={button} type="button" onClick={() => locate(page.page_number)}>
            查看原件第 {page.page_number} 页
          </button>}
        </div>
        {!!page.rows?.length && <p className="mt-1 text-stone-600">
          {page.possible_continuation && <>疑似接第 {page.possible_continuation} 页，需核对表头和单位。 </>}
          表格位置（提取文本）{page.rows.map(r => `第 ${r.line} 行 · ${r.columns} 列`).join("、")}
        </p>}
        {page.text && <pre className="mt-2 whitespace-pre-wrap break-words">{page.text}</pre>}
        {page.ocr?.text && <div className="mt-2 rounded-md bg-amber-50 p-2 text-amber-950">
          <p>OCR 候选 · 最低行分数 {page.ocr.score.toFixed(3)} · 请对照原件，不能直接作为引文</p>
          <pre className="mt-1 whitespace-pre-wrap break-words">{page.ocr.text}</pre>
        </div>}
        {!page.text && !page.ocr?.text && <p className="mt-2 text-stone-600">这一页没有可提取的文字。</p>}
      </article>)}
    </div>
  </section>;
}
