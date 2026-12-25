import { useState } from "react";

export type LegalQuery = {
  edition: number; jurisdictions: string[]; identifier: string; locator: string;
  start: string; end: string; version: string; quote: string;
};
type Entry = {
  jurisdiction: string; identifier: string; locator: string; version: string; kind: string; authority: string;
  language: string; translation: boolean; source: string; text: string; conditions: string;
  effective: string; expires: string | null; verified_on: string; transition: string;
};
const coverageNames = {
  earlier: "在争议时段前结束", later: "在争议时段后开始", partial: "覆盖部分时段", full: "覆盖整个时段",
};
type VersionPeriod = Pick<Entry, "jurisdiction" | "version" | "language" | "effective" | "expires"> & {
  coverage: keyof typeof coverageNames;
};
export type LegalReport = {
  matter_type: string;
  issues: { id: number; title: string; evidence: { material_id: number; version: number; page: number;
    supports: boolean; scope: string; limitation: string }[] }[];
  catalog: { id: number; label: string; through: string; approved_at: string; choices: [string, string, string][]; kinds?: string[][] } | null;
  verification: { status: string; checked_quote: boolean; history?: VersionPeriod[];
    locations?: { candidate: number; start: number; end: number; repeated: boolean }[]; concerns: string[]; candidates: Entry[]; next_step: string } | null;
};

const input = "block w-full min-w-0 rounded-md border border-stone-300 bg-white px-2 py-2";
const scopes: Record<string, string> = { payment: "付款", quality: "质量", delivery: "交付", other: "其他" };

function LocatedText({ text, hit }: { text: string; hit?: { start: number; end: number } }) {
  if (!hit) return text;
  // 后端按 Unicode 码点计数，避免罕见汉字导致 UTF-16 偏移错位。
  const chars = Array.from(text);
  return <>{chars.slice(0, hit.start).join("")}<mark>{chars.slice(hit.start, hit.end).join("")}</mark>
    {chars.slice(hit.end).join("")}</>;
}

export function LegalReview({ data, last, verify }: {
  data: LegalReport; last: LegalQuery | null; verify: (query: LegalQuery) => void;
}) {
  const { catalog } = data;
  const [region, setRegion] = useState(last?.jurisdictions.join("、") ?? "");
  const [identifier, setIdentifier] = useState(last?.identifier ?? "");
  const [locator, setLocator] = useState(last?.locator ?? "");
  const [start, setStart] = useState(last?.start ?? "");
  const [end, setEnd] = useState(last && last.end !== last.start ? last.end : "");
  const [version, setVersion] = useState(last?.version ?? "");
  const [quote, setQuote] = useState(last?.quote ?? "");
  const [edited, setEdited] = useState(false);
  const [kind, setKind] = useState("");
  const [search, setSearch] = useState("");
  const kinds = Array.from(new Set(catalog?.kinds?.flat()));
  const options = catalog?.choices.map((row, index) => ({ row, index })).filter(({ row, index }) =>
    (!kind || catalog.kinds?.[index]?.includes(kind)) &&
    search.trim().split(/\s+/).every(word => row.some(field => field.includes(word)))) ?? [];
  const result = edited ? null : data.verification;

  function resetSelection() {
    setRegion(""); setIdentifier(""); setLocator(""); setVersion(""); setQuote("");
  }

  return <section aria-label="专业分析与法源核验" className="mt-1 grid gap-3 border-t border-stone-300 pt-3">
    <h4 className="font-semibold">第三层 · 专业分析与法源核验</h4>
    <p>登记案由为「{data.matter_type || "待补充"}」。请结合合同、实际履行和下列争点核实法律关系。</p>
    {!data.issues.length && <p className="text-amber-900">尚未登记争点，请补充争点和正反证据后再判断适用性。</p>}
    {data.issues.map(issue => <article key={issue.id} className="grid gap-1 rounded-lg border bg-white p-3">
      <h5 className="font-medium">{issue.title}</h5>
      {issue.evidence.map((e, i) => <p key={i}>
        {e.supports ? "登记为支持" : "登记为不支持"} · {scopes[e.scope] ?? "范围待核"} · 材料 #{e.material_id} 第 {e.version} 版 第 {e.page} 页
        {e.limitation && " · 局限 " + e.limitation}
      </p>)}
      {!issue.evidence.length ? <p>当前没有可核对的已登记依据。</p> :
        (!issue.evidence.some(e => e.supports) || !issue.evidence.some(e => !e.supports)) &&
        <p className="text-amber-900">仅有单侧记录，请补查相反材料和证据局限。</p>}
    </article>)}
    {!catalog ? <p className="text-amber-900">本所没有可用的获准法源库。法律依据待核，暂不能作出适用判断。</p> : <>
      <p>本所法源库 · {catalog.label} · 更新截至 {catalog.through} · 批次 #{catalog.id}</p>
      {catalog.label.startsWith("TEST-") && <p className="text-amber-900">测试资料，禁止作为办案依据。</p>}
      <form autoComplete="off" className="grid gap-2 md:grid-cols-2" onChange={() => setEdited(true)}
        onSubmit={event => {
          event.preventDefault();
          verify({ edition: catalog.id, jurisdictions: region.split(/[、,，]/).map(s => s.trim()),
            identifier: identifier.trim(), locator: locator.trim(), start, end: end || start,
            version: version.trim(), quote: quote.trim() });
        }}>
        <label>法源类别<select className={input} value={kind} onChange={e => { resetSelection(); setKind(e.target.value); }}>
          <option value="">全部类别</option>
          {kinds.map(name => <option key={name}>{name}</option>)}
        </select></label>
        <label>筛选目录<input className={input} value={search} maxLength={200} placeholder="名称、法域或条号，空格分隔"
          onChange={e => { resetSelection(); setSearch(e.target.value); }} /></label>
        <p className="md:col-span-2 text-stone-600">符合 {options.length} 项，显示前 100 项。筛选仅缩小目录范围，请选定条目后核对下方输入。</p>
        <label className="md:col-span-2">获准目录
          <select className={input} defaultValue="" onChange={e => {
            const choice = catalog.choices[Number(e.target.value)];
            if (e.target.value && choice) {
              setRegion(choice[0]); setIdentifier(choice[1]); setLocator(choice[2]); setVersion(""); setQuote("");
            }
            e.target.value = "";
          }}>
            <option value="">选择目录项，或在下方手填核对</option>
            {options.slice(0, 100).map(({ row, index }) => <option key={index} value={index}>{row.join(" · ")}</option>)}
          </select>
        </label>
        <label>法域（多个用顿号分隔）<input className={input} required value={region} onChange={e => setRegion(e.target.value)} /></label>
        <label>法源标识<input className={input} required maxLength={200} value={identifier} onChange={e => setIdentifier(e.target.value)} /></label>
        <label>原文位置<input className={input} required maxLength={120} value={locator} onChange={e => setLocator(e.target.value)} /></label>
        <label>指定版本（选填）<input className={input} maxLength={100} value={version} onChange={e => setVersion(e.target.value)} /></label>
        <label>争议起日<input className={input} type="date" required value={start} onChange={e => setStart(e.target.value)} /></label>
        <label>争议止日（留空按单日核对）<input className={input} type="date" min={start} value={end} onChange={e => setEnd(e.target.value)} /></label>
        <label className="md:col-span-2">待核引文（选填）
          <textarea className={input} spellCheck={false} maxLength={2000} value={quote} onChange={e => setQuote(e.target.value)} />
        </label>
        <button type="submit" className="w-fit rounded-md bg-stone-800 px-3 py-2 text-white">核对法源</button>
      </form>
      {!result ? <p>请选择争议时点和法域，核验前不能据此作出法律判断。</p> :
        <div role="status" className="grid gap-2">
          <h5 className="font-semibold">{result.status === "pending" ? "依据待核，暂不能引用" :
            result.checked_quote ? "版本和引文逐字匹配，适用性待核" : "找到对应版本，未核对引文"}</h5>
          {result.concerns.map((reason, i) => <p key={i} className="text-amber-900">{reason}</p>)}
          {result.history && result.history.length > 0 &&
            (result.history.length > 1 || result.history[0].coverage !== "full") &&
            <section aria-label="同一位置的版本记录" className="grid min-w-0 gap-2 rounded-lg border border-stone-300 bg-white p-3">
              <h6 className="font-semibold">本批次收录的原文版本</h6>
              <p className="text-stone-600">仅比较时段。同号条文可能改写或改号，须另核修改决定和过渡规定。</p>
              <ol className="divide-y divide-stone-200">
                {result.history.map((item, i) => <li key={i} className="grid gap-1 break-words py-2">
                  <span>{item.jurisdiction} · {item.version} · {item.language}</span>
                  <span className="text-stone-700">{coverageNames[item.coverage]} · 本版起日 {item.effective}
                    {" · 首个失效日 "}{item.expires || "未列明"}</span>
                </li>)}
              </ol>
            </section>}
          {result.candidates.map((row, i) => <article key={i} className="grid gap-2 break-words rounded-lg border bg-white p-3">
            <h5 className="font-semibold">{row.jurisdiction} · {row.identifier} · {row.locator} · {row.version}</h5>
            <p>{row.kind} · {row.authority} · {row.language} · {row.translation ? "译文" : "原文"}</p>
            <p>本版起日 {row.effective} · 首个失效日 {row.expires || "未列明"} · 核验日 {row.verified_on}</p>
            <p>来源 · {row.source}</p>
            {result.locations?.filter(hit => hit.candidate === i).map(hit =>
              <p key={hit.start} className="text-stone-700">原文第 {hit.start + 1} 至 {hit.end} 字{hit.repeated && " · 仅标出首处，请补足上下文"}</p>)}
            <blockquote className="max-h-64 overflow-auto whitespace-pre-wrap border-l-2 border-stone-300 pl-3">
              <LocatedText text={row.text} hit={result.locations?.find(hit => hit.candidate === i)} />
            </blockquote>
            <p>适用前提 · {row.conditions}</p>
            <p>过渡条款 · {row.transition || "未列明，请另核"}</p>
          </article>)}
          <p>{result.next_step}</p>
        </div>}
    </>}
  </section>;
}
