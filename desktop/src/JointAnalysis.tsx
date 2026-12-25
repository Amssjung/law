import { useEffect, useRef, useState } from "react";
import { apiRequest, detailOf } from "@/api";
import { ReviewMemory, scopeNames } from "@/ReviewMemory";

type Candidate = {
  material_id: number;
  material_version: number;
  page_number: number;
  candidate: string;
  support_quote: string;
  unknown: string;
  next_step: string;
  occurred_on: string | null;
  source_offset?: number;
  observed?: { anchor: string; uncertain: boolean; fields: { kind: string; value: string }[] };
};

type Report = {
  sources: [number, number][];
  uncovered: [number, number][];
  batches?: { name: string; count: number; unresolved: number; anchors: string[]; dates: string[];
    sources: { material: number; version: number; page: number; start: number; end: number; cited: boolean }[];
  }[];
  assessments: Record<number, string>;
  versions: Record<number, number>;
  issues: { id: number; title: string; evidence: {
    id: number; material: number; version: number; page: number; supports: boolean; scope: string; limitation: string;
  }[] }[];
  objections: { material: number; version: number; page: number; offset: number; quote: string;
    level: string; kind: string; question: string; impact: string; cited: string[] }[];
  counterpoints?: { material: number; version: number; page: number; offset: number; quote: string;
    scope: string; challenge: string; exception: string; check: string }[];
  limitation: string;
  decision: string;
  follow_up: string;
};

type ReviewIndex = Record<"opposed" | "pending" | "retain" | "supplement", number[]>;

type Analysis = {
  report?: Report;
  reading?: { preference: string | null; reminders: {
    scope: keyof typeof scopeNames; text: string; count?: number; issue?: number;
  }[] };
  id: number;
  revision: number;
  status: string;
  reason: string;
  simulated: boolean;
  steps: { name: string; status: string; attempts: number; reason: string }[];
  branches?: Record<string, Candidate[]>;
  summary?: { pages: number; unresolved: number; counts: Record<string, number>; positions?: string[]; review?: ReviewIndex };
};

const names: Record<string, string> = {
  fact_extract: "所选页事实", timeline: "当前材料时间线", summary: "汇总",
  original_check: "独立回查原文", issue_review: "争点证据复核", reconcile: "对照异议",
};
const scopes: Record<string, string> = { payment: "付款", quality: "质量", delivery: "交付", other: "其他" };

const dispositions: Record<string, string> = { pending: "待核", retain: "保留分歧", supplement: "建议补证" };

function ReviewOverview({ report, index, prefix }: { report: Report; index: ReviewIndex; prefix: string }) {
  function group(key: keyof ReviewIndex, label: string) {
    const ids = index[key];
    return <div className="flex flex-wrap items-center gap-1.5">
      <span>{label} {ids.length} 项</span>
      {ids.map(id => <button key={id} type="button" className="rounded border border-stone-300 bg-white px-2 py-1"
        aria-label={label + "，查看核对意见 " + id} onClick={() => {
          const target = document.getElementById(prefix + id);
          target?.focus({ preventScroll: true });
          target?.scrollIntoView({ block: "center" });
        }}>#{id}</button>)}
    </div>;
  }
  return <section aria-label="异议汇总" className="mt-3 space-y-2 rounded-lg border border-stone-300 bg-white p-3">
    <h4 className="font-semibold">异议汇总 · 原文异议 {report.objections.length} 项 · 反方问题 {report.counterpoints?.length ?? 0} 项</h4>
    {index.opposed.length > 0 && <div className="rounded bg-amber-50 p-2 text-amber-950">
      {group("opposed", "反对直接采信")}
      <p>主分析引文未覆盖这些原句。对应编号也保留在下方人工意见中。</p>
    </div>}
    {group("pending", dispositions.pending)}
    {group("retain", dispositions.retain)}
    {group("supplement", dispositions.supplement)}
    <p className="text-stone-600">选择编号查看原句和处理意见。建议补证仍需人工跟进。</p>
  </section>;
}

function ProfessionalReview({ report, positions, choose, prefix }: {
  report: Report; positions?: string[]; choose?: (i: number, code: string) => void; prefix: string;
}) {
  function decision(i: number) {
    if (!positions) return null;
    return choose ? <label>核对意见 {i + 1} · <select className={button} value={positions[i]}
      onChange={event => choose(i, event.target.value)}>
      {Object.entries(dispositions).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
    </select></label> : <p className="font-medium">核对意见 {i + 1} · {dispositions[positions[i]]}</p>;
  }
  return <section aria-label="专业复核" className="mt-3 space-y-2 rounded border border-stone-300 bg-white p-3 break-words">
    <h4 className="font-semibold">第三层 · 争点、证据与风险</h4>
    <p>{report.limitation}</p>
    {!report.issues.length && <p>暂无登记争点，无法评价证据是否充分。请补充待证事项和正反依据。</p>}
    {report.issues.map(issue => <article key={issue.id} className="space-y-1 border-t pt-2">
      <h5 className="font-medium">{issue.title}</h5>
      {issue.evidence.map(e => <p key={e.id}>{e.supports ? "登记为支持" : "登记为不支持"} · {scopes[e.scope] ?? "范围待核"}
        {" · "}材料 {e.material} 第 {e.version} 版 第 {e.page} 页 · {e.limitation || "局限待核"}</p>)}
      <p className="text-amber-900">{report.assessments[issue.id]}</p>
    </article>)}
    <h5 className="border-t pt-2 font-semibold">独立复核与保留意见</h5>
    {!report.objections.length && <p>规则未发现明确差异，仍需人工查漏。</p>}
    {report.objections.map((r, i) => <article key={i} id={prefix + (i + 1)} tabIndex={-1} className="rounded bg-amber-50 p-2 text-amber-950 focus:outline-2">
      <p className="font-medium">{r.level} · {r.kind}</p>
      <p>材料 {r.material} 第 {r.version} 版 第 {r.page} 页 · 第 {r.offset + 1} 字起</p>
      <blockquote className="my-1 border-l-2 pl-2 whitespace-pre-wrap">{r.quote}</blockquote>
      {r.cited.length > 0 && <p>整句引文见{r.cited.map(role => names[role]).join("、")}</p>}
      <p>{r.impact}{r.question}</p>
      {decision(i)}
    </article>)}
    {report.counterpoints && <>
      <h5 className="border-t pt-2 font-semibold">反方复核 · 供讨论的假设</h5>
      <p>以下问题由核对清单触发。假设和例外均未核实，不计入案件事实。未选择的意见保留为待核。</p>
      {!report.counterpoints.length && <p>本次未触发预设问题，请另查可能的反证。</p>}
      {report.counterpoints.map((item, i) => <article key={i} id={prefix + (report.objections.length + i + 1)} tabIndex={-1}
        className="space-y-1 rounded bg-stone-50 p-2 focus:outline-2">
        <p>材料 {item.material} 第 {item.version} 版 第 {item.page} 页 · 第 {item.offset + 1} 字起</p>
        <blockquote className="border-l-2 pl-2 whitespace-pre-wrap">{item.quote}</blockquote>
        <p className="font-medium">{item.scope}，{item.challenge}</p>
        <p>{item.exception}</p><p>{item.check}</p>
        {decision(report.objections.length + i)}
      </article>)}
    </>}
    <h5 className="border-t pt-2 font-semibold">结论边界与后续任务</h5>
    <p>可定位原文和已登记的证据关系。事实真伪、适用法律及责任仍待判断。</p>
    <p>{report.decision}</p>
    <p>{report.follow_up}</p>
  </section>;
}
const states: Record<string, string> = {
  active: "处理中", review: "等待核对", complete: "已汇总", cancelled: "已取消", failed: "未完成",
  stale: "已失效", waiting: "等待前置步骤", ready: "排队中", running: "分析中", done: "已完成",
};
const button = "rounded-lg border border-stone-400 px-3 py-2 text-sm disabled:opacity-50";

export function JointAnalysis({ base, token, matterId, materialId, page }: {
  base: string; token: string; matterId: number; materialId: string; page: string;
}) {
  const [run, setRun] = useState<Analysis | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);
  const [draft, setDraft] = useState<{ key: string; values: string[] }>();
  const key = [matterId, run?.id, run?.revision].join("/");
  const prefix = "review-" + matterId + "-" + run?.id + "-";
  const positions = run?.status === "review" && run.report
    ? (draft?.key === key ? draft.values
      : Array<string>(run.report.objections.length + (run.report.counterpoints?.length ?? 0)).fill("pending"))
    : run?.summary?.positions;
  const sequence = useRef(0);
  const intent = useRef<{ id: string; focus: string } | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const path = `/api/v1/matters/${matterId}/analysis/`;
  const active = run?.status === "active" || run?.status === "review";

  async function sync(action?: "start" | "review" | "cancel", mode: "basic" | "team" = "basic") {
    window.clearTimeout(timer.current);
    const current = ++sequence.current;
    if (action) setBusy(true);
    const focus = `${mode}/${materialId}/${page}`;
    if (action === "start" && intent.current?.focus !== focus) {
      intent.current = { id: crypto.randomUUID(), focus };
    }
    const body = action === "start"
      ? { action, mode, request_id: intent.current?.id, material_id: Number(materialId), page: Number(page) }
      : { action, run_id: run?.id, revision: run?.revision, ...(action === "review" ? { positions } : {}) };
    const result = await apiRequest(base, path, token, {
      ...(action ? { method: "POST", body: JSON.stringify(body) } : {}),
      signal: AbortSignal.timeout(12000),
    });
    if (sequence.current !== current) return;
    setBusy(false);
    if (!result.ok) {
      setRun(null);
      setError(detailOf(result.body));
      if (result.status !== 0) intent.current = null;
      return;
    }
    const next = result.body.run as Analysis | null;
    setError("");
    setRun(next);
    if (next) intent.current = null;
    if (next && ["active", "review", "complete"].includes(next.status)) {
      timer.current = window.setTimeout(() => void sync(), next.status === "active" ? 1800 : 10000);
    }
  }

  useEffect(() => {
    setRun(null);
    setDraft(undefined);
    setBusy(true);
    intent.current = null;
    void sync();
    const refreshReading = () => { void sync(); };
    const refreshRelations = () => {
      setRun(null);
      setDraft(undefined);
      setBusy(true);
      void sync();
    };
    window.addEventListener("law-relations-changed", refreshRelations);
    window.addEventListener("law-reading-changed", refreshReading);
    return () => {
      ++sequence.current;
      window.clearTimeout(timer.current);
      window.removeEventListener("law-relations-changed", refreshRelations);
      window.removeEventListener("law-reading-changed", refreshReading);
    };
  }, [base, token, matterId]);

  return (
    <div className="rounded-lg border border-stone-300 bg-stone-50 p-3 text-sm" aria-label="联合分析">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="mr-auto font-semibold">联合分析{run ? ` · ${states[run.status]}` : ""}</h3>
        {run?.simulated && <span>模拟结果</span>}
        <button type="button" className={button} disabled={busy} onClick={() => void sync()}>刷新进度</button>
        {!active && !error && <button type="button" className={button}
          disabled={busy || !materialId || !Number.isInteger(Number(page)) || Number(page) < 1}
          onClick={() => void sync("start")}>发起联合分析</button>}
        {!active && !error && <button type="button" className={button}
          disabled={busy || !materialId || !Number.isInteger(Number(page)) || Number(page) < 1}
          onClick={() => void sync("start", "team")}>发起多角色分析</button>}
        {active && <button type="button" className={button} disabled={busy} onClick={() => void sync("cancel")}>取消分析</button>}
      </div>
      {error ? <p role="alert" className="mt-2 text-red-800">{error} 请刷新进度后再操作。</p> : null}
      {!run && !error && <p className="mt-2 text-stone-600">选择材料和页码。多角色分析将分批整理时间线、独立回查原文，等你核对后再汇总。</p>}
      {run && <div className="mt-2 flex flex-wrap gap-x-5 gap-y-1" role="status">
        {run.steps.map(step => <span key={step.name}>
          {names[step.name] ?? step.name.replace("timeline_", "时间线批次 ").replace("fact_", "所选页事实分段 ")} · {states[step.status]}{step.attempts ? `（第 ${step.attempts} 次）` : ""}
          {step.reason && ` · ${step.reason}`}
        </span>)}
      </div>}
      {run?.reason && <p className="mt-2 text-amber-900">{run.reason}</p>}
      {run?.status === "stale" && <p className="mt-2">请核对当前材料和页码，重新发起分析。新一轮将重读原页，需重新核对意见。</p>}
      {run?.summary && <p className="mt-3 font-medium">输入 {run.summary.pages} 页，事实候选 {run.summary.counts.fact_extract} 条，
        时间线候选 {run.summary.counts.timeline} 条，其中 {run.summary.unresolved} 条带待核提示。</p>}
      {run?.report && run.summary?.review && <ReviewOverview report={run.report} index={run.summary.review} prefix={prefix} />}
      <ReviewMemory key={matterId} base={base} token={token} matterId={matterId}
        source={run?.status === "complete" ? run : undefined} />
      {run?.branches && <>
        {run.reading && <aside className="mt-2 space-y-1 rounded border border-teal-200 bg-teal-50 p-3" aria-label="阅读与核对提示">
          {run.reading.preference && <p>私人阅读偏好 · {run.reading.preference === "quote_first" ? "原文在前" : "候选在前"}</p>}
          {run.reading.reminders.map((tip, i) => <p key={i}>
            {scopeNames[tip.scope]}{tip.issue && " · 争点 #" + tip.issue}
            {tip.count && " · 已标记 " + tip.count + " 轮"} · {tip.text}
          </p>)}
          <p className="text-xs text-teal-900">仅供核对，不作为事实或法律依据。</p>
        </aside>}
        <p className="mt-2 text-amber-900">仅供审核。汇总会保留不同意见，不会登记事实、核销或对外发送。</p>
        {run.report && run.report.uncovered.length > 0 && <p className="mt-2 text-amber-900">
          时间线未引用下列页面，请回查原文。{run.report.uncovered.map(([id, num]) =>
            "材料 " + id + " 第 " + num + " 页").join("、")}
        </p>}
        {run.report && <details className="mt-2">
          <summary className="cursor-pointer">本轮逐页清单 · 共 {run.report.sources.length} 页</summary>
          {run.report.sources.map(([id, num]) => <p key={id + "/" + num}>
            材料 {id} 第 {run.report!.versions[id]} 版 第 {num} 页
          </p>)}
        </details>}
        {run.report?.batches?.length ? <details className="mt-2">
          <summary className="cursor-pointer">分批摘要 · 共 {run.report.batches.length} 批</summary>
          <p className="mt-1 text-stone-600">仅整理引文中的日期和编号。未引用段落需另查，引用不等于核实。</p>
          {run.report.batches.map((batch, i) => <article key={batch.name} className="mt-2 border-l-2 pl-3 break-words">
            <h5 className="font-medium">第 {i + 1} 批 · {batch.count} 条时间线候选 · {batch.unresolved} 条待核提示</h5>
            {batch.anchors.length > 0 && <p>编号或主体线索 · {batch.anchors.join("、")}</p>}
            {batch.dates.length > 0 && <p>原句日期 · {batch.dates.join("、")}</p>}
            {batch.sources.map(s => <p key={s.material + "/" + s.page + "/" + s.start}
              className={s.cited ? "text-stone-600" : "text-amber-900"}>
              材料 {s.material} 第 {s.version} 版 第 {s.page} 页 · 第 {s.start + 1}–{s.end} 字 · {s.cited ? "有引文" : "未引用，请回查"}
            </p>)}
          </article>)}
        </details> : null}
        <div className="mt-3 grid gap-3 md:grid-cols-2">
          {Object.entries(run.branches).map(([name, rows]) => <div key={name}>
            <h4 className="font-medium">{run.report && (name === "fact_extract" ? "第一层 · " : "第二层 · ")}{names[name]}</h4>
            {rows.map((item, index) => <div key={index} className="mt-2 rounded border border-stone-200 bg-white p-3 break-words">
              {run.reading?.preference !== "quote_first" && <p>{item.occurred_on} {item.candidate}</p>}
              <p className="mt-1 text-stone-600">材料 {item.material_id} · 第 {item.material_version} 版 · 第 {item.page_number} 页
                {item.source_offset !== undefined && <> · 第 {item.source_offset + 1} 字起</>}</p>
              {item.observed?.anchor && <p>原句线索 · {item.observed.anchor}</p>}
              {item.observed?.fields.map((field, i) => <p key={i}>{field.kind} · {field.value}</p>)}
              {item.observed?.uncertain && <p className="text-amber-900">含条件、不确定措辞或模板，请回查上下文。</p>}
              <blockquote className="my-2 border-l-2 pl-2 whitespace-pre-wrap">{item.support_quote}</blockquote>
              {run.reading?.preference === "quote_first" && <p>{item.occurred_on} {item.candidate}</p>}
              {item.unknown && <p className="text-amber-900">待核：{item.unknown}</p>}
              <p>{item.next_step}</p>
            </div>)}
          </div>)}
        </div>
        {run.report && <ProfessionalReview report={run.report} positions={positions} prefix={prefix}
          choose={run.status === "review" && positions ? (index, code) => {
            if (!busy) setDraft({ key, values: positions.map((value, i) => i === index ? code : value) });
          } : undefined} />}
        {run.report && <button type="button" className={button + " mt-2"}
          onClick={() => window.dispatchEvent(new CustomEvent("law-review-inquiries", { detail: matterId }))}>
          重新阅卷并查看推演与追问</button>}
        {run.status === "review" && <button type="button" disabled={busy} className={button + " mt-3"}
          onClick={() => void sync("review")}>{run.report ? "已核对候选和异议，请汇总" : "已核对两路候选，请汇总"}</button>}
      </>}
    </div>
  );
}
