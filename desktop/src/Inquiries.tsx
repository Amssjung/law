import { useState } from "react";

type Passage = { material_id: number; version: number; page: number; offset: number; quote: string };
type Entry = {
  id: number; kind: string; label: string; actor: string; time: string; body: string;
  parent: number | null; fact: number | null; fact_version: number | null;
};
type Topic = {
  key: string; revision: number; kind: string; level: string; confidence: string; impact: string;
  question: string; sources: Passage[]; hypothesis: string | null; alternate: string | null; missing: string | null;
  current_proof: Passage | null;
  proofs: (Passage & { id: number; revision: number })[]; events: Entry[]; change: string; unchanged: string;
};
export type InquiryReport = {
  items: Topic[]; basis: string; can_verify: boolean; locked: boolean; omitted: number;
};
export type Reply = { key: string; revision: number; basis: string; kind: string; body?: string;
  parent?: number; fact?: number; fact_version?: number };
const field = "rounded-md border border-stone-300 bg-white px-3 py-2 text-sm disabled:opacity-50 max-w-full";

function excerpt(source: Passage) {
  return <div className="mt-1 border-l-2 border-stone-300 pl-2">
    <p className="text-xs text-stone-600">材料 #{source.material_id} 第 {source.version} 版 · 第 {source.page} 页 · 第 {source.offset + 1} 字起</p>
    <blockquote className="whitespace-pre-wrap break-words">{source.quote}</blockquote>
  </div>;
}

function ResponseForm({ item, data, send }: { item: Topic; data: InquiryReport; send: (value: Reply) => void }) {
  const [kind, setKind] = useState("client");
  const [body, setBody] = useState("");
  const [fact, setFact] = useState("");
  const proof = item.proofs.find(p => p.id === Number(fact));
  const origin = { key: item.key, revision: item.revision, basis: data.basis };
  const canReview = data.can_verify && item.events.some(e => ["client", "lead", "relay"].includes(e.kind));
  if (data.locked) return <p>案件已锁定，只可查看追问记录。</p>;
  return <div className="grid gap-2 border-t pt-3">
    <p>提交后保存在本案追问记录中，有本案权限的成员可见。不会写入事实、记忆或对外文书。</p>
    <p className="text-xs text-stone-600">切换线索、关闭或阅卷超时会清空未提交内容。提交后重新阅卷，法源查询请重新核验。</p>
    <div className="flex flex-wrap gap-2">
      <select className={field} aria-label="回复来源" value={kind}
        onChange={e => { setKind(e.target.value); setBody(""); setFact(""); }}>
        <option value="client">转述客户陈述 · 待核</option>
        <option value="lead">补充其他线索 · 待核</option>
        {canReview && item.proofs.length > 0 && <option value="verify">律师复验 · 仅修正核对意见</option>}
      </select>
      {item.level === "轻微提示" && item.events[item.events.length - 1]?.kind !== "defer" &&
        <button className={field} type="button" onClick={() => send({ ...origin, kind: "defer" })}>暂缓本条格式提示</button>}
    </div>
    {canReview && !item.proofs.length && item.level !== "轻微提示" &&
      <p className="text-amber-900">暂无可供复验的独立依据。请核对材料是否齐全，并在事实记录中确认同一交易编号的补充原文后重新阅卷。</p>}
    {kind === "verify" && <>
      <select className={field} aria-label="复验依据" value={fact} onChange={e => setFact(e.target.value)}>
        <option value="">请选择已核对的独立凭证</option>
        {item.proofs.map(p => <option key={p.id} value={p.id}>事实 #{p.id} 第 {p.revision} 版 · 材料 #{p.material_id} 第 {p.page} 页</option>)}
      </select>
      {proof && excerpt(proof)}
      <p className="text-amber-900">同编号只是筛选条件。请人工核对凭证真实性、主体、交易、时点及证明范围。</p>
    </>}
    <textarea className={field} aria-label="追问回复" rows={2} maxLength={600} value={body} autoComplete="off"
      onChange={e => setBody(e.target.value)} placeholder={kind === "verify" ? "说明依据支持的修正和仍未证实的部分" : "说明由谁、何时提供了什么信息，尚缺哪些凭证"} />
    <div className="flex flex-wrap items-center gap-2">
      <button type="button" className={field} disabled={!body.trim() || (kind === "verify" && !proof)}
        onClick={() => send({ ...origin, kind, body: body.trim(),
          ...(kind === "verify" && proof ? { fact: proof.id, fact_version: proof.revision } : {}) })}>
        {kind === "verify" ? "已核对原文，登记复验意见" : "提交待核回复"}</button>
    </div>
  </div>;
}

export function Inquiries({ data, selected, choose, send }: {
  data: InquiryReport; selected: string; choose: (key: string) => void; send: (value: Reply) => void;
}) {
  const item = data.items.find(t => t.key === selected) ?? data.items[0];
  if (!item) return <p className="text-stone-600">当前规则未发现需要追问的线索，仍请人工查漏。</p>;
  const relay = item.events.filter(e => e.kind === "relay").slice(-1)[0];
  const urgent = data.items.filter(t => t.level === "反对直接采信").length;
  return <section aria-label="情境推演与追问" className="grid gap-3 rounded-lg border border-stone-300 bg-white p-3">
    <h4 className="font-semibold">待核线索 · {data.items.length} 项</h4>
    {urgent > 0 && <p role="alert" className="rounded bg-red-50 p-2 text-red-900">有 {urgent} 项反对直接采信，请优先核对相反材料。</p>}
    {data.omitted > 0 && <p role="alert">另有 {data.omitted} 项未展开，请分卷人工核对。</p>}
    <select className={field} aria-label="选择待核线索" value={item.key} onChange={e => choose(e.target.value)}>
      {data.items.map((t, i) => <option key={t.key} value={t.key}>{i + 1}. {t.level} · {t.kind} · 材料 #{t.sources[0].material_id} 第 {t.sources[0].page} 页</option>)}
    </select>
    <div key={item.key} className="grid gap-2">
      <p className="font-medium">{item.level} · {item.confidence}</p>
      {item.sources.map((s, i) => <div key={i}>{excerpt(s)}</div>)}
      {item.hypothesis && <details className="rounded bg-amber-50 p-3 text-amber-950">
        <summary className="cursor-pointer font-medium">第四层 · 情境推演（仅为推测）</summary>
        <p className="mt-2">{item.hypothesis}</p><p>{item.alternate}</p><p>{item.missing}</p>
        <p>核实途径 · {item.question}</p>
        {!data.locked && <button className={field + " mt-2"} type="button"
          onClick={() => send({ key: item.key, revision: item.revision, basis: data.basis, kind: "relay", parent: relay?.id ?? 0 })}>
          转述此推测并保留来源</button>}
      </details>}
      <h5 className="mt-1 font-semibold">第五层 · 主动追问</h5>
      <p>{item.impact}</p><p className="font-medium">{item.question}</p>
      {item.events.length > 0 && <div className="grid max-h-72 gap-2 overflow-y-auto">
        {item.events.map(e => <div key={e.id} className="rounded bg-stone-50 p-2">
          <p>#{e.id} · {e.label} · {e.actor} · {new Date(e.time).toLocaleString()}</p>
          {e.kind === "relay" && <p>{e.parent ? "转述自记录 #" + e.parent : "来自本条第四层推测"}</p>}
          {e.fact && <p>依据事实 #{e.fact} 第 {e.fact_version} 版 · 历史意见请核对当前状态</p>}
          <p className="whitespace-pre-wrap break-words">{e.body}</p>
        </div>)}
      </div>}
      <div className="rounded bg-stone-100 p-2"><p>变化 · {item.change}</p>
        {item.current_proof && excerpt(item.current_proof)}
        <p>未变 · {item.unchanged}</p>
      </div>
      <ResponseForm item={item} data={data} send={send} />
    </div>
  </section>;
}
