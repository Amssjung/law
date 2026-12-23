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
};

type Report = {
  sources: [number, number][];
  uncovered: [number, number][];
  assessments: Record<number, string>;
  versions: Record<number, number>;
  issues: { id: number; title: string; evidence: {
    id: number; material: number; version: number; page: number; supports: boolean; scope: string; limitation: string;
  }[] }[];
  objections: { material: number; version: number; page: number; offset: number; quote: string;
    level: string; kind: string; question: string; impact: string; cited: string[] }[];
  limitation: string;
  decision: string;
  follow_up: string;
};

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
  summary?: { pages: number; unresolved: number; counts: Record<string, number> };
};

const names: Record<string, string> = {
  fact_extract: "所选页事实", timeline: "当前材料时间线", summary: "汇总",
  original_check: "独立回查原文", issue_review: "争点证据复核", reconcile: "对照异议",
};
const scopes: Record<string, string> = { payment: "付款", quality: "质量", delivery: "交付", other: "其他" };

function ProfessionalReview({ report }: { report: Report }) {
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
    {report.objections.map((r, i) => <article key={i} className="rounded bg-amber-50 p-2 text-amber-950">
      <p className="font-medium">{r.level} · {r.kind}</p>
      <p>材料 {r.material} 第 {r.version} 版 第 {r.page} 页 · 第 {r.offset + 1} 字起</p>
      <blockquote className="my-1 border-l-2 pl-2 whitespace-pre-wrap">{r.quote}</blockquote>
      {r.cited.length > 0 && <p>整句引文见{r.cited.map(role => names[role]).join("、")}</p>}
      <p>{r.impact}{r.question}</p>
    </article>)}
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
      : { action, run_id: run?.id, revision: run?.revision };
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
    setBusy(true);
    intent.current = null;
    void sync();
    const refreshReading = () => { void sync(); };
    window.addEventListener("law-reading-changed", refreshReading);
    return () => {
      ++sequence.current;
      window.clearTimeout(timer.current);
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
          {names[step.name] ?? step.name.replace("timeline_", "时间线批次 ")} · {states[step.status]}{step.attempts ? `（第 ${step.attempts} 次）` : ""}
          {step.reason && ` · ${step.reason}`}
        </span>)}
      </div>}
      {run?.reason && <p className="mt-2 text-amber-900">{run.reason}</p>}
      {run?.summary && <p className="mt-3 font-medium">输入 {run.summary.pages} 页，事实候选 {run.summary.counts.fact_extract} 条，
        时间线候选 {run.summary.counts.timeline} 条，其中 {run.summary.unresolved} 条带待核提示。</p>}
      <ReviewMemory key={matterId} base={base} token={token} matterId={matterId}
        source={run?.status === "complete" ? run : undefined} />
      {run?.branches && <>
        {run.reading && <aside className="mt-2 space-y-1 rounded border border-teal-200 bg-teal-50 p-3" aria-label="阅读与核对提示">
          {run.reading.preference && <p>私人阅读偏好 · {run.reading.preference === "quote_first" ? "原文在前" : "候选在前"}</p>}
          {run.reading.reminders.map((tip, i) => <p key={i}>
            {scopeNames[tip.scope]}{tip.issue && " · 争点 #" + tip.issue}
            {tip.count && " · 已标记 " + tip.count + " 轮，重复 " + (tip.count - 1) + " 次"} · {tip.text}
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
        <div className="mt-3 grid gap-3 md:grid-cols-2">
          {Object.entries(run.branches).map(([name, rows]) => <div key={name}>
            <h4 className="font-medium">{run.report && (name === "fact_extract" ? "第一层 · " : "第二层 · ")}{names[name]}</h4>
            {rows.map((item, index) => <div key={index} className="mt-2 rounded border border-stone-200 bg-white p-3 break-words">
              {run.reading?.preference !== "quote_first" && <p>{item.occurred_on} {item.candidate}</p>}
              <p className="mt-1 text-stone-600">材料 {item.material_id} · 第 {item.material_version} 版 · 第 {item.page_number} 页</p>
              <blockquote className="my-2 border-l-2 pl-2 whitespace-pre-wrap">{item.support_quote}</blockquote>
              {run.reading?.preference === "quote_first" && <p>{item.occurred_on} {item.candidate}</p>}
              {item.unknown && <p className="text-amber-900">待核：{item.unknown}</p>}
              <p>{item.next_step}</p>
            </div>)}
          </div>)}
        </div>
        {run.report && <ProfessionalReview report={run.report} />}
        {run.report && <button type="button" className={button + " mt-2"}
          onClick={() => window.dispatchEvent(new CustomEvent("law-review-inquiries", { detail: matterId }))}>
          重新阅卷并查看推演与追问</button>}
        {run.status === "review" && <button type="button" disabled={busy} className={button + " mt-3"}
          onClick={() => void sync("review")}>{run.report ? "已核对候选和异议，请汇总" : "已核对两路候选，请汇总"}</button>}
      </>}
    </div>
  );
}
