import { Provenance, type Trace } from "@/Provenance";
import { useEffect, useRef, useState } from "react";
import { apiRequest, detailOf } from "@/api";
import { Retrieval } from "@/Retrieval";
import { DocumentReview } from "@/DocumentReview";
import { VolumeReview } from "@/VolumeReview";
import { JointAnalysis } from "@/JointAnalysis";
import { MatterRelations } from "@/MatterRelations";
import { ReviewMemory } from "@/ReviewMemory";
import { agentModeLabel, planCanBeConfirmed, signingDraftFor, withSigningDraft, type SigningDraft } from "@/desk";

type Capability = {
  backend: string;
  simulated: boolean;
  label: string;
  allowed_model?: string;
  purposes: { purpose: string; label: string; enabled: boolean; reason: string; retention?: string; model?: string; pinned?: boolean }[];
};

type Suggestion = {
  id: number | null;
  kind: string;
  candidate: string;
  material_id: number | null;
  material_version: number | null;
  page_number: number | null;
  occurred_on: string | null;
  support_quote: string;
  relation: string;
  unknown: string;
  next_step: string;
  amount: string | null;
  status: string;
  refusal: string;
};

type Communication = { id: number; body: string; created_at: string };

type SigningReview = {
  id: number;
  conclusion: string;
  voucher: string;
  authorizer: string;
  scope: string;
  valid_until: string;
  created_at: string;
};

type Decision = {
  needs_review?: boolean;
  basis_balance_id?: number | null;
  id: number;
  premise: string;
  options: string;
  change_reason: string;
  client_instruction: string;
  approved_body: string;
  lawyer_opinion: string;
  execution_note: string;
  status: string;
  record_version: number;
  signing_authorized: boolean;
  signing_status: string;
  signing_voucher: string;
  authorizer: string;
  scope: string;
  valid_until: string;
  signing_reviews?: SigningReview[];
  fresh_instruction_required: boolean;
};

const REVIEW_LABEL: Record<string, string> = {
  granted: "授权成立",
  rejected: "审核不通过",
  revoked: "撤销已有授权",
};

const RELATION_LABEL: Record<string, string> = {
  support: "支持",
  partial: "部分支持",
  contradict: "反驳",
  unrelated: "无关",
  insufficient: "依据不足",
  conflict: "存在矛盾",
};

type MaterialOption = { id: number; original_name: string; version_number: number };

function SourceExcerpt({ base, token, item }: { base: string; token: string; item: Suggestion }) {
  const [excerpt, setExcerpt] = useState<{ before: string; match: string; after: string } | null>(null);
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(false);
  if (!item.material_id || !item.page_number || !item.material_version || !item.support_quote) return null;

  async function showSource() {
    if (excerpt) {
      setExcerpt(null);
      return;
    }
    setLoading(true);
    setMessage("");
    try {
      const result = await apiRequest(base, `/api/v1/materials/${item.material_id}/`, token);
      const pages = Array.isArray(result.body.pages) ? result.body.pages : [];
      const page = pages.find((row) => row.page_number === item.page_number);
      const quote = item.support_quote.trim();
      const offset = typeof page?.text === "string" ? page.text.indexOf(quote) : -1;
      if (!result.ok || result.body.version_number !== item.material_version || !quote || offset < 0) {
        setMessage("无法核实该版本的引文，请重新检查材料和权限。");
        return;
      }
      setExcerpt({ before: page.text.slice(0, offset), match: quote, after: page.text.slice(offset + quote.length) });
    } catch {
      setMessage("读取原文失败，请检查连接后重试。");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="mt-2">
      <button type="button" className="text-amber-900 underline" disabled={loading} aria-expanded={!!excerpt} onClick={() => void showSource()}>
        {excerpt ? "收起原文" : "核对原文"} · 材料 {item.material_id} 第 {item.material_version} 版 第 {item.page_number} 页
      </button>
      {message ? <p role="alert">{message}</p> : null}
      {excerpt ? (
        <div className="mt-2 max-h-64 overflow-auto rounded bg-stone-50 p-3 whitespace-pre-wrap break-words">
          {excerpt.before}<mark ref={(node) => { node?.scrollIntoView({ block: "nearest" }); }}>{excerpt.match}</mark>{excerpt.after}
        </div>
      ) : null}
    </div>
  );
}

export function AgentPanel({ base, token, matterId, basisEpoch }: { base: string; token: string; matterId: number; basisEpoch: number }) {
  const [trace, setTrace] = useState<Trace | null>(null);
  const [basis, setBasis] = useState("");
  const generation = useRef(0);
  const [capability, setCapability] = useState<Capability | null>(null);
  const [materials, setMaterials] = useState<MaterialOption[]>([]);
  const [materialId, setMaterialId] = useState("");
  const [page, setPage] = useState("1");
  const [claim, setClaim] = useState("");
  const [instruction, setInstruction] = useState("");
  const [suggestions, setSuggestions] = useState<Suggestion[]>([]);
  const [communications, setCommunications] = useState<Communication[]>([]);
  const [reply, setReply] = useState("");
  const [premise, setPremise] = useState("");
  const [options, setOptions] = useState("");
  const [changeReason, setChangeReason] = useState("");
  const [approvedBody, setApprovedBody] = useState("");
  const [opinion, setOpinion] = useState("");
  const [executionNote, setExecutionNote] = useState("");
  const [signingDrafts, setSigningDrafts] = useState<Record<number, SigningDraft>>({});
  const [decisions, setDecisions] = useState<Decision[]>([]);
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function load() {
    const version = ++generation.current;
    setDraft("");
    const [cap, mats, ideas, decided, notes, report] = await Promise.all([
      apiRequest(base, "/api/v1/agent/capability/", token),
      apiRequest(base, `/api/v1/matters/${matterId}/materials/`, token),
      apiRequest(base, `/api/v1/matters/${matterId}/suggestions/`, token),
      apiRequest(base, `/api/v1/matters/${matterId}/decisions/`, token),
      apiRequest(base, `/api/v1/matters/${matterId}/communications/`, token),
      apiRequest(base, `/api/v1/matters/${matterId}/provenance/`, token),
    ]);
    if (version !== generation.current) return;
    setTrace(report.ok ? report.body as unknown as Trace : null);
    const failed = [cap, mats, ideas, decided, notes].find((result) => !result.ok);
    if (failed) {
      setError(detailOf(failed.body));
      setNotice("");
      setSuggestions([]);
      setDecisions([]);
      setCommunications([]);
      setMaterials([]);
      setDraft("");
      setCapability(null);
      return;
    }
    setCapability(cap.body as unknown as Capability);
    if (Array.isArray(mats.body.results)) {
      setMaterials(mats.body.results as MaterialOption[]);
    }
    if (Array.isArray(ideas.body.results)) {
      setSuggestions(ideas.body.results as Suggestion[]);
    }
    if (Array.isArray(decided.body.results)) {
      setDecisions(decided.body.results as Decision[]);
    }
    if (Array.isArray(notes.body.results)) {
      setCommunications(notes.body.results as Communication[]);
    }
    return true;
  }

  useEffect(() => {
    void load();
    return () => { ++generation.current; };
  }, [base, token, matterId, basisEpoch]);

  async function runSkill(skill: string, extra: Record<string, string | number> = {}) {
    setError("");
    setNotice("");
    const body: Record<string, string | number> = { skill, ...extra };
    if (materialId && (skill === "fact_extract" || skill === "evidence")) {
      body.source_material_id = Number(materialId);
      body.source_page = Number(page);
    }
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/skills/`, token, {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    const reason = typeof result.body.reason === "string" ? result.body.reason : "";
    setNotice(reason || (result.body.simulated ? "模拟结果" : "已生成候选建议"));
    const fresh = Array.isArray(result.body.suggestions) ? (result.body.suggestions as Suggestion[]) : [];
    const loaded = await load();
    if (loaded && fresh.some((item) => item.id == null)) {
      setSuggestions(fresh);
    }
  }

  async function accept(id: number) {
    const result = await apiRequest(base, `/api/v1/suggestions/${id}/accept/`, token, { method: "POST" });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setNotice("已采纳为待核事实，尚未确认。");
    await load();
  }

  async function saveReply() {
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/communications/`, token, {
      method: "POST",
      body: JSON.stringify({ body: reply }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setReply("");
    setNotice("已记录客户回复。");
    await load();
  }

  async function saveDecision() {
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/decisions/`, token, {
      method: "POST",
      body: JSON.stringify({
        ...(basis ? { basis_balance_id: Number(basis) } : {}),
        premise,
        options,
        change_reason: changeReason,
        client_instruction: instruction,
        approved_body: approvedBody,
        lawyer_opinion: opinion,
        execution_note: executionNote,
      }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setBasis("");
    const compact = instruction.replace(/[\s。．！？，、,.!?;；:：]/g, "");
    setNotice(compact === "可以谈" ? "可以谈尚未形成签约授权。" : "已记下方案。签约要单独登记凭证。");
    await load();
  }

  async function approve(decision: Decision) {
    const result = await apiRequest(base, `/api/v1/decisions/${decision.id}/approve/`, token, {
      method: "POST",
      body: JSON.stringify({ record_version: decision.record_version }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setNotice("已确认这个方案。签约要单独登记凭证。");
    await load();
  }

  function patchSigningDraft(decisionId: number, patch: Partial<SigningDraft>) {
    setSigningDrafts((current) => withSigningDraft(current, decisionId, patch));
  }

  async function authorize(decision: Decision, conclusion: "granted" | "rejected" | "revoked") {
    const draft = signingDraftFor(signingDrafts, decision.id);
    const result = await apiRequest(base, `/api/v1/decisions/${decision.id}/authorize/`, token, {
      method: "POST",
      body: JSON.stringify({
        record_version: decision.record_version,
        signing_voucher: draft.voucher,
        authorizer: draft.authorizer,
        scope: draft.scope,
        valid_until: draft.validUntil,
        review_status: conclusion,
      }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      await load();
      return;
    }
    setSigningDrafts((current) => {
      const next = { ...current };
      delete next[decision.id];
      return next;
    });
    setNotice(
      conclusion === "granted" ? "已按审核结论登记签约授权。" : conclusion === "rejected" ? "已记下审核不通过。" : "已撤销已有授权。",
    );
    await load();
  }

  async function revise(decision: Decision) {
    const result = await apiRequest(base, `/api/v1/decisions/${decision.id}/revise/`, token, {
      method: "POST",
      body: JSON.stringify({
        record_version: decision.record_version,
        approved_body: approvedBody,
        client_instruction: instruction,
        change_reason: changeReason || "条款已变更",
        ...(basis ? { basis_balance_id: Number(basis) } : {}),
      }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setDraft("");
    setBasis("");
    setNotice("条款已变更，须重新审核。期限提醒仍保留。");
    await load();
  }

  async function replaceInstruction(decision: Decision) {
    const result = await apiRequest(base, `/api/v1/decisions/${decision.id}/instruction/`, token, {
      method: "POST",
      body: JSON.stringify({ record_version: decision.record_version, client_instruction: instruction }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setNotice(detailOf(result.body) || "已更新客户指示。");
    await load();
  }

  async function saveExecution(decision: Decision) {
    const result = await apiRequest(base, `/api/v1/decisions/${decision.id}/execution/`, token, {
      method: "POST",
      body: JSON.stringify({ record_version: decision.record_version, execution_note: executionNote }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setNotice("已记下执行凭证。");
    await load();
  }

  async function makeDraft(decision: Decision) {
    const version = generation.current;
    setDraft("");
    const result = await apiRequest(base, `/api/v1/decisions/${decision.id}/draft/`, token, { method: "POST" });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    if (version !== generation.current) return;
    setDraft(typeof result.body.draft === "string" ? result.body.draft : "");
    setNotice(typeof result.body.reason === "string" && result.body.reason ? result.body.reason : "已生成对外草稿。");
  }

  const mode = capability ? agentModeLabel(capability) : "";

  return (
    <section className="mt-6 flex flex-col gap-3 rounded-xl border border-stone-300 p-4">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-lg font-semibold">建议与决定</h2>
        {mode ? <p className="text-sm text-stone-600">{mode}</p> : null}
        {capability?.backend === "ollama" && capability.allowed_model ? (
          <p className="text-sm text-stone-600">默认模型：{capability.allowed_model}</p>
        ) : null}
      </div>
      {capability?.purposes.filter((purpose) => purpose.enabled && purpose.pinned).map((purpose) => (
        <p key={purpose.purpose} className="text-sm text-stone-600">{purpose.label} · 固定使用 {purpose.model}</p>
      ))}
      {capability?.purposes.filter((purpose) => !purpose.enabled).map((purpose) => (
        <p key={purpose.purpose} className="text-sm text-stone-600">{purpose.label} · {purpose.reason}</p>
      ))}
      {error ? <p className="text-sm text-red-700">{error}</p> : null}
      {notice ? <p className="text-sm text-stone-700">{notice}</p> : null}
      <div className="grid gap-2 md:grid-cols-2">
        <select className="rounded-lg border border-stone-300 px-3 py-2" value={materialId} onChange={(event) => setMaterialId(event.target.value)}>
          <option value="">选择材料</option>
          {materials.map((item) => (
            <option key={item.id} value={item.id}>
              {item.original_name} 第{item.version_number}版
            </option>
          ))}
        </select>
        <input className="rounded-lg border border-stone-300 px-3 py-2" value={page} onChange={(event) => setPage(event.target.value)} placeholder="页码" />
      </div>
      <div className="flex flex-wrap gap-2">
        <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void runSkill("fact_extract")}>
          提取候选事实
        </button>
        <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void runSkill("timeline")}>
          整理时间线
        </button>
      </div>
      <MatterRelations key={`relations-${matterId}-${basisEpoch}`} base={base} token={token} matterId={matterId} />
      <VolumeReview key={`${matterId}-${basisEpoch}`} base={base} token={token} matterId={matterId} />
      <Retrieval key={matterId} base={base} token={token} matterId={matterId} />
      {capability?.backend === "off" && <ReviewMemory key={`memory-${matterId}`} base={base} token={token} matterId={matterId} />}
      {capability && capability.backend !== "off" && (
        <JointAnalysis base={base} token={token} matterId={matterId} materialId={materialId} page={page} />
      )}
      <input className="rounded-lg border border-stone-300 px-3 py-2" value={claim} onChange={(event) => setClaim(event.target.value)} placeholder="待核对的主张" />
      <button className="w-fit rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void runSkill("evidence", { claim })}>
        分析证据
      </button>
      {suggestions.map((item, index) => (
        <article key={item.id ?? `draft-${index}`} className="rounded-lg border border-stone-200 p-3 text-sm">
          <p>{item.status === "refused" ? item.refusal : item.candidate}</p>
          {item.relation ? <p className="text-stone-600">证据关系：{RELATION_LABEL[item.relation] ?? item.relation}</p> : null}
          {item.support_quote ? <p className="text-stone-600">引文：{item.support_quote}</p> : null}
          {item.unknown ? <p className="text-stone-600">待核：{item.unknown}</p> : null}
          {item.next_step ? <p className="text-stone-600">下一步：{item.next_step}</p> : null}
          {item.occurred_on ? <p className="text-stone-600">日期：{item.occurred_on}</p> : null}
          <SourceExcerpt key={`${item.material_id}-${item.page_number}-${item.support_quote}`} base={base} token={token} item={item} />
          {item.status === "proposed" && item.id != null && (item.kind === "fact" || item.kind === "event") ? (
            <button className="mt-2 rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void accept(item.id as number)}>
              采纳为待核事实
            </button>
          ) : null}
        </article>
      ))}
      <h3 className="font-semibold">沟通与决策</h3>
      <textarea className="rounded-lg border border-stone-300 px-3 py-2" value={reply} onChange={(event) => setReply(event.target.value)} placeholder="客户回复" />
      <button className="w-fit rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void saveReply()}>
        记录客户回复
      </button>
      {communications.length > 0 ? (
        <div className="flex flex-col gap-1 text-sm">
          <p className="font-semibold">沟通记录</p>
          {communications.map((item) => (
            <p key={item.id} className="text-stone-700">
              {item.body}
            </p>
          ))}
        </div>
      ) : null}
      <input className="rounded-lg border border-stone-300 px-3 py-2" value={instruction} onChange={(event) => setInstruction(event.target.value)} placeholder="客户指示" />
      {instruction.trim() ? (
        <p className="text-sm text-stone-700">
          {instruction.replace(/[\s。．！？，、,.!?;；:：]/g, "") === "可以谈"
            ? "可以谈尚未形成签约授权。"
            : "客户指示本身不会变成签约授权，签约要单独登记凭证。"}
        </p>
      ) : null}
      {trace ? <Provenance data={trace} value={basis} select={setBasis} refresh={() => void load()} /> :
        <button type="button" onClick={() => void load()}>重新读取来源与影响</button>}
      <input className="rounded-lg border border-stone-300 px-3 py-2" value={premise} onChange={(event) => setPremise(event.target.value)} placeholder="原方案前提" />
      <textarea className="rounded-lg border border-stone-300 px-3 py-2" value={options} onChange={(event) => setOptions(event.target.value)} placeholder="备选方案" />
      <input className="rounded-lg border border-stone-300 px-3 py-2" value={changeReason} onChange={(event) => setChangeReason(event.target.value)} placeholder="变更原因" />
      <input className="rounded-lg border border-stone-300 px-3 py-2" value={approvedBody} onChange={(event) => setApprovedBody(event.target.value)} placeholder="待确认的方案" />
      <input className="rounded-lg border border-stone-300 px-3 py-2" value={opinion} onChange={(event) => setOpinion(event.target.value)} placeholder="内部意见，不进入对外草稿" />
      <input className="rounded-lg border border-stone-300 px-3 py-2" value={executionNote} onChange={(event) => setExecutionNote(event.target.value)} placeholder="执行凭证" />
      <div className="flex flex-wrap gap-2">
        <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void runSkill("strategy", { client_instruction: instruction })}>
          复评策略
        </button>
        <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void saveDecision()}>
          记下决策
        </button>
      </div>
      {decisions.map((decision) => (
        <article key={decision.id} className="rounded-lg border border-stone-200 p-3 text-sm">
          <p>
            {decision.status === "approved" ? "已确认" : decision.status === "suspended" ? "已暂停" : "待审核"} · {decision.approved_body || "尚未写明方案"}
          </p>
          {decision.basis_balance_id && <p>方案 #{decision.id} · 引用核算 #{decision.basis_balance_id}</p>}
          {decision.needs_review && <p className="font-semibold text-red-800">依据已失效，方案及关联草稿须复核。原决定和授权记录保留。</p>}
          {decision.premise ? <p className="text-stone-600">前提：{decision.premise}</p> : null}
          {decision.options ? <p className="text-stone-600">备选方案：{decision.options}</p> : null}
          {decision.client_instruction ? <p className="text-stone-600">客户指示：{decision.client_instruction}</p> : null}
          {decision.change_reason ? <p className="text-stone-600">变更原因：{decision.change_reason}</p> : null}
          {decision.execution_note ? <p className="text-stone-600">执行凭证：{decision.execution_note}</p> : null}
          <p className="text-stone-600">
            {decision.signing_authorized ? "已有签约授权。填写新凭证会替代当前这一条。" : "尚未形成签约授权。授权是否成立由承办律师确认，凭证原文只留作依据。"}
          </p>
          {decision.signing_voucher ? <p className="text-stone-600">签约凭证：{decision.signing_voucher}</p> : null}
          {decision.authorizer ? <p className="text-stone-600">授权人：{decision.authorizer}</p> : null}
          {decision.scope ? <p className="text-stone-600">授权范围：{decision.scope}</p> : null}
          {decision.valid_until ? <p className="text-stone-600">有效期至：{decision.valid_until}</p> : null}
          {(decision.signing_reviews ?? []).map((review) => (
            <p key={review.id} className="text-stone-600">
              审核记录：{REVIEW_LABEL[review.conclusion] ?? review.conclusion}
              {review.voucher ? ` · ${review.voucher}` : ""}
            </p>
          ))}
          {decision.fresh_instruction_required ? <p className="text-stone-700">条款已变更，须取得新的客户指示。</p> : null}
          <div className="mt-2 flex flex-wrap gap-2">
            {!decision.needs_review && decision.status === "pending" && planCanBeConfirmed(decision.client_instruction) && !decision.fresh_instruction_required ? (
              <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void approve(decision)}>
                确认这个方案
              </button>
            ) : null}
            {!decision.needs_review && decision.status === "pending" ? (
              <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void replaceInstruction(decision)}>
                更新客户指示
              </button>
            ) : null}
            {!decision.needs_review && decision.status !== "suspended" ? (
              <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void saveExecution(decision)}>
                记下执行凭证
              </button>
            ) : null}
            {decision.status === "approved" ? (
              <>
                <input
                  className="rounded-lg border border-stone-300 px-2 py-1"
                  value={signingDraftFor(signingDrafts, decision.id).voucher}
                  onChange={(event) => patchSigningDraft(decision.id, { voucher: event.target.value })}
                  placeholder="签约授权凭证"
                />
                <input
                  className="rounded-lg border border-stone-300 px-2 py-1"
                  value={signingDraftFor(signingDrafts, decision.id).authorizer}
                  onChange={(event) => patchSigningDraft(decision.id, { authorizer: event.target.value })}
                  placeholder="授权人"
                />
                <input
                  className="rounded-lg border border-stone-300 px-2 py-1"
                  value={signingDraftFor(signingDrafts, decision.id).scope}
                  onChange={(event) => patchSigningDraft(decision.id, { scope: event.target.value })}
                  placeholder="授权范围"
                />
                <input
                  className="rounded-lg border border-stone-300 px-2 py-1"
                  type="date"
                  value={signingDraftFor(signingDrafts, decision.id).validUntil}
                  onChange={(event) => patchSigningDraft(decision.id, { validUntil: event.target.value })}
                />
                <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" disabled={decision.needs_review} onClick={() => void authorize(decision, "granted")}>
                  授权成立
                </button>
                <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void authorize(decision, "rejected")}>
                  审核不通过
                </button>
                {decision.signing_authorized ? (
                  <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void authorize(decision, "revoked")}>
                    撤销已有授权
                  </button>
                ) : null}
              </>
            ) : null}
            {decision.status === "approved" ? (
              <>
                <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void revise(decision)}>
                  条款有变，重新审核
                </button>
                <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" disabled={decision.needs_review} onClick={() => void makeDraft(decision)}>
                  生成对外草稿
                </button>
              </>
            ) : null}
          </div>
          <DocumentReview key={`${matterId}-${decision.id}-${decision.record_version}-${decision.needs_review}`}
            base={base} token={token} id={decision.id} />
        </article>
      ))}
      {draft && <div className="space-y-2 text-sm">
        <p>对外草稿：{draft}</p>
        <details>
          <summary className="cursor-pointer">临时改写草稿</summary>
          <p>仅在本窗口编辑，关闭案件或刷新后可能丢失。改写内容不会保存到记忆或发送。</p>
          <textarea key={draft} aria-label="临时改写草稿" className="min-h-32 w-full rounded border p-2"
            defaultValue={draft} autoComplete="off" spellCheck={false} />
        </details>
      </div>}
    </section>
  );
}
