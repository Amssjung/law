type Source = {
  id: number; version: number; amount?: string; currency?: string; transaction_id?: number;
  material_id?: number; material_version?: number; page?: number; restricted?: boolean;
};

type Balance = {
  id: number; amount: string; currency: string; current: boolean;
  sources: { claim: Source; receipts: Source[] } | null;
  decisions: { id: number; version: number; draft_events: number[] }[];
};

export type Trace = {
  entities: { client: string; counterparty: string; related: string };
  facts: { id: number; kind: string; body: string; attribution: string; version: number; status: string;
    suggestion?: number; historical_source: boolean; material_id?: number; material_version?: number; page?: number;
    history: { version: number; body: string; attribution: string }[] }[];
  candidates: { id: number; candidate: string; material_id: number; material_version: number;
    page_number: number; support_quote: string; status: string; unknown: string }[];
  evidence: { id: number; issue: string; supports: boolean; status: string; historical: boolean;
    material_id: number; material_version: number; page: number; scope: string; limitation: string }[];
  balances: Balance[];
  unlinked: number[];
  settlement: { amount: string; currency: string; remaining: string; fixed: boolean } | null;
};

const labels: Record<string, string> = {
  this_matter: "归本案", unrelated: "不属本案", unverified: "归属待核",
  proposed: "候选", accepted: "已采纳", refused: "未通过", recorded: "已登记",
  confirmed: "已确认", open: "待核", payment: "付款", quality: "质量", delivery: "交付",
};

function source(s: Source) {
  const id = `事实 #${s.id} 第 ${s.version} 版`;
  if (s.restricted) return id + " · 来源受限";
  const material = s.material_id ? ` · 材料 #${s.material_id} 第 ${s.material_version} 版第 ${s.page} 页` : "";
  return `${id} · ${s.amount} ${s.currency}${material}`;
}

export function Provenance({ data, value, select, refresh }: {
  data: Trace; value: string; select: (id: string) => void; refresh: () => void;
}) {
  const available = data.balances.filter(b => b.current);
  const invalid = value && !available.some(b => String(b.id) === value);
  const settlement = data.settlement;
  return <section aria-label="来源与影响" className="flex flex-col gap-2 rounded-lg border border-stone-300 bg-stone-50 p-3 text-sm">
    <div className="flex items-center justify-between gap-2">
      <h3 className="font-semibold">来源与影响</h3>
      <button type="button" className="rounded-lg border border-stone-400 px-3 py-1" onClick={refresh}>刷新来源</button>
    </div>
    <p>客户 · {data.entities.client}　对方 · {data.entities.counterparty}
      {data.entities.related && <>　关联方 · {data.entities.related}</>}</p>
    {data.balances.slice().reverse().map(b => <article key={b.id} className="rounded-md border border-stone-200 bg-white p-2">
      <p className={b.current ? "font-medium" : "font-medium text-amber-900"}>
        核算 #{b.id} · {b.amount} {b.currency} · {b.current ? "当前核算" : b.sources ? "历史核算，停止引用" : "旧记录，来源待补"}
      </p>
      {b.sources && <>
        <p>客户陈述 · {source(b.sources.claim)}</p>
        {b.sources.receipts.map(r => <p key={r.id}>减去到账 · {source(r)}{r.transaction_id && <> · 交易 #{r.transaction_id}</>}</p>)}
      </>}
      {b.decisions.map(d => <p key={d.id} className={b.current ? "" : "text-red-800"}>
        方案 #{d.id} 第 {d.version} 版{d.draft_events.length > 0 && <> · 草稿回执 #{d.draft_events.join("、#")}</>}
        {!b.current && " · 依据失效，需复核"}
      </p>)}
    </article>)}
    {settlement && <p>独立履行记录 · {settlement.fixed ? "和解金额" : "已登记分期合计"} {settlement.amount} {settlement.currency} · 剩余待核 {settlement.remaining}</p>}
    <details>
      <summary className="cursor-pointer">查看陈述、候选与证据关系</summary>
      <div className="mt-2 max-h-80 space-y-2 overflow-auto break-words">
        {data.facts.map(f => <div key={f.id}>
          <p>事实 #{f.id} 第 {f.version} 版 · {f.kind === "client_claim" ? "客户陈述" : "观察记录"} · {labels[f.status]} · {labels[f.attribution]} · {f.body || "来源受限"}</p>
          {f.suggestion && <p>采纳自候选 #{f.suggestion}</p>}
          {f.material_id && <p>材料 #{f.material_id} 第 {f.material_version} 版第 {f.page} 页{f.historical_source && " · 历史版本"}</p>}
          {f.history.map(h => <p className="pl-3 text-stone-600" key={h.version}>原第 {h.version} 版 · {labels[h.attribution]} · {h.body}</p>)}
        </div>)}
        {data.candidates.map(c => <p key={c.id}>
          候选 #{c.id} · {labels[c.status]} · {c.candidate} · 材料 #{c.material_id} 第 {c.material_version} 版第 {c.page_number} 页
          {c.support_quote && <> · 引文「{c.support_quote}」</>}{c.unknown && <> · 待核 {c.unknown}</>}
        </p>)}
        {data.evidence.map(e => <p key={e.id}>
          争点「{e.issue}」 · {labels[e.status]} · {labels[e.scope] ?? e.scope} · {e.supports ? "支持" : "不支持"}
          · 材料 #{e.material_id} 第 {e.material_version} 版第 {e.page} 页{e.historical && " · 历史版本"} · {e.limitation}
        </p>)}
      </div>
    </details>
    <label>本次方案引用的核算余额
      <select className="ml-2 max-w-full rounded-md border border-stone-300 bg-white p-2" value={value} onChange={e => select(e.target.value)}>
        <option value="">新方案不引用余额，改版保留原依据</option>
        {invalid && <option value={value} disabled>所选依据已失效，请重新选择</option>}
        {available.map(b => <option key={b.id} value={b.id}>核算 #{b.id} · {b.amount} {b.currency}</option>)}
      </select>
    </label>
    <p className="text-stone-600">只追踪明确关联。未关联方案 {data.unlinked.length} 份，需人工核对。仅计数的草稿不保留关联。</p>
  </section>;
}
