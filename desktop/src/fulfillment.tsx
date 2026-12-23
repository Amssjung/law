import { useEffect, useState } from "react";
import { apiRequest, detailOf } from "@/api";
import { remainingSettlementLabel } from "@/desk";

type Obligation = {
  id: number;
  label: string;
  amount: string;
  currency: string;
  due_on: string | null;
  status: string;
  voucher_material_id: number | null;
  record_version: number;
};

type Handover = {
  id: number;
  kind: string;
  reason: string;
  pause_scope: string;
  review_on: string | null;
  contact: string;
  done_items: string;
  pending_items: string;
  next_deadline: string;
  materials_destination: string;
  receiver_name: string;
  status: string;
  record_version: number;
};

type Standing = {
  engagement_status: string;
  procedure_status: string;
  performance_status: string;
  outcome: string;
  remaining_label: string;
  closed: boolean;
  settlement_fixed: boolean;
  restarted_matter_id: number | null;
  previous_matter_id: number | null;
  close: { end_reason: string; known_result: string } | null;
  archive_locked: boolean;
  record_version: number;
  can_approve: boolean;
  amounts: {
    client_statement: string | null;
    reconciled_balance: string | null;
    settlement_amount: string | null;
    remaining_unverified: string | null;
  };
  obligations: Obligation[];
  handovers: Handover[];
  archive: { id: number; summary: string; status: string; locked: boolean; record_version: number; catalog: Material[]; missing_items: string[] } | null;
};

const ENGAGEMENT: Record<string, string> = {
  active: "委托进行中",
  paused: "客户暂缓",
  ended: "委托结束",
  transferred: "已转所",
};
const PROCEDURE: Record<string, string> = {
  ongoing: "程序进行中",
  first_instance_ended: "一审阶段结束",
  appeal_pending: "上诉待处理",
  unknown: "程序结果未知",
};
const PERFORMANCE: Record<string, string> = {
  not_started: "尚未开始履行",
  in_progress: "履行进行中",
  pending_verify: "仍有待核款项",
  paid: "已核销付清",
  unknown: "履行结果未知",
};

type Material = { id: number; original_name: string; version_number: number };
type Check = {
  can_close: boolean;
  handover_recorded: boolean;
  handover_unclaimed: boolean;
  remaining_unverified: string;
  remaining_deadlines: {
    id: number; trigger_event: string; official_due_date: string | null; record_version: number;
  }[];
};
const KINDS: Record<string, string> = {
  pause: "客户暂缓", terminate: "解除委托", lawyer_exit: "律师退出", stage_end: "一审委托结束", transfer: "转所",
};
const CHECKS = {
  remaining_deadlines_checked: "已核对剩余期限",
  handover_recorded: "已核对移交责任人",
  client_notified: "已告知客户",
  materials_returned: "已核对材料返还",
  fees_recorded: "已核对费用",
};
const input = "min-w-0 rounded-lg border border-stone-300 px-3 py-2";
const button = "w-fit rounded-lg border border-stone-400 px-3 py-2 disabled:opacity-40";
const primary = "w-fit rounded-lg bg-stone-800 px-3 py-2 text-white disabled:opacity-40";
const group = "flex flex-col gap-3 rounded-lg border border-stone-200 p-3";
const grid = "grid gap-3 sm:grid-cols-2";
type Post = (path: string, body: Record<string, unknown>) => Promise<boolean>;

function Field({ name, label, type = "text", optional = false, value = "" }: {
  name: string; label: string; type?: string; optional?: boolean; value?: string;
}) {
  return <label className="flex min-w-0 flex-col gap-1">{label}
    <input className={input} name={name} type={type} required={!optional} defaultValue={value}
      maxLength={300} min={type === "number" ? "0.01" : undefined} step={type === "number" ? "0.01" : undefined} />
  </label>;
}

function values(form: HTMLFormElement) {
  const result: Record<string, string> = {};
  new FormData(form).forEach((value, key) => { result[key] = String(value).trim(); });
  return result;
}

function HandoverForm({ root, post }: { root: string; post: Post }) {
  const [kind, setKind] = useState("stage_end");
  return <form className={group} onSubmit={async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    if (await post(root + "handovers/", { ...values(form), kind })) {
      form.reset();
      setKind("stage_end");
    }
  }}>
    <h3 className="font-semibold">交接清单</h3>
    <label className="flex flex-col gap-1">移交类型
      <select className={input} value={kind} onChange={(event) => setKind(event.target.value)}>
        {Object.entries(KINDS).map(([id, text]) => <option key={id} value={id}>{text}</option>)}
      </select>
    </label>
    <div className={grid}>
      <Field label="移交原因" name="reason" />
      <Field label="拟接手人（待签收）" name="receiver_name" optional />
      {kind === "pause" && <>
        <Field label="暂缓范围" name="pause_scope" />
        <Field label="复查日期" name="review_on" type="date" />
        <Field label="暂缓联系人" name="contact" />
      </>}
      <Field label="已办事项" name="done_items" optional />
      <Field label="未办事项" name="pending_items" optional />
      <Field label="下一期限及依据" name="next_deadline" optional />
      <Field label="材料原件去向" name="materials_destination" optional />
    </div>
    <button className={button}>登记移交</button>
  </form>;
}

function CloseForm({ check, root, post }: { check: Check; root: string; post: Post }) {
  return <form className={group} onSubmit={(event) => {
    event.preventDefault();
    const fields = values(event.currentTarget);
    const checked = Object.fromEntries(Object.keys(CHECKS).map((key) => [key, fields[key] === "on"]));
    const versions = Object.fromEntries(check.remaining_deadlines.map((row) => [row.id, row.record_version]));
    void post(root + "close/", { ...fields, ...checked, deadline_versions: versions });
  }}>
    <h3 className="font-semibold">结案核对</h3>
    <p>待核余款 {check.remaining_unverified} 元 · {!check.handover_recorded ? "尚未登记移交" :
      check.handover_unclaimed ? "移交待接收" : "全部移交已签收"}</p>
    <p>剩余期限 {check.remaining_deadlines.length} 项</p>
    {check.remaining_deadlines.map((row) => <p key={row.id}>{row.trigger_event} · {row.official_due_date ?? "日期待核"}</p>)}
    {check.can_close ? <>
      {Object.entries(CHECKS).map(([key, text]) => <label key={key} className="flex gap-2">
        <input type="checkbox" name={key} required />{text}
      </label>)}
      <Field name="end_reason" label="结束原因" />
      <Field name="known_result" label="截至移交日的已知结果" />
      <button className={primary}>批准结案</button>
    </> : <p>请先完成移交签收并核清全部款项。</p>}
  </form>;
}

function ArchivePanel({ standing, root, post }: { standing: Standing; root: string; post: Post }) {
  const archive = standing.archive;
  const [summary, setSummary] = useState(archive?.summary ?? "");
  const [missing, setMissing] = useState(archive?.missing_items.join("\n") ?? "");
  const changed = summary !== (archive?.summary ?? "") || missing !== (archive?.missing_items.join("\n") ?? "");
  return <div className={group}>
    <h3 className="font-semibold">{standing.archive_locked ? "归档版本已锁定。" : "归档整理"}</h3>
    <p>结束原因 · {standing.close?.end_reason}</p>
    <p>已知结果 · {standing.close?.known_result}</p>
    {!standing.archive_locked && <>
      <label className="flex flex-col gap-1">归档摘要
        <textarea className={input} value={summary} placeholder="首次留空时按结案记录生成" onChange={(e) => setSummary(e.target.value)} />
      </label>
      <label className="flex flex-col gap-1">缺件清单（每行一项）
        <textarea className={input} value={missing} onChange={(e) => setMissing(e.target.value)} />
      </label>
      <button className={button} type="button" onClick={() => void post(root + "archive/", {
        record_version: archive?.record_version, summary, missing_items: missing.split("\n").filter((line) => line.trim()),
      })}>整理归档目录</button>
    </>}
    {archive && <>
      <p className="whitespace-pre-wrap">已保存摘要 · {archive.summary}</p>
      <p>目录 {archive.catalog.length} 项，缺件 {archive.missing_items.length} 项</p>
      <ul>{archive.catalog.map((item) => <li key={item.id}>{item.original_name} · 版本 {item.version_number}</li>)}</ul>
      {archive.missing_items.map((item, i) => <p key={i}>缺件 · {item}</p>)}
      {standing.can_approve && !archive.locked && <>
        {changed && <p>请先保存修改并核对归档目录。</p>}
        <button className={primary} disabled={changed} type="button"
          onClick={() => void post(root + "archive/approve/", { record_version: archive.record_version })}>批准归档</button>
      </>}
    </>}
    {standing.restarted_matter_id ? <p>已关联重启事项 #{standing.restarted_matter_id}</p> :
      standing.archive_locked && standing.can_approve && <form className={group} onSubmit={(event) => {
        event.preventDefault();
        void post(root + "restart/", values(event.currentTarget));
      }}>
        <h3 className="font-semibold">重启复核</h3>
        <Field label="复核委托范围" name="scope" />
        <Field label="复核客户指示权" name="instruction_authority" />
        <Field label="复核授权依据" name="authorization_basis" />
        <button className={primary}>重启案件并申请冲突初筛</button>
      </form>}
  </div>;
}

export function FulfillmentPanel({ base, token, matterId, onChange, basisEpoch }: {
  basisEpoch: number;
  base: string; token: string; matterId: number; onChange: () => void;
}) {
  const root = "/api/v1/matters/" + matterId + "/";
  const [standing, setStanding] = useState<Standing | null>(null);
  const [materials, setMaterials] = useState<Material[]>([]);
  const [check, setCheck] = useState<Check | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function load() {
    setBusy(true);
    setCheck(null);
    const [result, files] = await Promise.all([
      apiRequest(base, root + "standing/", token), apiRequest(base, root + "materials/", token),
    ]);
    setBusy(false);
    if (!result.ok || !files.ok) {
      setStanding(null);
      setMaterials([]);
      setError(detailOf(result.ok ? files.body : result.body));
      return;
    }
    setError("");
    setStanding(result.body as unknown as Standing);
    setMaterials(files.body.results as Material[]);
  }
  useEffect(() => { void load(); }, [base, token, matterId, basisEpoch]);

  async function post(path: string, body: Record<string, unknown>) {
    if (busy) return false;
    setBusy(true);
    const result = await apiRequest(base, path, token, { method: "POST", body: JSON.stringify(body) });
    setBusy(false);
    if (!result.ok) {
      setError(detailOf(result.body));
      if (result.status === 409) setCheck(null);
      if (result.status === 401 || result.status === 404) setStanding(null);
      return false;
    }
    setError("");
    setCheck(null);
    if (path === root + "restart/") await load();
    else setStanding(result.body as unknown as Standing);
    onChange();
    return true;
  }

  async function checkClose() {
    setBusy(true);
    setCheck(null);
    const result = await apiRequest(base, root + "close-check/", token);
    setBusy(false);
    setError(result.ok ? "" : detailOf(result.body));
    if (result.ok) setCheck(result.body as unknown as Check);
  }

  return <section className="flex flex-col gap-3 rounded-xl border border-stone-300 bg-white p-4">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-lg font-semibold">履行与归档</h2>
      <button type="button" className={button} disabled={busy} onClick={() => void load()}>刷新履行记录</button>
    </div>
    {error && <p role="alert" className="sticky top-0 bg-red-50 p-2 text-red-800">{error}</p>}
    {!standing && busy && <p>正在读取履行记录。</p>}
    {standing && <fieldset disabled={busy} className="flex min-w-0 flex-col gap-3">
      {standing.previous_matter_id && <p>关联原卷 #{standing.previous_matter_id}</p>}
      <div className={grid}>
        <p>委托：{ENGAGEMENT[standing.engagement_status]}</p>
        <p>程序：{PROCEDURE[standing.procedure_status]}</p>
        <p>履行：{PERFORMANCE[standing.performance_status]}</p>
        <p>结果：{standing.outcome === "unknown" ? "未知" : standing.outcome}</p>
        <p>客户陈述：{standing.amounts.client_statement ?? "尚未登记"}</p>
        <p>核对余额：{standing.amounts.reconciled_balance ?? "尚未核对"}</p>
        <p>和解金额：{standing.amounts.settlement_amount ?? "尚未登记"}{standing.settlement_fixed ? "（已确认）" : ""}</p>
        <p>待核余款：{standing.amounts.remaining_unverified ?? "0.00"}</p>
      </div>
      {standing.remaining_label && <p className="rounded-lg bg-amber-50 p-2 text-amber-900">
        {remainingSettlementLabel(standing.amounts.remaining_unverified, standing.remaining_label)}
      </p>}
      {!standing.closed && <form key={standing.record_version} className={group} onSubmit={(event) => {
        event.preventDefault();
        void post(root + "standing/", { ...values(event.currentTarget), record_version: standing.record_version });
      }}>
        <label className="flex flex-col gap-1">程序进度
          <select className={input} name="procedure_status" defaultValue={standing.procedure_status}>
            {Object.entries(PROCEDURE).map(([id, text]) => <option key={id} value={id}>{text}</option>)}
          </select>
        </label>
        <Field name="settlement_amount" label="确认和解总额（元，留空保持原值）" type="number" optional />
        <button className={button}>保存程序与总额</button>
      </form>}
      {standing.obligations.map((item) => {
        const voucher = materials.find((file) => file.id === item.voucher_material_id);
        return <div key={item.id + "-" + item.record_version} className={group}>
          <p>{item.label} · {item.amount} {item.currency} · {item.status === "written_off" ? "已核销" :
            item.status === "voucher_received" ? "已登记凭证" : "待取得凭证"}{item.due_on && " · " + item.due_on}</p>
          {voucher && <p>已登记凭证 #{voucher.id} · {voucher.original_name}</p>}
          {!standing.closed && item.status !== "written_off" && <>
            <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
              event.preventDefault();
              void post("/api/v1/performance/" + item.id + "/voucher/", {
                record_version: item.record_version, voucher_material_id: Number(values(event.currentTarget).voucher),
              });
            }}>
              <label className="flex min-w-0 flex-1 flex-col gap-1">{item.label}的付款凭证
                <select className={input} name="voucher" required defaultValue="">
                  <option value="">选择本案已入卷材料</option>
                  {materials.filter((file) => !standing.obligations.some((row) => row.voucher_material_id === file.id))
                    .map((file) => <option key={file.id} value={file.id}>#{file.id} · {file.original_name} · 版本 {file.version_number}</option>)}
                </select>
              </label>
              <button className={button}>{voucher ? "更换凭证" : "登记凭证"}</button>
            </form>
            {standing.can_approve && voucher && <button type="button" className={primary}
              onClick={() => void post("/api/v1/performance/" + item.id + "/writeoff/", { record_version: item.record_version })}>
              核销{item.label}
            </button>}
          </>}
        </div>;
      })}
      {!standing.closed && <>
        <form className={group} onSubmit={async (event) => {
          event.preventDefault();
          const form = event.currentTarget;
          if (await post(root + "performance/", { ...values(form), currency: "CNY" })) form.reset();
        }}>
          <div className={grid}>
            <Field name="label" label="履行事项" />
            <Field name="amount" label="分期金额（元）" type="number" />
            <Field name="due_on" label="到期日" type="date" optional />
            <Field name="obligor" label="付款义务人" value="对方" />
          </div>
          <button className={button}>登记履行义务</button>
        </form>
        <HandoverForm root={root} post={post} />
      </>}
      {standing.handovers.map((row) => <div className={group} key={row.id}>
        <p>{KINDS[row.kind]} · {row.reason} · {row.status === "received" ? "已签收" : "移交待接收"}</p>
        {row.receiver_name && <p>{row.status === "received" ? "签收人" : "拟接手人"} · {row.receiver_name}</p>}
        {row.kind === "pause" && <p>暂缓 {row.pause_scope} · {row.review_on} 复查 · {row.contact}</p>}
        {row.done_items && <p>已办 · {row.done_items}</p>}
        {row.pending_items && <p>未办 · {row.pending_items}</p>}
        {row.next_deadline && <p>下一期限 · {row.next_deadline}</p>}
        {row.materials_destination && <p>材料去向 · {row.materials_destination}</p>}
        {row.status === "unclaimed" && !standing.closed && <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
          event.preventDefault();
          void post("/api/v1/handovers/" + row.id + "/receive/", { ...values(event.currentTarget), record_version: row.record_version });
        }}>
          <Field name="receiver_name" label="实际签收人" />
          <button className={button}>记录签收</button>
        </form>}
      </div>)}
      {standing.can_approve && !standing.closed && <>
        <button className={button} type="button" onClick={() => void checkClose()}>核对结案条件</button>
        {check && <CloseForm check={check} root={root} post={post} />}
      </>}
      {standing.closed && <ArchivePanel key={standing.archive?.record_version ?? 0} standing={standing} root={root} post={post} />}
    </fieldset>}
  </section>;
}
