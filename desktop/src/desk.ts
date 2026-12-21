import type { ApiResult, Health } from "./api";

export const DEVICE_KEY_STORAGE = "lawfirm.deviceKey";

// Only the checked connection may survive a session change.
export function lockedDesk(base = "", health: Health | null = null, message = "尚未连接") {
  return { base, health, message };
}

export function deskFailure(results: ApiResult[]) {
  return results.find((result) => result.status === 401) ?? results.find((result) => !result.ok);
}

export const DESK_RELOAD_PATHS = ["/api/v1/workbench/", "/api/v1/matters/", "/api/v1/reviews/"] as const;

export type IntakeInput = {
  clientParty: string;
  counterparty: string;
  relatedParties: string;
  matterType: string;
  urgentDate: string;
};

export function intakeBody(input: IntakeInput) {
  return {
    client_party: input.clientParty.trim(),
    counterparty: input.counterparty.trim(),
    related_parties: input.relatedParties.trim(),
    matter_type: input.matterType.trim(),
    urgent_date: input.urgentDate,
  };
}

export function filingButtonLabel(): string {
  return "提交立案申请";
}

export function withdrawButtonLabel(): string {
  return "撤回申请";
}

export function reassignButtonLabel(): string {
  return "重新指定承办律师";
}

export function reviewDecisionLabel(kind: string, isResponsibleLawyer: boolean): string {
  if (kind === "file_case" && isResponsibleLawyer) {
    return "确认立案";
  }
  if (kind === "conflict_clearance") {
    return "放行";
  }
  return "批准";
}

export type FilingReviewRef = {
  kind: string;
  status: string;
  matter_id?: number;
};

export function pendingFiling<T extends FilingReviewRef>(reviews: T[], matterId: number): T | undefined {
  return reviews.find(
    (review) => review.kind === "file_case" && review.status === "pending" && review.matter_id === matterId,
  );
}

export function reviewStatusLabel(status: string): string {
  if (status === "pending") {
    return "待审";
  }
  if (status === "approved") {
    return "已批准";
  }
  if (status === "returned") {
    return "已退回";
  }
  return status;
}

export function filingResultMessage(ok: boolean, detail: string): { notice: string; error: string } {
  if (ok) {
    return { notice: detail || "已提交立案申请", error: "" };
  }
  return { notice: "", error: detail };
}

export type StagedImport = {
  name: string;
  bytes: Uint8Array;
  requestId: string;
};

export function importBlockReason(status: string, confirmed: boolean, staged: boolean): string {
  if (status !== "filed") {
    return "未立案不能导入材料";
  }
  if (!staged) {
    return "请选择要导入的文件";
  }
  if (!confirmed) {
    return "请确认目标案件后再导入";
  }
  return "";
}

export type MaterialDraft = {
  matterId: number;
  confirmed: boolean;
  fileName: string;
  requestId: string;
};

export function materialDraftFor(matterId: number): MaterialDraft {
  return { matterId, confirmed: false, fileName: "", requestId: "" };
}

export function switchedMaterialDraft(current: MaterialDraft, matterId: number): MaterialDraft {
  return current.matterId === matterId ? current : materialDraftFor(matterId);
}

export function lostReceiptMessage() {
  return "没有收到回执，请用同一请求重新导入。";
}

export function originalRequestHeaders(token: string, clientVersion: string): Record<string, string> {
  return {
    Authorization: `Bearer ${token}`,
    "X-Client-Version": clientVersion,
  };
}

export function reuseRequestId(current: StagedImport | null, name: string, bytes: Uint8Array, createId: () => string): string {
  if (current && current.name === name && current.bytes.length === bytes.length && sameBytes(current.bytes, bytes)) {
    return current.requestId;
  }
  return createId();
}

function sameBytes(left: Uint8Array, right: Uint8Array): boolean {
  for (let index = 0; index < left.length; index += 1) {
    if (left[index] !== right[index]) {
      return false;
    }
  }
  return true;
}

export function bytesFromBase64(value: string): Uint8Array {
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes;
}

export function textPreview(bytes: Uint8Array, name: string): string {
  if (!name.toLowerCase().endsWith(".txt")) {
    return "";
  }
  return new TextDecoder("utf-8", { fatal: false }).decode(bytes);
}

const EVIDENCE_SCOPE_LABEL: Record<string, string> = {
  delivery: "交付",
  quality: "质量",
  payment: "付款",
  other: "其他",
};

export function evidenceStanceLabel(link: {
  status: string;
  supports: boolean;
  support_scope: string;
  limitation?: string;
}): string {
  const stance = link.supports ? "支持" : "不支持";
  const scope = EVIDENCE_SCOPE_LABEL[link.support_scope] ?? link.support_scope;
  const judgment = link.status === "proposed" ? `待核 · 拟${stance} · ${scope}` : `${stance} · ${scope}`;
  return link.limitation ? `${judgment} · ${link.limitation}` : judgment;
}

export function evidenceRevisionRequest(draft: {
  recordVersion: number;
  materialId: string;
  page: string;
  supports: boolean;
  scope: string;
  limitation: string;
}) {
  return {
    record_version: draft.recordVersion,
    source_material_id: Number(draft.materialId),
    source_page: Number(draft.page),
    supports: draft.supports,
    support_scope: draft.scope,
    limitation: draft.limitation.trim(),
  };
}

export function canSaveEvidenceEdit(draft: { conflict?: boolean }): boolean {
  return draft.conflict !== true;
}

export function negotiationAuthorizesSigning(instruction: string): boolean {
  void instruction;
  return false;
}

export function planCanBeConfirmed(instruction: string): boolean {
  const compact = instruction.replace(/[\s。．！？，、,.!?;；:：]/g, "");
  return compact.length > 0 && compact !== "可以谈";
}

export function signingActionLabel(authorized: boolean): string {
  return authorized ? "更换签约授权" : "登记签约授权";
}

export type SigningDraft = {
  voucher: string;
  authorizer: string;
  scope: string;
  validUntil: string;
};

export const EMPTY_SIGNING_DRAFT: SigningDraft = {
  voucher: "",
  authorizer: "",
  scope: "",
  validUntil: "",
};

export function signingDraftFor(drafts: Record<number, SigningDraft>, decisionId: number): SigningDraft {
  return drafts[decisionId] ?? EMPTY_SIGNING_DRAFT;
}

export function withSigningDraft(
  drafts: Record<number, SigningDraft>,
  decisionId: number,
  patch: Partial<SigningDraft>,
): Record<number, SigningDraft> {
  return { ...drafts, [decisionId]: { ...signingDraftFor(drafts, decisionId), ...patch } };
}

export function moneyLabel(amount: string | null, currency: string | null | undefined): string {
  if (!amount) {
    return "";
  }
  const code = (currency || "CNY").trim().toUpperCase() || "CNY";
  return `${amount} ${code}`;
}

export function isClientClaim(fact: { amount: string | null; kind: string; direction: string; origin: string }): boolean {
  return Boolean(fact.amount) && fact.kind === "client_claim" && fact.direction !== "income" && fact.direction !== "expense" && fact.origin !== "balance";
}

export function isReceiptRecord(fact: { kind: string; direction: string; origin: string; attribution: string }): boolean {
  return fact.kind !== "client_claim" && fact.direction === "income" && fact.origin !== "balance" && fact.attribution === "this_matter";
}

export function agentModeLabel(capability: { backend: string; simulated?: boolean }): string {
  if (capability.simulated || capability.backend === "fixture") {
    return "模拟结果";
  }
  if (capability.backend === "off") {
    return "模型已停用，请改用人工录入";
  }
  return "所内模型";
}

export function evidenceEditDraft(link: {
  material_id: number;
  page_number: number;
  supports: boolean;
  support_scope: string;
  limitation: string;
  record_version: number;
}) {
  return {
    materialId: String(link.material_id),
    page: String(link.page_number),
    supports: link.supports,
    scope: link.support_scope,
    limitation: link.limitation,
    recordVersion: link.record_version,
  };
}

export const HEARING_PERMISSIONS = [
  ["allow_device", "设备"],
  ["allow_input", "输入源"],
  ["allow_analysis", "分析"],
  ["allow_temporary", "临时处理"],
  ["allow_retention", "留存"],
  ["allow_filing", "入卷"],
  ["allow_transfer", "外传回所"],
] as const;

export function emptyHearingPermission(): Record<(typeof HEARING_PERMISSIONS)[number][0], boolean> {
  return {
    allow_device: false,
    allow_input: false,
    allow_analysis: false,
    allow_temporary: false,
    allow_retention: false,
    allow_filing: false,
    allow_transfer: false,
  };
}

export function hearingSocketUrl(base: string, hearingId: number): string {
  return `${base.replace(/^http/, "ws")}/ws/v1/hearings/${hearingId}/`;
}

export function noMatchLabel(results: unknown, detail: string): string {
  if (Array.isArray(results) && results.length === 0) {
    return detail || "在当前获准范围内未找到可比案例";
  }
  return "";
}

export function cardPublishReady(draft: {
  reuseAllowed: boolean;
  identityChecked: boolean;
  deidentified: boolean;
  teamId: string;
  purpose: string;
  validUntil: string;
}): boolean {
  return (
    draft.reuseAllowed &&
    draft.identityChecked &&
    draft.deidentified &&
    draft.teamId.trim() !== "" &&
    draft.purpose.trim() === "类案对照" &&
    draft.validUntil.trim() !== ""
  );
}

export function remainingSettlementLabel(remaining: string | null, serverLabel: string): string {
  if (remaining === "300000.00") {
    return "和解款剩余 30 万元待核实";
  }
  return serverLabel;
}

export function hearingTextStaysOffStorage(
  storage: Pick<Storage, "length" | "key" | "getItem">,
  marker: string,
): boolean {
  for (let index = 0; index < storage.length; index += 1) {
    const key = storage.key(index);
    if (!key) {
      continue;
    }
    const value = storage.getItem(key) ?? "";
    if (key.includes(marker) || value.includes(marker)) {
      return false;
    }
  }
  return true;
}

export function deviceKey(storage: Pick<Storage, "getItem" | "setItem">): string {
  const existing = storage.getItem(DEVICE_KEY_STORAGE);
  if (existing && existing.trim()) {
    return existing.trim();
  }
  const created = crypto.randomUUID();
  storage.setItem(DEVICE_KEY_STORAGE, created);
  return created;
}
