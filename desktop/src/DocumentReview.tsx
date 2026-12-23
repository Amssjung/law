import { useEffect, useRef, useState } from "react";
import { apiRequest, detailOf } from "@/api";
import type { LegalQuery } from "@/LegalReview";

type Source = { label: string; source: string; text: string };
type Submission = { purpose: string; recipient: string; text: string; legal: LegalQuery | null };
type Report = Submission & {
  revision: number; basis: string; status: string; author: string; actor: string; until: string;
  title: string; recipient_name: string; instruction: string; source: string; locked: boolean;
  can_review: boolean; can_withdraw: boolean; edition: number | null;
  voucher: { id: number; authorizer: string; voucher: string; scope: string; valid_until: string } | null;
  paragraphs: { text: string; source: string }[];
  history: { id: number; action: string; submission: number | null; actor: string; time: string }[];
  cites: Source[]; citation: (Source & { context: string; conditions: string; dates: string }) | null;
  errors: string[]; warnings: string[]; disputes: string[]; rejected?: string[];
};
const states: Record<string, string> = {
  new: "尚未送审", submit: "待另一位律师复核", approve: "本版内部复核通过",
  stale: "旧复核已失效，请重新核对", blocked: "变更未通过，不能沿用旧复核",
  return: "已退回修改", withdraw: "已撤回",
};
const actions: Record<string, string> = {
  submit: "送审", approve: "内部复核", return: "退回", withdraw: "撤回", blocked: "核对未通过",
};
const button = "rounded-lg border border-stone-400 bg-white px-3 py-1.5 disabled:opacity-50";
const field = "min-w-0 rounded-md border border-stone-300 bg-white p-2";
const legalFields = [
  ["identifier", "法源标识"], ["locator", "原文位置"], ["version", "法源版本"],
  ["start", "起始日期"], ["end", "终止日期"], ["quote", "逐字引文"],
] as const;

function Editor({ report, send }: { report: Report; send: (action: string, values?: Submission) => void }) {
  const [values, setValues] = useState<Submission>({
    purpose: report.purpose, recipient: report.recipient, text: report.text, legal: report.legal,
  });
  const [edited, setEdited] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  function patch(change: Partial<Submission>) {
    setEdited(true);
    setValues(old => ({ ...old, ...change }));
    setConfirmed(false);
  }
  const { voucher, citation } = report;
  const { legal } = values;
  return <div className="grid min-w-0 gap-3 rounded-lg border border-stone-300 bg-stone-50 p-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <strong>{edited ? "本地修改未送审，不能沿用复核结论" : states[report.status]}</strong>
      <span className="text-xs text-stone-600">{report.source}</span>
    </div>
    <p>仅供内部核对，不会签约、发出或改变原方案。切换窗口或闲置 60 秒清除未提交内容。</p>
    {!edited && report.revision > 0 && <p className="text-stone-700">
      记录 #{report.revision} · 提交人 {report.author} · 最近操作人 {report.actor}
      {["submit", "approve"].includes(report.status) && <> · 仅限 {report.until} 当日有效</>}
    </p>}
    {report.history.length > 0 && <details>
      <summary className="cursor-pointer">最近处理记录（最多 20 条，仅供追溯）</summary>
      {report.history.map(event => <p key={event.id} className="text-stone-600">
        #{event.id} · {actions[event.action]}{event.submission && <> · 对应送审 #{event.submission}</>} · {event.actor} · {new Date(event.time).toLocaleString()}
      </p>)}
    </details>}
    {!edited && report.rejected && <div role="alert" className="rounded-md bg-red-50 p-2 text-red-900">
      {report.rejected.map((error, i) => <p key={i}>{error}</p>)}
      <p>未保存被拒正文。下方已回到方案原文。</p>
    </div>}
    {!edited && report.paragraphs.length > 0 && <article aria-label="送审稿预览" className="grid gap-3 rounded-md border bg-white p-4">
      <h4 className="text-center font-semibold">{report.title} · 内部草稿</h4>
      {report.paragraphs.map((p, index) => <div key={index}>
        <p className="whitespace-pre-wrap">{p.text}</p>
        <small className="text-stone-600">依据 · {p.source}</small>
      </div>)}
    </article>}
    <div className="grid gap-1 rounded-md border bg-white p-3">
      <strong>内部核对 · 方案原文 · {report.source}</strong>
      <blockquote className="whitespace-pre-wrap break-words">{report.text}</blockquote>
      <p>客户指示 · {report.instruction || "尚无指示"}</p>
      {voucher ? <p>凭证 #{voucher.id} · {voucher.voucher} · {voucher.authorizer} · {voucher.scope} · 有效至 {voucher.valid_until}</p>
        : <p className="text-amber-900">未见当前有效签约凭证。协商和签约须分别核实。</p>}
      {report.cites.map((cite, i) => <div className="mt-1 border-l-2 pl-2" key={i}>
        <p className="text-stone-600">{cite.label} · {cite.source}</p><p>{cite.text}</p>
      </div>)}
    </div>
    <fieldset className="grid min-w-0 gap-2" disabled={report.locked}>
      <legend className="mb-2 font-semibold">{edited ? "编辑待核稿" : report.title + " · 拟接收方 " + report.recipient_name}</legend>
      <div className="flex flex-wrap gap-2">
        <select className={field} aria-label="文书用途" value={values.purpose} onChange={e => patch({ purpose: e.target.value })}>
          <option value="discuss">协商说明</option><option value="sign">签约前条款核对</option>
        </select>
        <select className={field} aria-label="文书拟接收方" value={values.recipient} onChange={e => patch({ recipient: e.target.value })}>
          <option value="client">本案客户</option><option value="counterparty">本案相对方</option>
        </select>
      </div>
      <textarea aria-label="送审条款" className={field + " min-h-24"} maxLength={5000}
        value={values.text} autoComplete="off" spellCheck={false} onChange={e => patch({ text: e.target.value })} />
      {report.edition && <label><input type="checkbox" checked={!!legal} onChange={e => patch({ legal: e.target.checked ?
        { edition: report.edition!, jurisdictions: [""], start: "", end: "", identifier: "", locator: "", version: "", quote: "" } : null })} />
        附加法源引文 · 获准库 #{report.edition}</label>}
      {legal && <div className="grid gap-2 sm:grid-cols-2">
        <input aria-label="文书法域" placeholder="法域" className={field} value={legal.jurisdictions[0]}
          onChange={e => patch({ legal: { ...legal, jurisdictions: [e.target.value] } })} />
        {legalFields.map(([key, label]) => <label className="grid min-w-0 gap-1" key={key}>{label}
          <input className={field} type={key === "start" || key === "end" ? "date" : "text"} value={legal[key]}
            autoComplete="off" onChange={e => patch({ legal: { ...legal, [key]: e.target.value } })} />
        </label>)}
      </div>}
    </fieldset>
    {!edited && <>
      {citation && <div className="grid gap-1 rounded-md border bg-white p-3">
        <strong>{citation.label}</strong>
        <p>{citation.source} · {citation.dates}</p>
        <blockquote className="border-l-2 pl-2">{citation.text}</blockquote>
        <p>原文 · {citation.context}</p><p>适用条件 · {citation.conditions || "须人工核实"}</p>
      </div>}
      {report.errors.map((error, i) => <p key={"e" + i} className="font-semibold text-red-900">{error}</p>)}
      {report.disputes.map((issue, i) => <p key={"d" + i} className="text-amber-900">争议待核 · {issue}</p>)}
      {report.warnings.map((notice, i) => <p key={"w" + i} className="text-stone-700">轻微提示 · {notice}</p>)}
      {report.can_review && <label><input type="checkbox" checked={confirmed}
        onChange={e => setConfirmed(e.target.checked)} /> 已独立核对原文、数字、适用条件、授权范围和拟接收方</label>}
    </>}
    {!report.locked && <>
      <p className="text-xs text-stone-700">提交即暂停前次复核。正文不一致时须修订方案，重新取得指示及必要授权。内容按案件权限共享。</p>
      <div className="flex flex-wrap gap-2">
        {!edited && report.can_review && <>
          <button className={button} type="button" disabled={!confirmed} onClick={() => send("approve")}>通过本版内部复核</button>
          <button className={button} type="button" onClick={() => send("return")}>退回文书</button>
        </>}
        {!edited && report.can_withdraw && <button className={button} type="button" onClick={() => send("withdraw")}>撤回本版</button>}
        {(edited || !["submit", "approve"].includes(report.status)) &&
          <button className={button} type="button" disabled={!values.text.trim()}
            onClick={() => send("submit", { ...values, text: values.text.trim() })}>核对并提交新版本</button>}
      </div>
    </>}
  </div>;
}

export function DocumentReview({ base, token, id }: { base: string; token: string; id: number }) {
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  const timer = useRef<number | undefined>(undefined);
  function close() {
    generation.current++;
    window.clearTimeout(timer.current);
    setReport(null);
    setBusy(false);
    setError("");
  }
  function reset() {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(close, 60000);
  }
  useEffect(() => {
    close();
    window.addEventListener("blur", close);
    return () => {
      window.removeEventListener("blur", close);
      generation.current++;
      window.clearTimeout(timer.current);
    };
  }, [base, token, id]);

  async function request(action?: string, values?: Submission) {
    const key = ++generation.current;
    setReport(null);
    setBusy(true);
    setError("");
    reset();
    const result = await apiRequest(base, `/api/v1/decisions/${id}/document/`, token, action && report ? {
      method: "POST", body: JSON.stringify({ action, basis: report.basis, revision: report.revision, ...values }),
    } : {});
    if (key !== generation.current) return;
    setBusy(false);
    if (!result.ok) setError(detailOf(result.body));
    else setReport(result.body as unknown as Report);
  }
  return <section aria-label="方案文书复核" className="mt-3 grid gap-2 break-words" onInput={reset} onPointerDown={reset}>
    <div className="flex gap-2">
      <button type="button" className={button} disabled={busy} onClick={() => void request()}>
        {busy ? "正在核对…" : report ? "重新核验文书" : "文书草稿与独立复核"}
      </button>
      {(report || busy) && <button type="button" className={button} onClick={close}>关闭文书</button>}
    </div>
    {error && <p role="alert" className="text-red-900">{error}</p>}
    {report && <Editor report={report} send={(action, values) => void request(action, values)} />}
  </section>;
}
