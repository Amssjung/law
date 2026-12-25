import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useEffect, useRef, useState } from "react";
import { apiRequest, apiUpload, detailOf } from "@/api";
import {
  bytesFromBase64,
  importBlockReason,
  lostReceiptMessage,
  materialDraftFor,
  canSaveEvidenceEdit,
  evidenceEditDraft,
  evidenceRevisionRequest,
  evidenceStanceLabel,
  isClientClaim,
  isReceiptRecord,
  moneyLabel,
  originalRequestHeaders,
  reuseRequestId,
  switchedMaterialDraft,
  textPreview,
  type StagedImport,
} from "@/desk";
import { CLIENT_VERSION } from "@/version";
import { PageCoverage, type StoredPage, type Coverage } from "@/PageCoverage";

type Receipt = {
  id: number;
  detail: string;
  sha256: string;
  original_name: string;
  version_number: number;
  duplicate: boolean;
};

type StoredMaterial = {
  id: number;
  original_name: string;
  content_type: string;
  version_number: number;
  parse_status: string;
  pages: StoredPage[];
  coverage?: Coverage;
};

type Confirmation = { record_version: number; body: string };

type FactRow = {
  id: number;
  body: string;
  amount: string | null;
  currency: string;
  status: string;
  record_version: number;
  source_material_id: number | null;
  source_page: number | null;
  attribution: string;
  direction: string;
  kind: string;
  origin: string;
  serial: string;
  occurred_on: string | null;
  sequence: number;
  page_text: string;
  confirmations?: Confirmation[];
};

type EvidenceRow = {
  id: number;
  material_id: number;
  original_name: string;
  version_number: number;
  page_number: number;
  supports: boolean;
  support_scope: string;
  limitation: string;
  status: string;
  record_version: number;
};

type IssueRow = { id: number; title: string; evidence: EvidenceRow[] };

type DeadlineRow = {
  id: number;
  trigger_event: string;
  verification_status: string;
  official_due_date: string | null;
  source_material_id: number | null;
  source_name: string;
  source_version: number | null;
  source_page: number | null;
  record_version: number;
  task_status: string | null;
  handlings?: { action: string; summary: string; created_at: string }[];
};

type RustFile = { name: string; bytes_base64: string };

const STATUS_LABEL: Record<string, string> = {
  open: "待核",
  confirmed: "已确认",
  proposed: "待核对建议",
  superseded: "已被后续核对替代",
};

function isEvidenceRow(value: unknown): value is EvidenceRow {
  if (!value || typeof value !== "object") {
    return false;
  }
  const row = value as Partial<EvidenceRow>;
  return typeof row.id === "number" && typeof row.record_version === "number" && typeof row.page_number === "number";
}

function newerEvidence(listed: EvidenceRow, conflict: EvidenceRow | null): EvidenceRow {
  if (conflict && conflict.id === listed.id && conflict.record_version > listed.record_version) {
    return conflict;
  }
  return listed;
}

export function MaterialsPanel({
  base,
  token,
  matterId,
  clientParty,
  onFactsChange,
}: {
  onFactsChange: () => void;
  base: string;
  token: string;
  matterId: number;
  clientParty: string;
}) {
  const draftRef = useRef(materialDraftFor(matterId));
  const [confirmed, setConfirmed] = useState(false);
  const [staged, setStaged] = useState<StagedImport | null>(null);
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [materials, setMaterials] = useState<Receipt[]>([]);
  const [preview, setPreview] = useState<StoredMaterial | null>(null);
  const [compare, setCompare] = useState<StoredMaterial | null>(null);
  const [located, setLocated] = useState<number | null>(null);
  const [originalUrl, setOriginalUrl] = useState("");
  const [compareUrl, setCompareUrl] = useState("");
  const generation = useRef(0);
  useEffect(() => () => { if (originalUrl) URL.revokeObjectURL(originalUrl); }, [originalUrl]);
  useEffect(() => () => { if (compareUrl) URL.revokeObjectURL(compareUrl); }, [compareUrl]);
  const [facts, setFacts] = useState<FactRow[]>([]);
  const [claimFactId, setClaimFactId] = useState("");
  const [receiptFactId, setReceiptFactId] = useState("");
  const [serialDrafts, setSerialDrafts] = useState<Record<number, string>>({});
  const [issues, setIssues] = useState<IssueRow[]>([]);
  const [deadlines, setDeadlines] = useState<DeadlineRow[]>([]);
  const [canConfirmDeadline, setCanConfirmDeadline] = useState(false);
  const [editingEvidenceId, setEditingEvidenceId] = useState<number | null>(null);
  const [evidenceRecordVersion, setEvidenceRecordVersion] = useState<number | null>(null);
  const [evidenceConflict, setEvidenceConflict] = useState(false);
  const [evidenceConflictCurrent, setEvidenceConflictCurrent] = useState<EvidenceRow | null>(null);
  const [deadlineEdit, setDeadlineEdit] = useState<{
    id: number;
    trigger: string;
    page: string;
    materialId: string;
    version: number;
  } | null>(null);
  const [activeFactId, setActiveFactId] = useState<number | null>(null);
  const [factType, setFactType] = useState("");
  const [factBody, setFactBody] = useState("");
  const [factAmount, setFactAmount] = useState("");
  const [factCurrency, setFactCurrency] = useState("CNY");
  const [factMaterialId, setFactMaterialId] = useState("");
  const [factPage, setFactPage] = useState("");
  const [factDate, setFactDate] = useState("");
  const [factSequence, setFactSequence] = useState("");
  const [issueTitle, setIssueTitle] = useState("");
  const [evidencePage, setEvidencePage] = useState("");
  const [evidenceScope, setEvidenceScope] = useState("delivery");
  const [evidenceSupports, setEvidenceSupports] = useState(true);
  const [evidenceLimitation, setEvidenceLimitation] = useState("");
  const [deadlineTrigger, setDeadlineTrigger] = useState("");
  const [deadlineDate, setDeadlineDate] = useState("");
  const [supersedesId, setSupersedesId] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const uploading = useRef(false);

  useEffect(() => {
    let stop = false;
    const unlisten = listen<string>("law-import-drop", (event) => {
      const path = event.payload;
      if (!path || stop) {
        return;
      }
      void stageFromPath(path);
    }, { target: "main" });
    return () => {
      stop = true;
      void unlisten.then((dispose) => dispose());
    };
  }, []);

  useEffect(() => {
    const cleared = switchedMaterialDraft(draftRef.current, matterId);
    draftRef.current = cleared;
    setConfirmed(cleared.confirmed);
    setStaged(null);
    uploading.current = false;
    setBusy(false);
    setReceipt(null);
    setPreview(null);
    setCompare(null);
    setMaterials([]);
    setFacts([]);
    setIssues([]);
    setDeadlines([]);
    setCanConfirmDeadline(false);
    setEditingEvidenceId(null);
    setEvidenceRecordVersion(null);
    setEvidenceConflict(false);
    setEvidenceConflictCurrent(null);
    setDeadlineEdit(null);
    setActiveFactId(null);
    setFactBody("");
    setFactAmount("");
    setFactMaterialId("");
    setFactPage("");
    setFactDate("");
    setFactSequence("");
    setIssueTitle("");
    setEvidencePage("");
    setEvidenceScope("delivery");
    setEvidenceSupports(true);
    setEvidenceLimitation("");
    setDeadlineTrigger("");
    setDeadlineDate("");
    setSupersedesId("");
    setNotice("");
    setError("");
    setOriginalUrl("");
    setCompareUrl("");
    void refresh();
    return () => {
      generation.current++;
      void invoke("close_comparison").catch(() => {});
    };
  }, [matterId, token, base]);

  async function stageFromPath(path: string) {
    const active = generation.current;
    try {
      const file = await invoke<RustFile>("read_dropped_file", { path });
      if (active === generation.current) stage(file);
    } catch (caught) {
      if (active !== generation.current) return;
      setError(typeof caught === "string" ? caught : "没有读到拖入的文件");
    }
  }

  function stage(file: RustFile) {
    if (uploading.current) return;
    setReceipt(null);
    const bytes = bytesFromBase64(file.bytes_base64);
    setStaged((current) => ({
      name: file.name,
      bytes,
      requestId: reuseRequestId(current, file.name, bytes, () => crypto.randomUUID()),
    }));
    setError("");
    setNotice(`已选择 ${file.name}。确认目标案件后才会上传。`);
  }

  async function refresh() {
    const active = generation.current;
    const [factResult, materialResult, issueResult, deadlineResult] = await Promise.all([
      apiRequest(base, `/api/v1/matters/${matterId}/facts/`, token),
      apiRequest(base, `/api/v1/matters/${matterId}/materials/`, token),
      apiRequest(base, `/api/v1/matters/${matterId}/issues/`, token),
      apiRequest(base, `/api/v1/matters/${matterId}/deadlines/`, token),
    ]);
    if (active !== generation.current) return;
    if (factResult.ok && Array.isArray(factResult.body.results)) {
      setFacts(factResult.body.results as FactRow[]);
    }
    if (materialResult.ok && Array.isArray(materialResult.body.results)) {
      setMaterials(materialResult.body.results as Receipt[]);
    }
    if (issueResult.ok && Array.isArray(issueResult.body.results)) {
      setIssues(issueResult.body.results as IssueRow[]);
    }
    if (deadlineResult.ok && Array.isArray(deadlineResult.body.results)) {
      setDeadlines(deadlineResult.body.results as DeadlineRow[]);
      setCanConfirmDeadline(deadlineResult.body.can_confirm === true);
    }
  }

  async function openStored(materialId: number, target: "preview" | "compare" | "window" = "preview") {
    const active = generation.current;
    const result = await apiRequest(base, `/api/v1/materials/${materialId}/`, token);
    if (active !== generation.current) return;
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    const stored = result.body as unknown as StoredMaterial;
    if (target === "window") {
      if (!stored.pages.length) {
        setError("材料尚无解析文本，请先在主窗口核对原件。");
        return;
      }
      try {
        await invoke("show_comparison", { material: {
          original_name: stored.original_name,
          version_number: stored.version_number,
          pages: stored.pages.map(({ page_number, text, label, status }) => ({
            page_number, text: status === "extracted" ? text : `【${label || "待核"}】请在主窗口核对原件。\n${text}`,
          })),
        } });
        if (active !== generation.current) await invoke("close_comparison");
      } catch (error) {
        setError(typeof error === "string" ? error : "无法打开对照窗口");
      }
      return;
    }
    const url = await fetchOriginal(materialId, stored.content_type);
    if (active !== generation.current) {
      if (url) URL.revokeObjectURL(url);
      return;
    }
    if (target === "compare") {
      setCompare(stored);
      setCompareUrl(url);
      return;
    }
    setLocated(null);
    setPreview(stored);
    setOriginalUrl(url);
  }

  async function retryCoverage(materialId: number) {
    const current = generation.current;
    const result = await apiRequest(base, `/api/v1/materials/${materialId}/`, token, {
      method: "POST", body: JSON.stringify({ action: "retry_coverage" }),
    });
    if (current !== generation.current) return;
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setNotice("已排队补算，请稍后刷新清单。");
    await openStored(materialId);
  }

  async function fetchOriginal(materialId: number, contentType: string) {
    const response = await fetch(`${base}/api/v1/materials/${materialId}/original/`, {
      headers: originalRequestHeaders(token, CLIENT_VERSION),
      cache: "no-store",
    });
    if (!response.ok) {
      setError(response.status === 403 ? "原件请求被拒绝" : "没有读到原件");
      return "";
    }
    const blob = await response.blob();
    return URL.createObjectURL(new Blob([blob], { type: contentType || blob.type }));
  }

  async function pickFile() {
    const active = generation.current;
    try {
      const file = await invoke<RustFile>("pick_import_file");
      if (active === generation.current) stage(file);
    } catch (caught) {
      if (active !== generation.current) return;
      setError(typeof caught === "string" ? caught : "没有选择文件");
    }
  }

  async function upload() {
    const reason = importBlockReason("filed", confirmed, staged !== null);
    if (reason || !staged) {
      setError(reason || "请选择要导入的文件");
      return;
    }
    if (uploading.current) return;
    const active = generation.current;
    uploading.current = true;
    setBusy(true);
    setReceipt(null);
    setNotice("");
    setError("");
    const fields: Record<string, string> = { request_id: staged.requestId };
    if (supersedesId) {
      fields.supersedes_id = supersedesId;
    }
    let result;
    try {
      result = await apiUpload(base, `/api/v1/matters/${matterId}/materials/`, token, staged, fields);
    } catch {
      if (active === generation.current) setError(lostReceiptMessage());
      return;
    } finally {
      if (active === generation.current) {
        uploading.current = false;
        setBusy(false);
      }
    }
    if (active !== generation.current) return;
    if (!result.ok) {
      const current = result.body.current;
      if (current && typeof current === "object") {
        const existing = current as Receipt;
        setReceipt(existing);
        await openStored(existing.id);
      }
      setError(detailOf(result.body));
      return;
    }
    const next = result.body as unknown as Receipt;
    setReceipt(next);
    setNotice(next.duplicate ? "这份材料已经收过，返回了原来的回执。" : "已收到材料");
    await openStored(next.id);
    if (active === generation.current) await refresh();
  }

  async function recordFact() {
    const body = factBody.trim();
    if (!body) {
      setError("请写下要记录的事实");
      return;
    }
    if (!factType) {
      setError("请选择事实类型：客户陈述、收入、支出或其他事实");
      return;
    }
    const payload: Record<string, string | number> = { body, fact_type: factType };
    if (factAmount.trim()) {
      payload.amount = factAmount.trim();
      payload.currency = factCurrency.trim() || "CNY";
    }
    if (factMaterialId) {
      payload.source_material_id = Number(factMaterialId);
    }
    if (factPage.trim()) {
      payload.source_page = Number(factPage);
    }
    if (factDate) {
      payload.occurred_on = factDate;
    }
    if (factSequence.trim()) {
      payload.sequence = Number(factSequence);
    }
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/facts/`, token, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setFactBody("");
    setFactType("");
    setFactAmount("");
    setFactPage("");
    setFactDate("");
    setFactSequence("");
    onFactsChange();
    setNotice("已记录事实，等待核实。");
    await refresh();
  }

  async function confirmFact(fact: FactRow) {
    const result = await apiRequest(base, `/api/v1/facts/${fact.id}/confirm/`, token, {
      method: "POST",
      body: JSON.stringify({ record_version: fact.record_version }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      await refresh();
      return;
    }
    onFactsChange();
    setNotice("已按当前版本确认。");
    await refresh();
  }

  async function attributeFact(fact: FactRow, attribution: string) {
    const result = await apiRequest(base, `/api/v1/facts/${fact.id}/attribute/`, token, {
      method: "POST",
      body: JSON.stringify({ record_version: fact.record_version, attribution }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      await refresh();
      return;
    }
    onFactsChange();
    setNotice(attribution === "unverified" ? "已撤回归属，请在来源与影响中核对关联方案。" :
      attribution === "this_matter" ? "已确认这笔属于本案。" : "已确认这笔不属于本案。");
    await refresh();
  }

  async function identifyFact(fact: FactRow) {
    const serial = (serialDrafts[fact.id] || "").trim();
    const result = await apiRequest(base, `/api/v1/facts/${fact.id}/identify/`, token, {
      method: "POST",
      body: JSON.stringify({ record_version: fact.record_version, serial }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      await refresh();
      return;
    }
    onFactsChange();
    setNotice("已按人工核对确认这笔交易。");
    await refresh();
  }

  async function reconcileFacts() {
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/reconcile/`, token, {
      method: "POST",
      body: JSON.stringify({ claim_fact_id: Number(claimFactId), receipt_fact_id: Number(receiptFactId) }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      await refresh();
      return;
    }
    const balance = result.body.balance as { amount?: string } | undefined;
    onFactsChange();
    setNotice(balance?.amount ? `核对后的余额是 ${balance.amount}。原陈述仍保留。` : "已核对余额。");
    await refresh();
  }

  async function recordDeadline() {
    const trigger = deadlineTrigger.trim();
    if (!trigger) {
      setError("请写下期限原文");
      return;
    }
    const payload: Record<string, string | number | boolean> = {
      trigger_event: trigger,
      original_timezone: "Asia/Shanghai",
      start_known: false,
    };
    if (factMaterialId) {
      payload.source_material_id = Number(factMaterialId);
    }
    if (factPage.trim()) {
      payload.source_page = Number(factPage);
    }
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/deadlines/`, token, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setDeadlineTrigger("");
    setNotice("已登记这条期限，起算点待核。");
    await refresh();
  }

  async function recordIssue() {
    const title = issueTitle.trim();
    if (!title) {
      setError("请写下争点");
      return;
    }
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/issues/`, token, {
      method: "POST",
      body: JSON.stringify({ title }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setIssueTitle("");
    setNotice("已记录争点。");
    await refresh();
  }

  async function linkIssue(issueId: number) {
    if (!factMaterialId) {
      setError("请选择要关联的材料");
      return;
    }
    const page = Number(evidencePage);
    if (!page) {
      setError("请填写来源页码");
      return;
    }
    const result = await apiRequest(base, `/api/v1/issues/${issueId}/evidence/`, token, {
      method: "POST",
      body: JSON.stringify({
        source_material_id: Number(factMaterialId),
        source_page: page,
        supports: evidenceSupports,
        support_scope: evidenceScope,
        limitation: evidenceLimitation.trim(),
      }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    onFactsChange();
    setNotice("已关联证据。");
    await refresh();
  }

  async function confirmEvidence(link: EvidenceRow) {
    const result = await apiRequest(base, `/api/v1/evidence/${link.id}/confirm/`, token, {
      method: "POST",
      body: JSON.stringify({ record_version: link.record_version }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      await refresh();
      return;
    }
    onFactsChange();
    setNotice("已确认这条证据关联。页面是否支持争点，仍以这里的判断为准。");
    await refresh();
  }

  function beginEvidenceEdit(link: EvidenceRow) {
    const draft = evidenceEditDraft(link);
    setEditingEvidenceId(link.id);
    setEvidenceRecordVersion(draft.recordVersion);
    setEvidenceConflict(false);
    setEvidenceConflictCurrent(null);
    setFactMaterialId(draft.materialId);
    setEvidencePage(draft.page);
    setEvidenceSupports(draft.supports);
    setEvidenceScope(draft.scope);
    setEvidenceLimitation(draft.limitation);
    setNotice("已载入原关联。未改动的判断会保持原样。");
    setError("");
  }

  async function reviseEvidence(link: EvidenceRow) {
    if (evidenceRecordVersion === null || !canSaveEvidenceEdit({ conflict: evidenceConflict })) {
      return;
    }
    const request = evidenceRevisionRequest({
      recordVersion: evidenceRecordVersion,
      materialId: factMaterialId,
      page: evidencePage,
      supports: evidenceSupports,
      scope: evidenceScope,
      limitation: evidenceLimitation,
    });
    const result = await apiRequest(base, `/api/v1/evidence/${link.id}/`, token, {
      method: "POST",
      body: JSON.stringify(request),
    });
    if (result.status === 409) {
      const current = result.body.current;
      setEvidenceConflict(true);
      setEvidenceConflictCurrent(isEvidenceRow(current) ? current : null);
      setError(detailOf(result.body));
      await refresh();
      return;
    }
    if (!result.ok) {
      setError(detailOf(result.body));
      await refresh();
      return;
    }
    setEditingEvidenceId(null);
    setEvidenceRecordVersion(null);
    setEvidenceConflict(false);
    setEvidenceConflictCurrent(null);
    onFactsChange();
    setNotice("已修正这条关联。页码核对后仍需再确认。");
    await refresh();
  }

  async function unlinkEvidence(link: EvidenceRow) {
    const result = await apiRequest(base, `/api/v1/evidence/${link.id}/unlink/`, token, {
      method: "POST",
      body: JSON.stringify({ record_version: link.record_version }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      await refresh();
      return;
    }
    onFactsChange();
    setNotice("已解除这条证据关联。");
    await refresh();
  }

  async function verifyDeadline(row: DeadlineRow) {
    if (!deadlineDate) {
      setError("起算点仍不清楚，不能确认期限");
      return;
    }
    const result = await apiRequest(base, `/api/v1/deadlines/${row.id}/verify/`, token, {
      method: "POST",
      body: JSON.stringify({
        record_version: row.record_version,
        start_known: true,
        official_due_date: deadlineDate,
      }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setDeadlineDate("");
    setNotice("已确认这条期限，核实任务完成。");
    await refresh();
  }

  function beginDeadlineEdit(row: DeadlineRow) {
    setDeadlineEdit({
      id: row.id,
      trigger: row.trigger_event,
      page: row.source_page ? String(row.source_page) : "",
      materialId: row.source_material_id ? String(row.source_material_id) : "",
      version: row.record_version,
    });
    setNotice("已载入这条待核期限。");
    setError("");
  }

  async function saveDeadlineEdit() {
    if (!deadlineEdit) {
      return;
    }
    const body: Record<string, string | number> = {
      record_version: deadlineEdit.version,
      trigger_event: deadlineEdit.trigger.trim(),
    };
    if (deadlineEdit.materialId) {
      body.source_material_id = Number(deadlineEdit.materialId);
    }
    if (deadlineEdit.page.trim()) {
      body.source_page = Number(deadlineEdit.page);
    }
    const result = await apiRequest(base, `/api/v1/deadlines/${deadlineEdit.id}/`, token, {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      await refresh();
      return;
    }
    setDeadlineEdit(null);
    setNotice("已修正这条待核期限，核实任务已同步。");
    await refresh();
  }

  async function withdrawDeadline(row: DeadlineRow) {
    const result = await apiRequest(base, `/api/v1/deadlines/${row.id}/withdraw/`, token, {
      method: "POST",
      body: JSON.stringify({ record_version: row.record_version }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      await refresh();
      return;
    }
    if (deadlineEdit?.id === row.id) {
      setDeadlineEdit(null);
    }
    setNotice("已撤销这条待核期限，对应待办已结束。");
    await refresh();
  }

  const active = facts.find((fact) => fact.id === activeFactId) ?? null;
  const pdfPage = located ?? (active && active.source_material_id === preview?.id ? active.source_page : null);
  const localText = staged ? textPreview(staged.bytes, staged.name) : "";

  return (
    <div className="flex flex-col gap-3 border-t border-stone-200 pt-3">
      <h3 className="text-lg font-semibold">案件材料</h3>
      <p className="text-sm text-stone-600">
        选择已立案的目标案件，导入 PDF 或纯文本。换案件后要重新确认。重复提交同一份文件会返回原来的回执。
      </p>
      <label className="flex items-center gap-2 text-sm">
        <input checked={confirmed} type="checkbox" onChange={(event) => setConfirmed(event.target.checked)} />
        确认导入到当前案件：{clientParty}
      </label>
      <label className="flex flex-col gap-1 text-sm">
        作为哪一版的修订
        <select className="rounded-lg border border-stone-300 px-3 py-2" value={supersedesId} disabled={busy} onChange={(event) => {
          setSupersedesId(event.target.value);
          if (staged) setStaged({ ...staged, requestId: crypto.randomUUID() });
          setReceipt(null);
          setError("");
          setNotice("");
        }}>
          <option value="">新材料，不替代旧版</option>
          {materials.map((item) => (
            <option key={item.id} value={String(item.id)}>
              第 {item.version_number} 版 · {item.original_name}
            </option>
          ))}
        </select>
      </label>
      <div className="flex flex-wrap gap-2">
        <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" disabled={busy} onClick={() => void pickFile()}>
          选择 PDF 或纯文本
        </button>
        <button className="rounded-lg bg-stone-800 px-3 py-2 text-stone-50 disabled:opacity-50" type="button" disabled={busy} onClick={() => void upload()}>
          导入到这个案件
        </button>
        <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void refresh()}>
          刷新材料
        </button>
      </div>
      {staged ? (
        <p className="text-sm">
          待导入：{staged.name} · 请求编号 {staged.requestId}
        </p>
      ) : (
        <p className="text-sm text-stone-500">也可以把 PDF 或纯文本拖进这个窗口。</p>
      )}
      {receipt ? (
        <p className="text-sm">
          回执：{receipt.detail} · {receipt.original_name} · 第 {receipt.version_number} 版 · {receipt.sha256.slice(0, 12)}
        </p>
      ) : null}
      <div className="flex flex-col gap-2">
        <p className="font-semibold">材料版本</p>
        {materials.length === 0 ? <p className="text-sm text-stone-500">这个案件还没有入库材料。</p> : null}
        {materials.map((item) => (
          <div key={item.id} className="flex flex-wrap gap-2 text-sm">
            <button className="rounded-lg border border-stone-300 px-3 py-2" type="button" onClick={() => void openStored(item.id)}>
              第 {item.version_number} 版 · {item.original_name}
            </button>
            <button className="rounded-lg border border-stone-300 px-3 py-2" type="button" onClick={() => void openStored(item.id, "compare")}>
              放到对照栏
            </button>
            <button className="rounded-lg border border-stone-300 px-3 py-2" type="button" onClick={() => void openStored(item.id, "window")}>
              独立窗口对照
            </button>
          </div>
        ))}
      </div>
      <div className="grid gap-3 md:grid-cols-2">
        <div className="flex flex-col gap-2">
          <p className="font-semibold">原件</p>
          {localText ? <pre className="whitespace-pre-wrap rounded-lg bg-stone-100 p-3 text-sm">{localText}</pre> : null}
          {originalUrl && preview?.content_type === "application/pdf" ? (
            <>
            <p className="text-sm text-stone-700">原件已载入</p>
            {pdfPage ? (
              <p className="text-sm text-stone-700">当前定位：第 {pdfPage} 页</p>
            ) : null}
            <iframe
              className="h-80 w-full rounded-lg border border-stone-200"
              key={pdfPage ?? 0}
              src={pdfPage ? `${originalUrl}#page=${pdfPage}` : originalUrl}
              title="原件页面"
            />
            </>
          ) : null}
          {preview ? (
            <PageCoverage key={preview.id} coverage={preview.coverage} pages={preview.pages}
              refresh={() => void openStored(preview.id)}
              retry={() => retryCoverage(preview.id)}
              locate={originalUrl && preview.content_type === "application/pdf" ? n => {
                setLocated(n);
                document.querySelector('iframe[title="原件页面"]')?.scrollIntoView({ block: "center" });
              } : undefined}
            />
          ) : (
            <p className="text-sm text-stone-500">入库后的原件和逐页文字会显示在这里。</p>
          )}
        </div>
        <div className="flex flex-col gap-2">
          <p className="font-semibold">对照</p>
          {compareUrl && compare?.content_type === "application/pdf" ? (
            <>
              <p className="text-sm text-stone-700">对照原件已载入</p>
              <iframe className="h-80 w-full rounded-lg border border-stone-200" src={compareUrl} title="对照原件" />
            </>
          ) : null}
          {compare?.pages.length ? (
            compare.pages.map((page) => (
              <article key={`${compare.id}-${page.page_number}`} className="rounded-lg border border-stone-200 p-3 text-sm">
                <p>
                  {compare.original_name} · 第 {page.page_number} 页 · {page.label ?? (page.status === "extracted" ? "已提取" : "待核")}
                </p>
                <pre className="mt-2 whitespace-pre-wrap">{page.text || "这一页没有可提取的文字。"}</pre>
              </article>
            ))
          ) : (
            <p className="text-sm text-stone-500">选择一份历史版本放到这里，和左边并排核对。</p>
          )}
        </div>
      </div>
      <div className="flex flex-col gap-2">
        <p className="font-semibold">人工记录</p>
        <select className="rounded-lg border border-stone-300 px-3 py-2" value={factType} onChange={(event) => setFactType(event.target.value)}>
          <option value="">请选择事实类型</option>
          <option value="client_claim">客户陈述</option>
          <option value="income">收入</option>
          <option value="expense">支出</option>
          <option value="other">其他事实</option>
        </select>
        <textarea
          className="min-h-20 rounded-lg border border-stone-300 px-3 py-2"
          placeholder="事实原文"
          value={factBody}
          onChange={(event) => setFactBody(event.target.value)}
        />
        <input
          className="rounded-lg border border-stone-300 px-3 py-2"
          placeholder="金额，可留空"
          value={factAmount}
          onChange={(event) => setFactAmount(event.target.value)}
        />
        <input
          className="rounded-lg border border-stone-300 px-3 py-2"
          placeholder="币种"
          value={factCurrency}
          onChange={(event) => setFactCurrency(event.target.value)}
        />
        <label className="flex flex-col gap-1 text-sm">
          来源材料
          <select className="rounded-lg border border-stone-300 px-3 py-2" value={factMaterialId} onChange={(event) => setFactMaterialId(event.target.value)}>
            <option value="">不关联材料</option>
            {materials.map((item) => (
              <option key={item.id} value={String(item.id)}>
                第 {item.version_number} 版 · {item.original_name}
              </option>
            ))}
          </select>
        </label>
        <div className="grid gap-2 md:grid-cols-3">
          <input className="rounded-lg border border-stone-300 px-3 py-2" placeholder="来源页码" value={factPage} onChange={(event) => setFactPage(event.target.value)} />
          <input className="rounded-lg border border-stone-300 px-3 py-2" type="date" value={factDate} onChange={(event) => setFactDate(event.target.value)} />
          <input className="rounded-lg border border-stone-300 px-3 py-2" placeholder="顺序" value={factSequence} onChange={(event) => setFactSequence(event.target.value)} />
        </div>
        <button className="w-fit rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void recordFact()}>
          记录事实
        </button>
        <input
          className="rounded-lg border border-stone-300 px-3 py-2"
          placeholder="期限原文"
          value={deadlineTrigger}
          onChange={(event) => setDeadlineTrigger(event.target.value)}
        />
        <button className="w-fit rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void recordDeadline()}>
          登记期限
        </button>
      </div>
      <div className="flex flex-col gap-2">
        <p className="font-semibold">事实时间线</p>
        {facts.length === 0 ? <p className="text-sm text-stone-500">解析只保留原文。事实由人工记录后再核实。</p> : null}
        {facts.map((fact) => (
          <div key={fact.id} className="rounded-lg border border-stone-300 p-3 text-sm">
            <button
              className="text-left"
              type="button"
              onClick={() => {
                setActiveFactId(fact.id);
                if (fact.source_material_id) {
                  void openStored(fact.source_material_id);
                }
              }}
            >
              {fact.sequence ? `${fact.sequence}. ` : ""}
              {fact.occurred_on ? `${fact.occurred_on} · ` : ""}
              {fact.body}
              {fact.amount ? ` · ${moneyLabel(fact.amount, fact.currency)}` : ""}
              {fact.amount ? ` · ${fact.attribution === "this_matter" ? "属于本案" : fact.attribution === "unrelated" ? "与本案无关" : "归属待核"}` : ""}
              {fact.source_page ? ` · 第 ${fact.source_page} 页` : ""}
              {` · ${STATUS_LABEL[fact.status] ?? fact.status} · 版本 ${fact.record_version}`}
            </button>
            {fact.status !== "confirmed" && fact.origin !== "balance" && fact.status !== "superseded" ? (
              <button className="ml-2 rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void confirmFact(fact)}>
                按这个版本确认
              </button>
            ) : null}
            {fact.status === "confirmed" && fact.amount && fact.origin !== "balance" ? (
              <span className="ml-2 inline-flex gap-2">
                <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void attributeFact(fact, "this_matter")}>
                  这笔属于本案
                </button>
                <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void attributeFact(fact, "unrelated")}>
                  这笔与本案无关
                </button>
                {fact.direction === "income" && fact.attribution !== "unverified" &&
                  <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void attributeFact(fact, "unverified")}>
                    撤回归属，转待核
                  </button>}
              </span>
            ) : null}
            {fact.serial ? <p className="mt-2 text-stone-600">流水号：{fact.serial}</p> : null}
            {fact.amount && fact.origin !== "balance" && fact.direction && !fact.serial ? (
              <span className="mt-2 inline-flex gap-2">
                <input
                  className="rounded-lg border border-stone-300 px-2 py-1"
                  placeholder="核对后的银行流水号"
                  value={serialDrafts[fact.id] ?? ""}
                  onChange={(event) => setSerialDrafts((current) => ({ ...current, [fact.id]: event.target.value }))}
                />
                <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void identifyFact(fact)}>
                  确认这笔交易
                </button>
              </span>
            ) : null}
            {fact.confirmations?.map((item) => (
              <p key={item.record_version} className="mt-2 text-stone-600">
                原确认（版本 {item.record_version}）：{item.body}
              </p>
            ))}
          </div>
        ))}
        <div className="grid gap-2 md:grid-cols-2">
          <select className="rounded-lg border border-stone-300 px-3 py-2" value={claimFactId} onChange={(event) => setClaimFactId(event.target.value)}>
            <option value="">客户陈述</option>
            {facts
              .filter((fact) => isClientClaim(fact))
              .map((fact) => (
                <option key={fact.id} value={fact.id}>
                  {fact.body} · {moneyLabel(fact.amount, fact.currency)}
                </option>
              ))}
          </select>
          <select className="rounded-lg border border-stone-300 px-3 py-2" value={receiptFactId} onChange={(event) => setReceiptFactId(event.target.value)}>
            <option value="">到账记录</option>
            {facts
              .filter((fact) => isReceiptRecord(fact))
              .map((fact) => (
                <option key={fact.id} value={fact.id}>
                  {fact.body} · {moneyLabel(fact.amount, fact.currency)}
                </option>
              ))}
          </select>
        </div>
        <button className="w-fit rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void reconcileFacts()} disabled={!claimFactId || !receiptFactId}>
          核对余额
        </button>
        {active ? (
          <article className="rounded-lg bg-stone-100 p-3 text-sm">
            <p className="font-semibold">这一条对应的页面</p>
            <pre className="mt-2 whitespace-pre-wrap">{active.page_text || "这一页还没有可核对的文字。"}</pre>
          </article>
        ) : null}
      </div>
      <div className="flex flex-col gap-2">
        <p className="font-semibold">争点</p>
        <input
          className="rounded-lg border border-stone-300 px-3 py-2"
          placeholder="争点"
          value={issueTitle}
          onChange={(event) => setIssueTitle(event.target.value)}
        />
        <button className="w-fit rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void recordIssue()}>
          建立争点
        </button>
        <div className="grid gap-2 md:grid-cols-2">
          <input className="rounded-lg border border-stone-300 px-3 py-2" placeholder="证据页码" value={evidencePage} onChange={(event) => setEvidencePage(event.target.value)} />
          <select className="rounded-lg border border-stone-300 px-3 py-2" value={evidenceScope} onChange={(event) => setEvidenceScope(event.target.value)}>
            <option value="delivery">交付</option>
            <option value="quality">质量</option>
            <option value="payment">付款</option>
            <option value="other">其他</option>
          </select>
        </div>
        <label className="flex items-center gap-2 text-sm">
          <input checked={evidenceSupports} type="checkbox" onChange={(event) => setEvidenceSupports(event.target.checked)} />
          这份材料支持该争点
        </label>
        <input
          className="rounded-lg border border-stone-300 px-3 py-2"
          placeholder="限制，例如只证明交付"
          value={evidenceLimitation}
          onChange={(event) => setEvidenceLimitation(event.target.value)}
        />
        {editingEvidenceId && !evidenceConflict ? (
          <p className="text-sm text-stone-600">正在编辑已有关联。页码、支持和限制都从原记录载入。保存使用的是开始编辑时的版本。</p>
        ) : null}
        {issues.length === 0 ? <p className="text-sm text-stone-500">系统不会从原文直接生成争点。</p> : null}
        {issues.map((issue) => (
          <article key={issue.id} className="rounded-lg border border-stone-300 p-3 text-sm">
            <p>{issue.title}</p>
            {issue.evidence?.map((link) => {
              const currentLink = newerEvidence(link, evidenceConflictCurrent);
              const editingThis = editingEvidenceId === link.id;
              return (
              <div key={link.id} className="mt-2 text-stone-600">
                <p>
                  {link.original_name} 第{link.version_number}版 · 第 {link.page_number} 页 · {evidenceStanceLabel(link)}
                </p>
                <div className="mt-1 flex flex-wrap gap-2">
                  {link.status === "proposed" ? (
                    <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void confirmEvidence(link)}>
                      确认这条关联
                    </button>
                  ) : null}
                  {editingThis && evidenceConflict ? (
                    <p className="w-full text-stone-800">
                      当前记录：第 {currentLink.page_number} 页 · {evidenceStanceLabel(currentLink)} · 版本 {currentLink.record_version}
                      。编辑开始时是版本 {evidenceRecordVersion}。请核对差异后重新载入，再决定是否修改。
                    </p>
                  ) : null}
                  <button
                    className="rounded-lg border border-stone-400 px-2 py-1"
                    type="button"
                    onClick={() => beginEvidenceEdit(currentLink)}
                  >
                    {editingThis && evidenceConflict ? "重新载入这条记录" : "编辑这条关联"}
                  </button>
                  {editingThis && canSaveEvidenceEdit({ conflict: evidenceConflict }) ? (
                    <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void reviseEvidence(link)}>
                      保存修正
                    </button>
                  ) : null}
                  <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void unlinkEvidence(link)}>
                    解除关联
                  </button>
                </div>
              </div>
              );
            })}
            <button className="mt-2 rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void linkIssue(issue.id)}>
              关联上面选择的材料
            </button>
          </article>
        ))}
      </div>
      <div className="flex flex-col gap-2">
        <p className="font-semibold">期限</p>
        {canConfirmDeadline ? (
          <input className="rounded-lg border border-stone-300 px-3 py-2" type="date" value={deadlineDate} onChange={(event) => setDeadlineDate(event.target.value)} />
        ) : null}
        {deadlines.length === 0 ? <p className="text-sm text-stone-500">导入或登记后，起算点不清的期限会留在待核。</p> : null}
        {deadlines.map((row) => (
          <article key={row.id} className="rounded-lg border border-stone-300 p-3 text-sm">
            <p>
              {row.source_name ? `${row.source_name} 第${row.source_version}版 · ` : ""}
              {row.trigger_event}
              {row.source_page ? ` · 第 ${row.source_page} 页` : ""}
              {` · ${row.verification_status === "verified" ? "已确认" : row.verification_status === "withdrawn" ? "已撤销" : "待核"}`}
              {row.official_due_date ? ` · ${row.official_due_date}` : ""}
            </p>
            {row.handlings?.map((item) => (
              <p key={item.created_at} className="mt-1 text-stone-600">
                处理记录：{item.summary}
              </p>
            ))}
            {row.verification_status === "unverified" ? (
              <div className="mt-2 flex flex-wrap gap-2">
                {canConfirmDeadline ? (
                  <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void verifyDeadline(row)}>
                    确认期限并完成核实
                  </button>
                ) : null}
                <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => beginDeadlineEdit(row)}>
                  编辑这条期限
                </button>
                <button className="rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void withdrawDeadline(row)}>
                  撤销这条待核期限
                </button>
              </div>
            ) : null}
            {deadlineEdit?.id === row.id ? (
              <div className="mt-2 flex flex-col gap-2">
                <input
                  className="rounded-lg border border-stone-300 px-3 py-2"
                  value={deadlineEdit.trigger}
                  onChange={(event) => setDeadlineEdit({ ...deadlineEdit, trigger: event.target.value })}
                />
                <input
                  className="rounded-lg border border-stone-300 px-3 py-2"
                  value={deadlineEdit.page}
                  onChange={(event) => setDeadlineEdit({ ...deadlineEdit, page: event.target.value })}
                />
                <button className="w-fit rounded-lg border border-stone-400 px-2 py-1" type="button" onClick={() => void saveDeadlineEdit()}>
                  保存期限修正
                </button>
              </div>
            ) : null}
            {row.verification_status === "verified" ? (
              <p className="mt-1 text-stone-600">核实任务{row.task_status === "done" ? "已完成" : "仍打开"}。期限仍需按截止日期履行。</p>
            ) : null}
          </article>
        ))}
      </div>
      {notice ? <p className="text-sm text-stone-800">{notice}</p> : null}
      {error ? <p className="text-sm text-red-800">{error}</p> : null}
    </div>
  );
}
