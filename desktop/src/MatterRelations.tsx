import { useEffect, useRef, useState } from "react";
import { apiRequest, detailOf } from "@/api";

type Party = "client" | "counterparty";
type EventRow = {
  key: string; payer: Party; recipient: Party; quote: string; state: string; purpose: string;
  amount: string; currency: string; material: number; version: number; page: number; start: number;
};
type View = {
  matter_id: number; revision: number; basis: string; client: string; counterparty: string;
  events: EventRow[]; selected: string[]; goal: string; goals: Record<string, string>;
  can_edit: boolean; stale: boolean; overflow: boolean;
};
type Props = { base: string; token: string; matterId: number };
const button = "rounded-lg border border-stone-400 px-3 py-2 text-sm disabled:opacity-50";

export function MatterRelations(props: Props) {
  const [open, setOpen] = useState(false);
  return <section aria-label="本案关系" className="rounded-lg border border-stone-300 p-3 text-sm">
    <button type="button" className="font-semibold" aria-expanded={open} onClick={() => setOpen(!open)}>
      {open ? "收起本案关系" : "核对本案关系"}</button>
    {open && <RelationEditor {...props} />}
  </section>;
}

function RelationEditor({ base, token, matterId }: Props) {
  const [view, setView] = useState<View>();
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState<{ goal: string; selected: string[] }>();
  const seq = useRef(0);
  const timer = useRef<number | undefined>(undefined);
  const choice = draft ?? view;

  async function sync(save = false) {
    window.clearTimeout(timer.current);
    const request = ++seq.current;
    const body = save && view && draft ? JSON.stringify({
      revision: view.revision, basis: view.basis, goal: draft.goal, selected: draft.selected,
    }) : undefined;
    if (save) setBusy(true);
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/relations/`, token, {
      method: body ? "POST" : "GET", body, signal: AbortSignal.timeout(12000),
    });
    if (request !== seq.current) return;
    setBusy(false);
    if (!result.ok || result.body.matter_id !== matterId) {
      setView(undefined);
      setDraft(undefined);
      setNotice(result.ok ? "案件不匹配，请重新打开。" : detailOf(result.body));
      window.dispatchEvent(new Event("law-relations-changed"));
      return;
    }
    const next = result.body as View;
    setView(next);
    if (save || !view || view.revision !== next.revision || view.basis !== next.basis ||
        view.stale !== next.stale || view.can_edit !== next.can_edit) {
      setDraft(undefined);
      setNotice(save ? "已保存，请重新核对受影响的分析。" : view ? "来源或权限已变化，请重新核对。" : "");
      if (save || view) window.dispatchEvent(new Event("law-relations-changed"));
    }
  }

  useEffect(() => {
    void sync();
    return () => { ++seq.current; window.clearTimeout(timer.current); };
  }, [base, token, matterId]);
  useEffect(() => {
    if (view && !busy) timer.current = window.setTimeout(() => void sync(), 10000);
    return () => window.clearTimeout(timer.current);
  }, [view, busy]);

  return <div className="mt-3 space-y-3 break-words">
    <div className="flex flex-wrap items-center gap-3">
      <button type="button" className={button} disabled={busy} onClick={() => void sync()}>刷新关系</button>
      {view && <span>案件 #{matterId} · 第 {view.revision} 版 · 已选 {view.selected.length} 条</span>}
    </div>
    {notice && <p role="status" className="text-amber-900">{notice}</p>}
    {view && choice && <>
      <p>委托方 · {view.client}　相对方 · {view.counterparty}</p>
      <p className="text-stone-600">仅识别原文明示双方全名的付款句。勾选后供多角色分析核对，不确认事实或授权。</p>
      {view.stale && <p role="alert" className="text-amber-900">旧版关系已失效，未沿用原目标和勾选。请对照当前材料重新核对。</p>}
      <label>本案目标 <select className={button} value={choice.goal} disabled={busy || !view.can_edit}
        onChange={e => setDraft({ goal: e.target.value, selected: choice.selected })}>
        <option value="">请选择核对目标</option>
        {Object.entries(view.goals).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select></label>
      {view.overflow && <p role="alert">候选超过 100 条，本次未采用任何线索。请分卷或人工核对。</p>}
      {!view.events.length && !view.overflow && <p>未识别到明确的双边付款句，请人工查阅原件。</p>}
      {view.events.map(row => <article key={row.key} className="space-y-1 rounded border bg-stone-50 p-3">
        <label className="flex items-start gap-2 font-medium">
          <input type="checkbox" className="mt-1" disabled={busy || !view.can_edit}
            checked={choice.selected.includes(row.key)}
            onChange={e => setDraft({ goal: choice.goal, selected: e.target.checked
              ? [...choice.selected, row.key] : choice.selected.filter(key => key !== row.key) })} />
          <span>{view[row.payer]} → {view[row.recipient]} · {row.amount} {row.currency} · {row.purpose} {row.state}</span>
        </label>
        <blockquote className="whitespace-pre-wrap border-l-2 pl-2">{row.quote}</blockquote>
        <p className="text-stone-600">材料 {row.material} 第 {row.version} 版 · 第 {row.page} 页 · 第 {row.start + 1} 字起</p>
      </article>)}
      {view.can_edit ? <div className="flex flex-wrap gap-2">
        <button type="button" className={button} onClick={() => void sync(true)}
          disabled={busy || !draft || Boolean(choice.goal) !== Boolean(choice.selected.length)}>保存本案关系</button>
        <button type="button" className={button} disabled={busy}
          onClick={() => setDraft({ goal: "", selected: [] })}>清空选择</button>
      </div> : <p>当前为只读。请由获本案授权的律师在案件未锁定时核对。</p>}
    </>}
  </div>;
}
