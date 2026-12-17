import { describe, expect, it } from "vitest";
import {
  DESK_RELOAD_PATHS,
  DEVICE_KEY_STORAGE,
  deviceKey,
  filingButtonLabel,
  filingResultMessage,
  reassignButtonLabel,
  withdrawButtonLabel,
  intakeBody,
  lockedDesk,
  pendingFiling,
  reviewDecisionLabel,
  reviewStatusLabel,
} from "./desk";

describe("desk session", () => {
  it("clears the case when the screen locks", () => {
    const locked = lockedDesk();
    expect(locked.token).toBe("");
    expect(locked.notes).toBe("");
    expect(locked.matters).toEqual([]);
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
});
