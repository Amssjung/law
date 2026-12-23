import { useEffect, useRef, useState } from "react";
import { apiRequest, detailOf } from "@/api";
import { Inquiries, type InquiryReport, type Reply } from "@/Inquiries";
import { LegalReview, type LegalQuery, type LegalReport } from "@/LegalReview";

type FileInfo = { id: number; name: string; version: number; stored: number; expected: number | null; status: string };
type Page = {
  material_id: number; page: number; version: number; reason: string; reused: boolean;
  continuation: number | null; table_rows: number; count: number; templates: number; long_line: boolean;
};
type Excerpt = {
  material_id: number; page: number; version: number; offset: number; quote: string; uncertain: boolean;
  roles: { role: string; name: string }[]; mentions: string[]; fields: { kind: string; value: string }[];
};
type Report = {
  legal?: LegalReport;
  inquiries?: InquiryReport;
  files: FileInfo[]; pages: Page[]; complete: boolean; scanned: number; excerpts: Excerpt[];
  timeline: { label: string; raw: string; index: number }[];
  differences: { kind: string; anchor: string; question: string; variants: { index: number; value: string }[] }[];
  amounts: { id: number; label: string; amount: string; currency: string; source: number | null; page: number | null; basis: number[] }[];
};

const button = "rounded-lg border border-stone-300 bg-white px-3 py-2 disabled:opacity-50";
const tabs = ["差异待核", "主体线索", "时间线", "账款记录", "逐页清单", "全部摘录"] as const;
const batch = 20;

function ReviewBody({ report }: { report: Report }) {
  const [tab, setTab] = useState<typeof tabs[number]>("差异待核");
  const [start, setStart] = useState(0);
  const [gaps, setGaps] = useState(false);
  const files = new Map(report.files.map(f => [f.id, f]));
  function location(row: Excerpt | Page) {
    return `${files.get(row.material_id)?.name} #${row.material_id} · 第 ${row.version} 版 · 第 ${row.page} 页`;
  }
  function quote(row: Excerpt) {
    return <div className="grid gap-1 break-words border-l-2 border-stone-300 pl-3">
      <p className="text-xs text-stone-600">{location(row)} · 第 {row.offset + 1} 字起</p>
      <blockquote className="whitespace-pre-wrap">{row.quote}</blockquote>
      {row.uncertain && <p className="text-amber-800">待核摘录，未据此判定差异。</p>}
    </div>;
  }
  const subjects = report.excerpts.filter(row => row.roles.length || row.mentions.length);
  const pages = gaps ? report.pages.filter(row => row.reason || row.long_line) : report.pages;
  const counts = [report.differences.length, subjects.length, report.timeline.length,
    report.amounts.length, pages.length, report.excerpts.length];
  const count = counts[tabs.indexOf(tab)];
  const end = start + batch;
  return <>
    <p className="font-medium">{files.size} 份当前材料 · 扫描 {report.scanned} 页 · 未完成 {report.pages.length - report.scanned} 页</p>
    {!report.complete && <p role="alert" className="text-amber-800">覆盖不完整，请核查缺页、待核页及尚未解析的材料。</p>}
    <p className="text-stone-600">以下为材料与关联线索，法源另行核验。未命中仍须核对原件，同名或同额不能证明是同一主体或交易。</p>
    <div className="flex flex-wrap gap-2">
      {tabs.map((name, i) => <button key={name} type="button" aria-pressed={tab === name}
        className={tab === name ? "rounded-lg bg-stone-800 px-3 py-2 text-white" : button}
        onClick={() => { setStart(0); setTab(name); }}>{name} · {counts[i]}</button>)}
    </div>
    {tab === "逐页清单" && <>
      <div className="max-h-36 overflow-auto">
        {report.files.map(f => <p key={f.id}>{f.name} #{f.id} · 第 {f.version} 版 · 已存 {f.stored} 页 · 应有 {f.expected ?? "未知"} 页
          {f.status !== "parsed" && " · 请核对解析状态"}</p>)}
      </div>
      <label><input type="checkbox" checked={gaps} onChange={e => { setGaps(e.target.checked); setStart(0); }} /> 只看待核页和长行</label>
    </>}
    {tab === "主体线索" && <p>逐条保留原文中的称谓和名称。请核对授权、登记信息和交易编号。</p>}
    {tab === "时间线" && <p>按明确日期排序，缺年份和无效日期单列在末尾。日期提及不代表事件已发生。</p>}
    {tab === "账款记录" && <p>仅列可追溯的现有业务记录。陈述、收入、核算及和解分别核对，本次阅卷不执行抵扣。</p>}
    {!count && <p>此栏暂无可列项目。</p>}
    <div className="grid max-h-96 gap-3 overflow-auto" key={tab + start + String(gaps)}>
      {tab === "差异待核" && report.differences.slice(start, end).map((d, i) =>
        <article key={i} className="grid gap-2 rounded-lg border border-amber-200 bg-white p-3">
          <h4 className="font-semibold">{d.kind} · {d.anchor || "关联范围待核"}</h4>
          <p className="text-amber-900">{d.question}</p>
          {d.variants.map((v, j) => <div key={j}><p className="font-medium">{v.value}</p>{quote(report.excerpts[v.index])}</div>)}
        </article>)}
      {tab === "主体线索" && subjects.slice(start, end).map((row, i) =>
        <article key={i}><p>{[...row.roles.map(r => r.role + " · " + r.name), ...row.mentions].join(" / ")}</p>{quote(row)}</article>)}
      {tab === "时间线" && report.timeline.slice(start, end).map((t, i) =>
        <article key={i}><p className="font-medium">{t.label} · 原文 {t.raw}</p>{quote(report.excerpts[t.index])}</article>)}
      {tab === "账款记录" && report.amounts.slice(start, end).map((a, i) =>
        <article key={i}><p>{a.label} #{a.id} · {a.amount} {a.currency}</p>
          {a.source && <p>材料 #{a.source} · 第 {a.page} 页</p>}
          {!!a.basis.length && <p>依据记录 #{a.basis.join("、#")}</p>}</article>)}
      {tab === "逐页清单" && pages.slice(start, end).map((p, i) =>
        <article key={i}><p>{location(p)}</p><p className={p.reason ? "text-amber-800" : "text-stone-600"}>
          {p.reason || "已扫描"} · {p.count} 条摘录{p.reused && " · 复用解析"}
          {!!p.templates && ` · ${p.templates} 段疑似模板待核`}{p.long_line && " · 长行切分处待核"}
          {!!p.table_rows && ` · 表格 ${p.table_rows} 行`}{p.continuation && ` · 疑似接第 ${p.continuation} 页`}</p></article>)}
      {tab === "全部摘录" && report.excerpts.slice(start, end).map((row, i) =>
        <article key={i}>{quote(row)}<p>{row.fields.map(f => f.kind + " · " + f.value).join(" / ")}</p></article>)}
    </div>
    {count > batch && <div className="flex items-center gap-3">
      <button type="button" className={button} disabled={!start} onClick={() => setStart(start - batch)}>上一组</button>
      {start + 1}–{Math.min(end, count)} / {count}
      <button type="button" className={button} disabled={end >= count} onClick={() => setStart(end)}>下一组</button>
    </div>}
  </>;
}

export function VolumeReview({ base, token, matterId }: { base: string; token: string; matterId: number }) {
  const [report, setReport] = useState<Report | null>(null);
  const [last, setLast] = useState<LegalQuery | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState("");
  const section = useRef<HTMLElement>(null);
  const request = useRef<AbortController | null>(null);
  const timer = useRef<number | undefined>(undefined);

  function clear() {
    request.current?.abort();
    window.clearTimeout(timer.current);
    setReport(null);
    setSelected("");
    setLast(null);
    setBusy(false);
    setError("");
  }

  useEffect(() => {
    clear();
    const open = (event: Event) => {
      if ((event as CustomEvent).detail === matterId) void read(undefined, undefined, true);
    };
    window.addEventListener("law-review-inquiries", open);
    window.addEventListener("blur", clear);
    document.addEventListener("visibilitychange", clear);
    return () => {
      request.current?.abort();
      window.clearTimeout(timer.current);
      window.removeEventListener("law-review-inquiries", open);
      window.removeEventListener("blur", clear);
      document.removeEventListener("visibilitychange", clear);
    };
  }, [base, token, matterId]);

  async function read(query?: LegalQuery, reply?: Reply, jump = false) {
    clear();
    const current = new AbortController();
    request.current = current;
    setBusy(true);
    const endpoint = reply ? "inquiries" : "volume-review";
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/${endpoint}/`, token, {
      ...(query || reply ? { method: "POST", body: JSON.stringify(query ?? reply) } : {}),
      signal: AbortSignal.any([current.signal, AbortSignal.timeout(60000)]),
    });
    if (current.signal.aborted) return;
    setBusy(false);
    if (!result.ok || !Array.isArray(result.body.pages)) {
      setError(detailOf(result.body));
      return;
    }
    setLast(query ?? null);
    setSelected(reply?.key ?? "");
    setReport(result.body as Report);
    if (jump || reply) window.requestAnimationFrame(() => {
      const root = section.current;
      (root?.querySelector('[aria-label="情境推演与追问"]') ?? root)?.scrollIntoView({ block: "start" });
    });
    timer.current = window.setTimeout(clear, 60000);
  }

  return <section ref={section} aria-label="首轮阅卷" className="grid gap-3 rounded-lg border border-stone-300 bg-stone-50 p-3 text-sm">
    <div className="flex flex-wrap items-center gap-2">
      <h3 className="mr-auto font-semibold">首轮阅卷</h3>
      <button className={button} type="button" disabled={busy} onClick={() => void read()}>
        {busy ? "正在逐页核对…" : report ? "重新阅卷" : "开始阅卷"}
      </button>
      {(busy || report) && <button className={button} type="button" onClick={clear}>关闭阅卷</button>}
    </div>
    <p className="text-stone-600">范围为本案当前材料。报告仅供人工复核，离开窗口或一分钟后清除。</p>
    {error && <p role="alert">{error}</p>}
    {report && <ReviewBody report={report} />}
    {report && (report.legal ? <LegalReview data={report.legal} last={last} verify={query => void read(query)} /> :
      <p>服务未提供法源核验，专业分析待核。</p>)}
    {report?.inquiries && <Inquiries data={report.inquiries} selected={selected} choose={setSelected}
      send={reply => void read(undefined, reply)} />}
  </section>;
}
