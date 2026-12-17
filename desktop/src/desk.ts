export const DEVICE_KEY_STORAGE = "lawfirm.deviceKey";

export type DeskContent = {
  token: string;
  notes: string;
  matters: unknown[];
};

export function lockedDesk(): DeskContent {
  return { token: "", notes: "", matters: [] };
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

export function deviceKey(storage: Pick<Storage, "getItem" | "setItem">): string {
  const existing = storage.getItem(DEVICE_KEY_STORAGE);
  if (existing && existing.trim()) {
    return existing.trim();
  }
  const created = crypto.randomUUID();
  storage.setItem(DEVICE_KEY_STORAGE, created);
  return created;
}
