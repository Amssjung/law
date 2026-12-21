import { describe, expect, it } from "vitest";
import {
  DESK_RELOAD_PATHS,
  DEVICE_KEY_STORAGE,
  deviceKey,
  filingButtonLabel,
  filingResultMessage,
  reassignButtonLabel,
  withdrawButtonLabel,
  bytesFromBase64,
  importBlockReason,
  intakeBody,
  lockedDesk,
  deskFailure,
  lostReceiptMessage,
  negotiationAuthorizesSigning,
  planCanBeConfirmed,
  signingActionLabel,
  signingDraftFor,
  withSigningDraft,
  isClientClaim,
  moneyLabel,
  isReceiptRecord,
  materialDraftFor,
  originalRequestHeaders,
  reuseRequestId,
  switchedMaterialDraft,
  textPreview,
  agentModeLabel,
  emptyHearingPermission,
  hearingSocketUrl,
  hearingTextStaysOffStorage,
  remainingSettlementLabel,
  noMatchLabel,
  cardPublishReady,
  canSaveEvidenceEdit,
  evidenceEditDraft,
  evidenceRevisionRequest,
  evidenceStanceLabel,
  pendingFiling,
  reviewDecisionLabel,
  reviewStatusLabel,
} from "./desk";

describe("desk session", () => {
  it("clears the case when the screen locks", () => {
    const health = { status: "ok", database: "ok", service_version: "0.1.0" };
    const locked = lockedDesk("https://firm.example", health, "已锁屏");
    expect(locked).toEqual({ base: "https://firm.example", health, message: "已锁屏" });
  });

  it("prioritizes a revoked session over a partial refresh failure", () => {
    const ok = { ok: true, status: 200, body: {} };
    const offline = { ok: false, status: 0, body: {} };
    const revoked = { ok: false, status: 401, body: {} };
    expect(deskFailure([ok, offline, revoked])).toBe(revoked);
    expect(deskFailure([ok, revoked, ok])).toBe(revoked);
    expect(deskFailure([ok, ok, offline])).toBe(offline);
    expect(deskFailure([ok, ok, ok])).toBeUndefined();
  });

  it("keeps a device identifier and does not invent a second one", () => {
    const values = new Map<string, string>();
    const storage = {
      getItem: (key: string) => values.get(key) ?? null,
      setItem: (key: string, value: string) => {
        values.set(key, value);
      },
    };
    const first = deviceKey(storage);
    const second = deviceKey(storage);
    expect(first).toBe(second);
    expect(values.has(DEVICE_KEY_STORAGE)).toBe(true);
    expect(values.size).toBe(1);
  });

  it("keeps related parties in the intake and distinguishes a filing request from an error", () => {
    expect(
      intakeBody({
        clientParty: " 客户甲 ",
        counterparty: "对方乙",
        relatedParties: "关联甲\n关联乙",
        matterType: "货款争议",
        urgentDate: "2026-12-17",
      }),
    ).toEqual({
      client_party: "客户甲",
      counterparty: "对方乙",
      related_parties: "关联甲\n关联乙",
      matter_type: "货款争议",
      urgent_date: "2026-12-17",
    });
    expect(filingButtonLabel()).toBe("提交立案申请");
    expect(withdrawButtonLabel()).toBe("撤回申请");
    expect(reassignButtonLabel()).toBe("重新指定承办律师");
    expect(reviewDecisionLabel("file_case", true)).toBe("确认立案");
    expect(reviewDecisionLabel("conflict_clearance", false)).toBe("放行");
    expect(
      pendingFiling(
        [
          { kind: "file_case", status: "pending", matter_id: 4 },
          { kind: "file_case", status: "returned", matter_id: 4 },
        ],
        4,
      )?.status,
    ).toBe("pending");
    expect(pendingFiling([{ kind: "conflict_clearance", status: "pending", matter_id: 4 }], 4)).toBeUndefined();
    expect(reviewStatusLabel("pending")).toBe("待审");
    expect(reviewStatusLabel("approved")).toBe("已批准");
    expect(reviewStatusLabel("returned")).toBe("已退回");
    expect(filingResultMessage(true, "已提交立案申请")).toEqual({ notice: "已提交立案申请", error: "" });
    expect(filingResultMessage(false, "请指定承办律师").error).toBe("请指定承办律师");
    expect(DESK_RELOAD_PATHS).toEqual(["/api/v1/workbench/", "/api/v1/matters/", "/api/v1/reviews/"]);
  });

  it("clears the staged file and confirmation when the case changes", () => {
    const current = { matterId: 4, confirmed: true, fileName: "old.txt", requestId: "request-old" };
    expect(switchedMaterialDraft(current, 4)).toEqual(current);
    expect(switchedMaterialDraft(current, 9)).toEqual(materialDraftFor(9));
    expect(lostReceiptMessage()).toContain("同一请求");
    expect(originalRequestHeaders("token-1", "0.1.0")).toEqual({
      Authorization: "Bearer token-1",
      "X-Client-Version": "0.1.0",
    });
  });

  it("keeps the same request id when the same file is retried", () => {
    const bytes = new Uint8Array([1, 2, 3]);
    const first = reuseRequestId(null, "receipt.txt", bytes, () => "request-1");
    const staged = { name: "receipt.txt", bytes, requestId: first };
    expect(reuseRequestId(staged, "receipt.txt", bytes, () => "request-2")).toBe("request-1");
    expect(reuseRequestId(staged, "other.txt", bytes, () => "request-2")).toBe("request-2");
    expect(importBlockReason("cleared", true, true)).toBe("未立案不能导入材料");
    expect(importBlockReason("filed", false, true)).toBe("请确认目标案件后再导入");
    expect(importBlockReason("filed", true, true)).toBe("");
    expect(bytesFromBase64("aGk=")).toEqual(new Uint8Array([104, 105]));
    expect(textPreview(new Uint8Array([228, 189, 160]), "note.txt")).toBe("你");
    expect(textPreview(new Uint8Array([1]), "scan.pdf")).toBe("");
  });

  it("loads an evidence link into the editor and keeps its judgment visible", () => {
    const link = {
      material_id: 4,
      page_number: 1,
      supports: false,
      support_scope: "quality",
      limitation: "仅证明交付",
      record_version: 2,
      status: "proposed",
    };
    expect(evidenceEditDraft(link)).toEqual({
      materialId: "4",
      page: "1",
      supports: false,
      scope: "quality",
      limitation: "仅证明交付",
      recordVersion: 2,
    });
    expect(evidenceStanceLabel(link)).toBe("待核 · 拟不支持 · 质量 · 仅证明交付");
    expect(evidenceStanceLabel({ ...link, status: "recorded" })).toBe("不支持 · 质量 · 仅证明交付");
  });

  it("keeps the evidence version from the start of editing", () => {
    const started = evidenceEditDraft({
      material_id: 4,
      page_number: 1,
      supports: true,
      support_scope: "delivery",
      limitation: "",
      record_version: 1,
    });
    const request = evidenceRevisionRequest({ ...started, page: "2" });
    expect(request.record_version).toBe(1);
    expect(request.supports).toBe(true);
    expect(request.source_page).toBe(2);
    expect(canSaveEvidenceEdit({ conflict: true })).toBe(false);
    const reloaded = evidenceEditDraft({
      material_id: 4,
      page_number: 1,
      supports: false,
      support_scope: "quality",
      limitation: "不支持质量验收",
      record_version: 3,
    });
    expect(evidenceRevisionRequest(reloaded).record_version).toBe(3);
    expect(canSaveEvidenceEdit({ conflict: false })).toBe(true);
  });

  it("keeps negotiation and a stopped model on the manual path", () => {
    expect(negotiationAuthorizesSigning("")).toBe(false);
    expect(negotiationAuthorizesSigning("可以谈")).toBe(false);
    expect(negotiationAuthorizesSigning("可以谈。")).toBe(false);
    expect(negotiationAuthorizesSigning("可以谈，不能签约")).toBe(false);
    expect(negotiationAuthorizesSigning("书面确认协议定稿")).toBe(false);
    expect(negotiationAuthorizesSigning("尚未书面确认")).toBe(false);
    expect(negotiationAuthorizesSigning("书面确认仅同意谈判")).toBe(false);
    expect(planCanBeConfirmed("")).toBe(false);
    expect(planCanBeConfirmed("可以谈")).toBe(false);
    expect(planCanBeConfirmed("可以谈。")).toBe(false);
    expect(planCanBeConfirmed("书面确认协议定稿")).toBe(true);
    expect(planCanBeConfirmed("尚未书面确认")).toBe(true);
    expect(planCanBeConfirmed("书面确认协议定稿。")).toBe(true);
    expect(signingActionLabel(false)).toBe("登记签约授权");
    expect(signingActionLabel(true)).toBe("更换签约授权");
    const drafts = withSigningDraft({}, 1, { voucher: "方案A凭证", authorizer: "甲" });
    const both = withSigningDraft(drafts, 2, { voucher: "方案B凭证", authorizer: "乙" });
    expect(signingDraftFor(both, 1).voucher).toBe("方案A凭证");
    expect(signingDraftFor(both, 2).voucher).toBe("方案B凭证");
    expect(signingDraftFor(both, 1).authorizer).toBe("甲");
    expect(signingDraftFor({}, 3).voucher).toBe("");
    expect(moneyLabel("100000.00", "USD")).toBe("100000.00 USD");
    expect(moneyLabel("800000.00", "CNY")).toBe("800000.00 CNY");
    expect(moneyLabel("-100000.00", "CNY")).toBe("-100000.00 CNY");
    expect(moneyLabel(null, "USD")).toBe("");
    expect(isClientClaim({ amount: "800000.00", kind: "client_claim", direction: "", origin: "manual" })).toBe(true);
    expect(isClientClaim({ amount: "100000.00", kind: "observed", direction: "income", origin: "manual" })).toBe(false);
    expect(isReceiptRecord({ kind: "observed", direction: "income", origin: "manual", attribution: "this_matter" })).toBe(true);
    expect(isReceiptRecord({ kind: "client_claim", direction: "", origin: "manual", attribution: "this_matter" })).toBe(false);
    expect(agentModeLabel({ backend: "fixture", simulated: true })).toBe("模拟结果");
    expect(agentModeLabel({ backend: "off" })).toBe("模型已停用，请改用人工录入");
  });

  it("keeps hearing permissions closed and hearing text out of storage", () => {
    expect(emptyHearingPermission()).toEqual({
      allow_device: false,
      allow_input: false,
      allow_analysis: false,
      allow_temporary: false,
      allow_retention: false,
      allow_filing: false,
      allow_transfer: false,
    });
    expect(hearingSocketUrl("http://127.0.0.1:8000", 3)).toBe("ws://127.0.0.1:8000/ws/v1/hearings/3/");
    const stored = new Map([["lawfirm.deviceKey", "device-demo"]]);
    const storage = {
      get length() {
        return stored.size;
      },
      key(index: number) {
        return [...stored.keys()][index] ?? null;
      },
      getItem(key: string) {
        return stored.get(key) ?? null;
      },
    };
    expect(hearingTextStaysOffStorage(storage, "M4MARK-DESK")).toBe(true);
    stored.set("hearing", "M4MARK-DESK");
    expect(hearingTextStaysOffStorage(storage, "M4MARK-DESK")).toBe(false);
  });

  it("keeps the unverified second installment visible after the first write-off", () => {
    expect(remainingSettlementLabel("300000.00", "")).toBe("和解款剩余 30 万元待核实");
    expect(remainingSettlementLabel("0.00", "")).toBe("");
  });

  it("says when no comparable card is available", () => {
    expect(noMatchLabel([], "")).toBe("在当前获准范围内未找到可比案例");
    expect(noMatchLabel([{ id: 1 }], "")).toBe("");
  });

  it("keeps card publication unchecked until the reviewer confirms each item", () => {
    expect(
      cardPublishReady({
        reuseAllowed: false,
        identityChecked: false,
        deidentified: false,
        teamId: "",
        purpose: "",
        validUntil: "",
      }),
    ).toBe(false);
    expect(
      cardPublishReady({
        reuseAllowed: true,
        identityChecked: true,
        deidentified: true,
        teamId: "2",
        purpose: "类案对照",
        validUntil: "2027-12-31",
      }),
    ).toBe(true);
  });
});
