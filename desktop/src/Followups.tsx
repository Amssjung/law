const prompts = {
  overdue: "已有正式期限逾期，立即核实办理情况",
  today: "正式期限今日到期，核对提交与回执",
  soon: "七日内有正式期限，核对办理安排",
  verify: "期限待核，请尽快核实起算依据，勿据此推定日期",
  owner: "责任缺口，请核对承办人、团队和办案授权",
  handover: "责任缺口，移交尚未签收，请确认接手人",
  card_review: "已采用的类案依据有变化，请复核原对照",
  card_question: "核对本案已采用的类案追问",
  performance: "核实履行记录与凭证",
};

const categories = {
  gap: "责任缺口",
  deadline: "期限跟进",
  card: "类案复核",
  performance: "履行待核",
};

export type FollowupData = {
  items: { matter_id: number; mine: boolean; reasons: (keyof typeof prompts)[] }[];
  risks: Record<keyof typeof categories, "hidden" | "3–9" | "10+"> | null;
};

export function Followups({ data, onOpen }: { data: FollowupData; onOpen: (id: number) => void }) {
  const { items, risks } = data;
  return (
    <section aria-label="主动跟进" className="rounded-xl border border-stone-300 bg-white p-4">
      <h2 className="text-lg font-semibold">个人待办与协作提醒</h2>
      <p className="mt-1 text-sm text-stone-600">在办案件按案合并。请打开原卷核实，提醒不会变更期限或分工。</p>
      {items.length === 0 ? <p className="mt-3 text-sm">暂无需要跟进的事项</p> : (
        <ul className="mt-3 max-h-72 divide-y divide-stone-200 overflow-auto">
          {items.map(({ matter_id, mine, reasons }) => (
            <li key={matter_id} className="flex flex-wrap items-center justify-between gap-3 py-3">
              <div>
                <p className="font-medium">{mine ? "本人承办" : "团队协作"} · 案件 #{matter_id}</p>
                {reasons.map((code) => (
                  <p key={code} className={["overdue", "today", "owner", "handover"].includes(code)
                    ? "mt-1 text-sm font-medium text-red-800" : "mt-1 text-sm text-stone-700"}>
                    {prompts[code] ?? "请核对案件最新状态"}
                  </p>
                ))}
              </div>
              <button type="button" className="rounded-lg border border-stone-400 px-3 py-2 text-sm"
                onClick={() => onOpen(matter_id)}>打开案件 #{matter_id}</button>
            </li>
          ))}
        </ul>
      )}
      {risks ? (
        <section aria-label="机构风险汇总" className="mt-4 border-t border-stone-200 pt-3">
          <h3 className="font-semibold">机构风险汇总 · 仅本人获准查看的在办案件</h3>
          <dl className="my-2 grid grid-cols-2 gap-2 md:grid-cols-4">
            {(Object.keys(categories) as (keyof typeof categories)[]).map((key) => (
              <div className="rounded-lg bg-stone-50 p-3" key={key}>
                <dt className="text-sm text-stone-600">{categories[key]}</dt>
                <dd className="font-medium">{risks[key] === "hidden" ? "不显示" : risks[key] + " 件"}</dd>
              </div>
            ))}
          </dl>
          <p className="text-sm text-stone-600">每类按案件去重，少于三件统一不显示。各类可能重叠，不能相加。</p>
        </section>
      ) : null}
    </section>
  );
}
