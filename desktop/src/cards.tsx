import { useEffect, useRef, useState } from "react";
import { apiRequest, detailOf } from "@/api";
import { cardPublishReady, noMatchLabel } from "@/desk";

type ArchiveRow = {
  matter_id: number;
  archive_id: number;
  client_party: string;
  matter_type: string;
  team: string;
  year?: string;
};

type TeamOption = { id: number; name: string };

type CardRow = {
  id: number;
  title: string;
  issue_title: string;
  status: string;
  version: number;
  record_version: number;
  background?: string;
  facts_and_evidence: string;
  approaches_and_result?: string;
  lawyer_review?: string;
  cannot_copy: string;
  suggested_questions: string[];
  similarities?: string[];
  differences?: string[];
  counterexamples?: string[];
  jurisdiction?: string;
  rule_version?: string;
  stance?: string;
  procedure_stage?: string;
  teams?: TeamOption[];
};

type PublishDraft = {
  reuseAllowed: boolean;
  identityChecked: boolean;
  deidentified: boolean;
  teamId: string;
  purpose: string;
  validUntil: string;
};

const EMPTY_PUBLISH: PublishDraft = {
  reuseAllowed: false,
  identityChecked: false,
  deidentified: false,
  teamId: "",
  purpose: "",
  validUntil: "",
};

export function ArchiveLibrary({
  base,
  token,
  onOpen,
}: {
  base: string;
  token: string;
  onOpen: (matterId: number) => void;
}) {
  const [rows, setRows] = useState<ArchiveRow[]>([]);
  const [error, setError] = useState("");
  const [year, setYear] = useState("");
  const [matterType, setMatterType] = useState("");

  async function load() {
    const params = new URLSearchParams();
    if (year.trim()) {
      params.set("year", year.trim());
    }
    if (matterType.trim()) {
      params.set("matter_type", matterType.trim());
    }
    const suffix = params.toString() ? `?${params.toString()}` : "";
    const result = await apiRequest(base, `/api/v1/archives/${suffix}`, token);
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setError("");
    setRows((result.body.results as ArchiveRow[]) ?? []);
  }

  useEffect(() => {
    void load();
  }, [base, token]);

  return (
    <section className="flex flex-col gap-2 rounded-xl border border-stone-300 bg-white p-4">
      <h2 className="text-lg font-semibold">历年案卷</h2>
      <p className="text-sm text-stone-500">这里只列出你有权调阅的原卷。能看案例卡不等于能打开旧卷。</p>
      {error ? <p className="text-red-800">{error}</p> : null}
      <div className="flex flex-wrap gap-2">
        <input
          className="rounded-lg border border-stone-300 px-3 py-2"
          value={year}
          onChange={(event) => setYear(event.target.value)}
          placeholder="结案年度"
        />
        <input
          className="rounded-lg border border-stone-300 px-3 py-2"
          value={matterType}
          onChange={(event) => setMatterType(event.target.value)}
          placeholder="业务类型"
        />
        <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void load()}>
          查找原卷
        </button>
      </div>
      <ul className="flex flex-col gap-1">
        {rows.map((row) => (
          <li key={row.archive_id}>
            <button className="text-left" type="button" onClick={() => onOpen(row.matter_id)}>
              {row.year ? `${row.year} · ` : ""}
              {row.client_party} · {row.matter_type} · {row.team}
            </button>
          </li>
        ))}
      </ul>
      {rows.length === 0 ? <p>当前没有可调阅的归档原卷。</p> : null}
    </section>
  );
}

export function CardReviewQueue({
  base,
  token,
  items,
  onDone,
}: {
  base: string;
  token: string;
  items: { id: number; title: string; record_version?: number }[];
  onDone: () => void;
}) {
  const [cards, setCards] = useState<CardRow[]>([]);
  const [drafts, setDrafts] = useState<Record<number, PublishDraft>>({});
  const [error, setError] = useState("");

  const queue = items.map((item) => [item.id, item.record_version].join("-")).join(",");
  useEffect(() => {
    let current = true;
    setCards([]);
    setDrafts({});
    async function load() {
      const next: CardRow[] = [];
      for (const item of items) {
        const result = await apiRequest(base, `/api/v1/cards/${item.id}/`, token);
        if (!current) return;
        if (result.ok && result.body.status === "pending_review") {
          next.push(result.body as unknown as CardRow);
        }
      }
      if (current) setCards(next);
    }
    void load();
    return () => { current = false; };
  }, [base, token, queue]);

  function draftFor(cardId: number): PublishDraft {
    return drafts[cardId] ?? EMPTY_PUBLISH;
  }

  function patchDraft(cardId: number, patch: Partial<PublishDraft>) {
    setDrafts((current) => ({ ...current, [cardId]: { ...draftFor(cardId), ...patch } }));
  }

  async function publish(card: CardRow) {
    const draft = draftFor(card.id);
    if (!cardPublishReady(draft)) {
      setError("发布前须确认复用许可、身份线索和脱敏结果，并限定团队、用途和有效期");
      return;
    }
    const result = await apiRequest(base, `/api/v1/cards/${card.id}/review/`, token, {
      method: "POST",
      body: JSON.stringify({
        record_version: card.record_version,
        reuse_allowed: draft.reuseAllowed,
        identity_checked: draft.identityChecked,
        deidentified: draft.deidentified,
        visible_team_id: Number(draft.teamId),
        purpose: draft.purpose.trim(),
        valid_until: draft.validUntil,
      }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setError("");
    onDone();
  }

  async function withdraw(card: CardRow) {
    const result = await apiRequest(base, `/api/v1/cards/${card.id}/withdraw/`, token, {
      method: "POST",
      body: JSON.stringify({ record_version: card.record_version }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setError("");
    onDone();
  }

  if (items.length === 0) {
    return null;
  }

  return (
    <section className="flex flex-col gap-3 rounded-xl border border-stone-300 bg-white p-4">
      <h2 className="text-lg font-semibold">案例卡审核</h2>
      <p className="text-sm text-stone-500">审核只看获准草稿，不打开旧卷。三项确认默认未勾选。</p>
      {error ? <p className="text-red-800">{error}</p> : null}
      {cards.map((card) => {
        const draft = draftFor(card.id);
        return (
          <article key={card.id} className="flex flex-col gap-2 rounded-lg border border-stone-200 p-3">
            <p>
              {card.title} · 版本 {card.version}
            </p>
            <p className="text-sm">争点：{card.issue_title}</p>
            <p className="text-sm">代理立场：{card.stance || "待核"} · 法域：{card.jurisdiction || "待核"}</p>
            <p className="text-sm">规则版本：{card.rule_version || "待核"} · 程序阶段：{card.procedure_stage || "待核"}</p>
            <p className="text-sm">背景：{card.background}</p>
            <p className="text-sm">{card.facts_and_evidence}</p>
            <p className="text-sm">{card.approaches_and_result}</p>
            <p className="text-sm">律师复盘：{card.lawyer_review || "尚未填写"}</p>
            <p className="text-sm">不能照搬：{card.cannot_copy}</p>
            <p className="text-sm font-medium">将向获准团队展示的追问</p>
            <ol className="list-decimal pl-5 text-sm">
              {card.suggested_questions.map((question, index) => <li key={index}>{question}</li>)}
            </ol>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={draft.reuseAllowed}
                onChange={(event) => patchDraft(card.id, { reuseAllowed: event.target.checked })}
              />
              已核对复用许可
            </label>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={draft.identityChecked}
                onChange={(event) => patchDraft(card.id, { identityChecked: event.target.checked })}
              />
              已检查身份线索
            </label>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={draft.deidentified}
                onChange={(event) => patchDraft(card.id, { deidentified: event.target.checked })}
              />
              已确认脱敏结果
            </label>
            <label className="flex flex-col gap-1 text-sm">
              可见团队
              <select
                className="rounded-lg border border-stone-300 px-3 py-2"
                value={draft.teamId}
                onChange={(event) => patchDraft(card.id, { teamId: event.target.value })}
              >
                <option value="">请选择团队</option>
                {(card.teams ?? []).map((team) => (
                  <option key={team.id} value={team.id}>
                    {team.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1 text-sm">
              用途
              <select className="rounded-lg border border-stone-300 px-3 py-2" value={draft.purpose}
                onChange={(event) => patchDraft(card.id, { purpose: event.target.value })}>
                <option value="">请选择用途</option>
                <option value="类案对照">类案对照</option>
              </select>
            </label>
            <label className="flex flex-col gap-1 text-sm">
              有效期
              <input
                className="rounded-lg border border-stone-300 px-3 py-2"
                type="date"
                value={draft.validUntil}
                onChange={(event) => patchDraft(card.id, { validUntil: event.target.value })}
              />
            </label>
            <div className="flex flex-wrap gap-2">
              <button className="rounded-lg bg-stone-800 px-3 py-1 text-stone-50" type="button" onClick={() => void publish(card)}>
                审核发布
              </button>
              <button className="rounded-lg border border-stone-400 px-3 py-1" type="button" onClick={() => void withdraw(card)}>
                撤回
              </button>
            </div>
          </article>
        );
      })}
    </section>
  );
}

export function CardsPanel({
  base,
  token,
  matterId,
  roles,
  refreshId,
}: {
  base: string;
  token: string;
  matterId: number;
  roles: string[];
  refreshId: number;
}) {
  const [cards, setCards] = useState<CardRow[]>([]);
  const [matches, setMatches] = useState<CardRow[]>([]);
  const [detail, setDetail] = useState("");
  const [error, setError] = useState("");
  const [issueTitle, setIssueTitle] = useState("");
  const [changeReason, setChangeReason] = useState("");
  const [notice, setNotice] = useState("");
  const [adopting, setAdopting] = useState(false);
  const [tasks, setTasks] = useState<{ id: number; title: string }[]>([]);
  const request = useRef(0);
  const [stance, setStance] = useState("");
  const [jurisdiction, setJurisdiction] = useState("");
  const [ruleVersion, setRuleVersion] = useState("");
  const [procedureStage, setProcedureStage] = useState("");
  const [lawyerReview, setLawyerReview] = useState("");
  const lawyer = roles.includes("承办律师") || roles.includes("其他团队律师");

  async function loadCards() {
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/cards/`, token);
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setCards((result.body.results as CardRow[]) ?? []);
  }

  async function loadTasks() {
    const result = await apiRequest(base, "/api/v1/tasks/", token);
    const rows = (result.body.tasks ?? []) as { id: number; matter_id: number; title: string; kind: string }[];
    setTasks(rows.filter((row) => row.kind === "card_followup" && row.matter_id === matterId));
  }

  useEffect(() => {
    void loadCards();
    void loadTasks();
  }, [base, token, matterId, refreshId]);

  useEffect(() => {
    request.current += 1;
    setMatches([]);
    setDetail("");
    setNotice("");
  }, [base, token, matterId, refreshId, issueTitle, stance, jurisdiction, ruleVersion, procedureStage]);

  async function adopt(card: CardRow, question: string) {
    if (adopting) return;
    setAdopting(true);
    const result = await apiRequest(base, `/api/v1/cards/${card.id}/adopt/`, token, {
      method: "POST",
      body: JSON.stringify({ matter_id: matterId, question, card_version: card.version }),
    });
    setAdopting(false);
    if (!result.ok) {
      setNotice("");
      setMatches([]);
      setError(detailOf(result.body));
      return;
    }
    setError("");
    setNotice(result.status === 201 ? "已生成本案补证任务" : "该追问已采用，未重复创建任务");
    await loadTasks();
  }

  async function post(path: string, body: Record<string, unknown>) {
    const result = await apiRequest(base, path, token, { method: "POST", body: JSON.stringify(body) });
    if (!result.ok) {
      setError(detailOf(result.body));
      return null;
    }
    setError("");
    await loadCards();
    return result.body;
  }

  async function search() {
    const id = ++request.current;
    setMatches([]);
    setDetail("");
    setNotice("");
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/analogous/`, token, {
      method: "POST",
      body: JSON.stringify({
        issue_title: issueTitle,
        stance,
        jurisdiction,
        rule_version: ruleVersion,
        procedure_stage: procedureStage,
      }),
    });
    if (id !== request.current) return;
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setError("");
    setMatches((result.body.results as CardRow[]) ?? []);
    setDetail(noMatchLabel(result.body.results, String(result.body.detail ?? "")));
  }

  return (
    <section className="flex flex-col gap-3 rounded-xl border border-stone-300 bg-white p-4">
      <h2 className="text-lg font-semibold">案例卡与类案对照</h2>
      <p className="text-sm text-stone-500">只归档不发布也可以结案。跨案检索只使用获准案例卡。</p>
      {error ? <p className="text-red-800">{error}</p> : null}
      <label className="flex flex-col gap-1">
        争点
        <input className="rounded-lg border border-stone-300 px-3 py-2" placeholder="留空时按本案争点和材料核对" value={issueTitle} onChange={(event) => setIssueTitle(event.target.value)} />
      </label>
      <div className="grid gap-2 md:grid-cols-2">
        <label className="flex flex-col gap-1">
          代理立场
          <input className="rounded-lg border border-stone-300 px-3 py-2" value={stance} onChange={(event) => setStance(event.target.value)} />
        </label>
        <label className="flex flex-col gap-1">
          法域
          <input className="rounded-lg border border-stone-300 px-3 py-2" value={jurisdiction} onChange={(event) => setJurisdiction(event.target.value)} />
        </label>
        <label className="flex flex-col gap-1">
          规则版本
          <input className="rounded-lg border border-stone-300 px-3 py-2" value={ruleVersion} onChange={(event) => setRuleVersion(event.target.value)} />
        </label>
        <label className="flex flex-col gap-1">
          程序阶段
          <input className="rounded-lg border border-stone-300 px-3 py-2" value={procedureStage} onChange={(event) => setProcedureStage(event.target.value)} />
        </label>
      </div>
      <label className="flex flex-col gap-1">
        律师复盘
        <textarea
          className="min-h-20 rounded-lg border border-stone-300 px-3 py-2"
          value={lawyerReview}
          onChange={(event) => setLawyerReview(event.target.value)}
        />
      </label>
      <div className="flex flex-wrap gap-2">
        <button
          className="rounded-lg border border-stone-400 px-3 py-2"
          type="button"
          onClick={() =>
            void post(`/api/v1/matters/${matterId}/cards/`, {
              issue_title: issueTitle,
              stance,
              jurisdiction,
              rule_version: ruleVersion,
              procedure_stage: procedureStage,
              lawyer_review: lawyerReview,
            })
          }
        >
          生成案例卡草稿
        </button>
        <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void search()}>
          找所内类案
        </button>
        {lawyer && cards.length > 0 && <>
          <select aria-label="旧案变化原因" className="rounded-lg border border-stone-300 px-3 py-2"
            value={changeReason} onChange={(event) => setChangeReason(event.target.value)}>
            <option value="">选择旧案变化原因</option>
            <option value="judgment_changed">裁判变化</option>
            <option value="authorization_withdrawn">授权撤回</option>
            <option value="performance_changed">履行变化</option>
          </select>
          <button className="rounded-lg border border-stone-400 px-3 py-2 disabled:opacity-50"
            disabled={!changeReason} type="button"
            onClick={async () => {
              const result = await post(`/api/v1/matters/${matterId}/cards/recheck/`, { reason: changeReason });
              if (result) { setNotice(String(result.detail)); setChangeReason(""); }
            }}>
            登记旧案变化
          </button>
        </>}
      </div>
      {notice && <p role="status" className="text-green-900">{notice}</p>}
      {tasks.length > 0 && <div className="rounded-lg bg-stone-50 p-3">
        <h3 className="font-semibold">本案补证任务</h3>
        <ul>{tasks.map((task) => <li key={task.id}>{task.title}</li>)}</ul>
      </div>}
      {detail ? <p>{detail}</p> : null}
      <ul className="flex flex-col gap-2">
        {cards.map((card) => (
          <li key={card.id} className="rounded-lg border border-stone-200 p-2">
            <p>
              {card.title} · {card.status} · 版本 {card.version}
            </p>
            <p className="text-sm">{card.facts_and_evidence}</p>
            {card.status === "draft" || card.status === "needs_review" ? (
              <button
                className="mt-2 rounded-lg border border-stone-400 px-3 py-1"
                type="button"
                onClick={() =>
                  void post(`/api/v1/cards/${card.id}/submit/`, {
                    record_version: card.record_version,
                    lawyer_review: lawyerReview,
                    stance,
                    jurisdiction,
                    rule_version: ruleVersion,
                    procedure_stage: procedureStage,
                  })
                }
              >
                提交审核
              </button>
            ) : null}
            {lawyer && (card.status === "published" || card.status === "needs_review") ? (
              <button
                className="mt-2 ml-2 rounded-lg border border-stone-400 px-3 py-1"
                type="button"
                onClick={() => void post(`/api/v1/cards/${card.id}/withdraw/`, { record_version: card.record_version })}
              >
                撤回案例卡
              </button>
            ) : null}
          </li>
        ))}
      </ul>
      <ul className="flex flex-col gap-2">
        {matches.map((card) => (
          <li key={`match-${card.id}`} className="rounded-lg border border-stone-200 p-2">
            <p>{card.title} · 版本 {card.version}</p>
            <p>相似点：{(card.similarities ?? []).join(" ")}</p>
            <p>关键差异：{(card.differences ?? []).join(" ")}</p>
            <p>反例：{(card.counterexamples ?? []).join(" ")}</p>
            <p>不能照搬：{card.cannot_copy}</p>
            {lawyer
              ? (card.suggested_questions ?? []).map((question) => (
                  <button
                    key={question}
                    className="mt-1 mr-2 rounded-lg border border-stone-400 px-2 py-1"
                    type="button"
                    disabled={adopting}
                    onClick={() => void adopt(card, question)}
                  >
                    采用：{question}
                  </button>
                ))
              : null}
          </li>
        ))}
      </ul>
    </section>
  );
}
