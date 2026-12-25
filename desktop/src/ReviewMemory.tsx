import { useEffect, useRef, useState } from "react";
import { apiRequest, detailOf } from "@/api";

type Scope = "personal" | "team" | "firm" | "case" | "feedback";
type Entry = {
  id: number; revision: number; scope: Scope; code: string; valid: boolean; status: string;
  expires: string; created: string; mine: boolean; approved: boolean; actions: string[];
  issue: number | null; issue_version: number | null; source: number | null; team: string | null;
  uses: [number, number][];
  current_template: boolean;
  assessments: { run: number; run_revision?: number; outcome: string; revision: number }[];
  recurrence?: { repeated: number; not_repeated: number; answered: number; helped: number; irrelevant: number; unrated: number };
};
type List = {
  cards: Record<string, { scope: string; challenge: string; exception: string }>;
  preferences: Record<string, string>; checks: Record<string, string>; records: Entry[];
  teams: { id: number; name: string }[]; issues: { id: number; title: string; record_version: number }[];
  firm_submit: boolean; case_submit: boolean;
};
type Props = { base: string; token: string; matterId?: number; source?: { id: number; revision: number } };
export const scopeNames: Record<Scope, string> = {
  personal: "私人阅读偏好", feedback: "本案私人纠错", case: "案件核对项", team: "团队清单", firm: "全所清单",
};
const states: Record<string, string> = { active: "生效中", paused: "已停用", withdrawn: "已撤回", pending: "等待独立审核" };
const actions: Record<string, string> = {
  approve: "批准共享", correct: "纠正", withdraw: "撤回", pause: "停用", resume: "重新启用", delete: "删除",
};
const outcomes: Record<string, string> = {
  repeated: "问题仍出现", not_repeated: "问题未再出现", helped: "有帮助", irrelevant: "本轮不适用", "": "清除评价",
};
const field = "max-w-full rounded-md border border-stone-300 bg-white px-2 py-1.5 text-sm disabled:opacity-50";

function options(values: Record<string, string>) {
  return Object.entries(values).map(([key, label]) => <option key={key} value={key}>{label}</option>);
}

function PersonalAssessment({ item, source, busy, save }: {
  item: Entry; source: Props["source"]; busy: boolean; save: (body: object) => void;
}) {
  const [selected, setSelected] = useState("");
  const stats = item.recurrence;
  const entries = item.assessments ?? [];
  const current = entries.find(a => a.run === source?.id && (!a.run_revision || a.run_revision === source.revision));
  const history = entries.filter(a => a.run !== source?.id && a.run_revision);
  const entry = selected ? history.find(a => String(a.run) === selected) : current;
  if (!stats && !entry) return null;
  return <section aria-label="私人复验记录" className="space-y-2 rounded bg-teal-50 p-3">
    {stats && <>
      <p className="font-medium">本条本版自报复发率 · {stats.answered
        ? stats.repeated + "/" + stats.answered + "（" + Number((stats.repeated * 100 / stats.answered).toFixed(1)) + "%）"
        : "暂无明确评价"}</p>
      <p>仍出现 {stats.repeated} 轮 · 未再出现 {stats.not_repeated} 轮</p>
      <p>不计入分母的轮次 · 有帮助 {stats.helped} · 不适用 {stats.irrelevant} · 未评价 {stats.unrated}</p>
      <p className="text-stone-600">仅统计本人对本案有效轮次的明确评价，不能据此判断模型正确率。</p>
    </>}
    {history.length > 0 && <label>复验轮次 <select className={field} disabled={busy} value={selected}
      onChange={event => setSelected(event.target.value)}>
      <option value="">{current ? "当前分析 #" + current.run : "选择历史轮次"}</option>
      {history.map(a => <option key={a.run} value={a.run}>分析 #{a.run} · {a.outcome ? outcomes[a.outcome] : "未评价"}</option>)}
    </select></label>}
    {entry && <>
      <p>{entry === current ? "本轮私人复验" : "历史复验 · 分析 #" + entry.run} · {entry.outcome ? outcomes[entry.outcome] : "未评价"}</p>
      <div className="flex flex-wrap gap-2">
        {Object.entries(outcomes).map(([value, label]) => value !== entry.outcome && (stats || value !== "not_repeated") &&
          <button className={field} disabled={busy} type="button" key={value}
            onClick={() => save({ action: "assess", id: item.id, revision: item.revision,
              run: entry.run, run_revision: entry.run_revision ?? source?.revision, outcome: value, outcome_revision: entry.revision })}>
            {label}</button>)}
      </div>
    </>}
  </section>;
}

export function ReviewMemory({ base, token, matterId, source }: Props) {
  const [open, setOpen] = useState(false);
  const [list, setList] = useState<List | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [scope, setScope] = useState<Scope>(matterId ? "feedback" : "personal");
  const [code, setCode] = useState("");
  const [target, setTarget] = useState("");
  const [days, setDays] = useState("30");
  const [edit, setEdit] = useState<{ item: Entry; op: string; value: string } | null>(null);
  const epoch = useRef(0);
  const path = matterId ? "/api/v1/matters/" + matterId + "/memory/" : "/api/v1/memory/";

  async function load(body?: object) {
    const request = ++epoch.current;
    setBusy(true);
    setError("");
    setEdit(null);
    const result = await apiRequest(base, path, token, {
      ...(body ? { method: "POST", body: JSON.stringify(body) } : {}), signal: AbortSignal.timeout(12000),
    });
    if (body && result.ok) window.dispatchEvent(new Event("law-reading-changed"));
    if (request !== epoch.current) return;
    setBusy(false);
    if (!result.ok) {
      setList(null);
      setError(detailOf(result.body));
      return;
    }
    setList(result.body as List);
    setTarget("");
    setCode("");
  }

  useEffect(() => {
    setList(null);
    if (open) void load();
    return () => { ++epoch.current; };
  }, [open, base, token, matterId, source?.id, source?.revision]);

  const scopes: Scope[] = matterId ? ["feedback"] : ["personal"];
  if (list?.teams.length) scopes.push("team");
  if (list?.firm_submit) scopes.push("firm");
  if (list?.case_submit) scopes.push("case");
  const issue = list?.issues.find(item => item.id === Number(target));
  const shared = scope === "firm" || scope === "team";
  const canCreate = code && scopes.includes(scope) && (scope !== "case" || issue)
    && (scope !== "feedback" || source) && (scope !== "team" || target);

  function details(value: string) {
    const card = list?.cards?.[value];
    return card && <div className="space-y-1 text-stone-700">
      <p>{card.scope}，{card.challenge}</p><p>{card.exception}</p>
    </div>;
  }

  function create() {
    void load({
      action: "create", scope, code, days: Number(days),
      ...(scope === "team" ? { team: Number(target) } : {}),
      ...(scope === "case" && issue ? { issue: issue.id, issue_version: issue.record_version } : {}),
      ...(scope === "feedback" && source ? { run: source.id, revision: source.revision } : {}),
    });
  }

  return <div className="rounded-lg border border-stone-300 bg-stone-50 p-3 text-sm">
    <button type="button" aria-expanded={open} className="font-semibold" onClick={() => {
      setOpen(!open); setList(null); setEdit(null); setError("");
    }}>{matterId ? "本案记忆与纠错" : "阅读偏好与共享清单"} {open ? "−" : "＋"}</button>
    {open && <div className="mt-2 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p>仅用于联合分析的阅读与核对。不会收集改稿正文、改变事实或训练模型。</p>
        <button type="button" className={field} disabled={busy} onClick={() => void load()}>刷新记录</button>
      </div>
      {error && <p role="alert" className="text-red-800">{error}</p>}
      {list && <>
        <fieldset disabled={busy} className="flex flex-wrap items-center gap-2">
          <select className={field} aria-label="记忆范围" value={scope} onChange={e => {
            setScope(e.target.value as Scope); setTarget(""); setCode("");
          }}>{scopes.map(s => <option value={s} key={s}>{scopeNames[s]}</option>)}</select>
          {scope === "team" && <select className={field} aria-label="共享团队" value={target} onChange={e => setTarget(e.target.value)}>
            <option value="">选择团队</option>{list.teams.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}
          </select>}
          {scope === "case" && <select className={field} aria-label="关联争点" value={target} onChange={e => setTarget(e.target.value)}>
            <option value="">选择已登记争点</option>{list.issues.map(i => <option key={i.id} value={i.id}>#{i.id} {i.title}</option>)}
          </select>}
          <select className={field} aria-label="记忆项目" value={code} onChange={e => setCode(e.target.value)}>
            <option value="">选择项目</option>{options(scope === "personal" ? list.preferences : list.checks)}
          </select>
          <select className={field} aria-label="有效期" value={days} onChange={e => setDays(e.target.value)}>
            {[7, 30, 90, 365].map(n => <option key={n} value={n}>{n} 天</option>)}
          </select>
          <button type="button" className={field} disabled={!canCreate} onClick={create}>
            {shared ? "提交审核" : scope === "feedback" ? "记录本轮纠错" : "保存设置"}
          </button>
        </fieldset>
        {details(code)}
        {scope === "feedback" && <p>{source ? "仅本人可见，关联本案已汇总的第 " + source.id + " 轮。每轮同类只计一次。"
          : "请先完成一轮联合分析，再选择要纠正的问题。"}</p>}
        {scope === "personal" && <p>同一时间只保留一项生效偏好，修改请点下方的“纠正”。停用或撤回后恢复默认顺序。</p>}
        {shared && <p>仅可提交预设核对项，另一位指定审核人批准后共享。纠正或重新启用须再次审核。</p>}
        {!list.records.length && <p className="text-stone-600">暂无记录</p>}
        {list.records.map(item => <article key={item.id} className="space-y-2 rounded border border-stone-200 bg-white p-3">
          <p className="font-medium">{scopeNames[item.scope]}{item.team && " · " + item.team}
            {" · "}{!item.valid && item.status !== "withdrawn" ? "已过期或依据失效，不再应用" : states[item.status]}</p>
          {item.current_template === false ? <p>清单版本已变化，请撤回后重新提交。</p> : <>
            <p>{(item.scope === "personal" ? list.preferences : list.checks)[item.code]}</p>
            {details(item.code)}
          </>}
          {item.scope === "feedback" && <PersonalAssessment key={item.revision} item={item} source={source}
            busy={busy} save={body => void load(body)} />}
          <p className="text-stone-600">来源为{item.mine ? "本人选择" : "他人提交"}{item.approved && " · 已独立审核"}
            {item.source && " · 分析 #" + item.source}{item.issue && " · 争点 #" + item.issue + " 第 " + item.issue_version + " 版"}
            {" · "}第 {item.revision} 版 · 至 {new Date(item.expires).toLocaleString()}</p>
          {!!item.uses.length && <p>本人曾使用的分析版本记录 · {item.uses.map(([v, id]) => "第 " + v + " 版 → #" + id).join("、")}</p>}
          <div className="flex flex-wrap gap-2">
            {item.actions.map(op => <button type="button" key={op} className={field} disabled={busy}
              onClick={() => setEdit({ item, op, value: item.code })}>{actions[op]}</button>)}
          </div>
          {edit?.item.id === item.id && <div className="flex flex-wrap items-center gap-2 rounded bg-amber-50 p-2">
            {edit.op === "correct" && <select className={field} aria-label="纠正项目" value={edit.value}
              onChange={e => setEdit({ ...edit, value: e.target.value })}>
              {options(item.scope === "personal" ? list.preferences : list.checks)}
            </select>}
            {edit.op === "correct" && details(edit.value)}
            {edit.op === "approve" && <span>已核对适用范围、用途和到期时间</span>}
            {edit.op === "delete" && <span>永久删除个人记录和展示关联</span>}
            <button type="button" className={field} disabled={busy || (edit.op === "correct" && edit.value === item.code)}
              onClick={() => void load({ id: item.id, revision: item.revision, action: edit.op,
                ...(edit.op === "correct" ? { code: edit.value } : {}) })}>确认{actions[edit.op]}</button>
            <button type="button" className={field} onClick={() => setEdit(null)}>取消操作</button>
          </div>}
        </article>)}
      </>}
    </div>}
  </div>;
}
