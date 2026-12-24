import { invoke } from "@tauri-apps/api/core";
import { useEffect, useEffectEvent, useRef, useState } from "react";
import { Followups, type FollowupData } from "@/Followups";
import { watchDesk } from "./liveDesk";
import { apiRequest, checkService, detailOf, type Health } from "@/api";
import { AgentPanel } from "@/agent";
import { ReviewMemory } from "@/ReviewMemory";
import { ArchiveLibrary, CardReviewQueue, CardsPanel } from "@/cards";
import { FulfillmentPanel } from "@/fulfillment";
import { HearingPanel } from "@/hearing";
import { MaterialsPanel } from "@/materials";
import {
  DESK_RELOAD_PATHS,
  deskFailure,
  deviceKey,
  filingButtonLabel,
  filingResultMessage,
  intakeBody,
  lockedDesk,
  pendingFiling,
  reassignButtonLabel,
  reviewDecisionLabel,
  reviewStatusLabel,
  withdrawButtonLabel,
} from "@/desk";
import { CLIENT_VERSION, DEV_LOOPBACK_SERVICE_URL, SERVICE_URL_STORAGE_KEY } from "@/version";

type Profile = {
  display_name: string;
  firm: string;
  roles: string[];
};

type ConflictHit = {
  id: number;
  reason: string;
  matched_name: string;
  source_role: string;
  scope: string;
};

type LawyerOption = { id: number; display_name: string };

type Matter = {
  id: number;
  status: string;
  client_party: string;
  counterparty: string;
  related_parties?: string;
  matter_type: string;
  urgent_date: string;
  assignee_name?: string;
  interview_notes?: string;
  scope?: string;
  instruction_authority?: string;
  authorization_basis?: string;
  conflict_hits?: ConflictHit[];
  candidate_lawyers?: LawyerOption[];
};

type WorkItem = { id: number; title: string; kind: string; record_version?: number };

type Workbench = {
  followups?: FollowupData;
  due_soon: WorkItem[];
  pending_check: WorkItem[];
  pending_review: WorkItem[];
  unclaimed: WorkItem[];
};

type Review = {
  id: number;
  matter_id?: number;
  kind: string;
  status: string;
  summary: string;
  client_party: string;
  counterparty: string;
  matter_type: string;
  urgent_date: string;
  comment?: string;
  return_reason?: string;
  engagement_snapshot?: {
    scope?: string;
    instruction_authority?: string;
    authorization_basis?: string;
  };
  responsible_lawyer_name?: string;
  resubmitted_from_id?: number | null;
  can_decide?: boolean;
  can_withdraw?: boolean;
  is_responsible_lawyer?: boolean;
  conflict_hits?: ConflictHit[];
};

const STATUS_LABEL: Record<string, string> = {
  conflict_pending: "待冲突初筛",
  cleared: "冲突已放行",
  filed: "已立案",
  declined: "未放行",
};

function initialServiceUrl(): string {
  const saved = window.localStorage.getItem(SERVICE_URL_STORAGE_KEY);
  if (saved && saved.trim()) {
    return saved;
  }
  if (import.meta.env.DEV) {
    return DEV_LOOPBACK_SERVICE_URL;
  }
  return "";
}

function today(): string {
  const now = new Date();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}

function errorText(caught: unknown): string {
  if (typeof caught === "string" && caught.trim()) {
    return caught;
  }
  if (caught instanceof Error && caught.constructor === Error) return caught.message;
  return "无法连接或验证服务，请检查地址、网络和证书后重试";
}

export default function App() {
  const [session, setSession] = useState(() => ({ id: 0, ...lockedDesk() }));
  // Remount all case panels and drafts. Late responses cannot update the next user's desk.
  return <DesktopSession key={session.id} initial={session} onLock={(next) => {
    setSession((current) => current.id === session.id ? { id: current.id + 1, ...next } : current);
  }} />;
}

type Connection = ReturnType<typeof lockedDesk>;

function DesktopSession({ initial, onLock }: { initial: Connection; onLock: (next: Connection) => void }) {
  const [serviceUrl, setServiceUrl] = useState(initialServiceUrl);
  const [base, setBase] = useState(initial.base);
  const [health, setHealth] = useState<Health | null>(initial.health);
  const [connecting, setConnecting] = useState(false);
  const [signingIn, setSigningIn] = useState(false);
  const [device] = useState(() => deviceKey(window.localStorage));
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [token, setToken] = useState("");
  const [profile, setProfile] = useState<Profile | null>(null);
  const [error, setError] = useState(initial.message);
  const [refreshError, setRefreshError] = useState("");
  const refreshId = useRef(0);
  const matterRequest = useRef(0);
  const followupVersion = useRef(0);
  const foregroundRefresh = useRef(0);
  const refreshQueued = useRef(false);
  const [submittingIntake, setSubmittingIntake] = useState(false);
  const [checkReceipt, setCheckReceipt] = useState(false);
  const [notice, setNotice] = useState("");
  const [liveNotice, setLiveNotice] = useState("");
  const [panel, setPanel] = useState<"workbench" | "intake" | "review">("workbench");
  const [cardRefresh, setCardRefresh] = useState(0);
  const [workbench, setWorkbench] = useState<Workbench | null>(null);
  const [matters, setMatters] = useState<Matter[]>([]);
  const [reviews, setReviews] = useState<Review[]>([]);
  const [basisEpoch, setBasisEpoch] = useState(0);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [clientParty, setClientParty] = useState("");
  const [counterparty, setCounterparty] = useState("");
  const [relatedParties, setRelatedParties] = useState("");
  const [responsibleId, setResponsibleId] = useState("");
  const [matterType, setMatterType] = useState("货款争议");
  const [urgentDate, setUrgentDate] = useState(today);
  const [notes, setNotes] = useState("");
  const [scope, setScope] = useState("");
  const [authority, setAuthority] = useState("");
  const [basis, setBasis] = useState("");

  function updateServiceUrl(value: string) {
    setBase("");
    setHealth(null);
    setPassword("");
    setError("");
    setServiceUrl(value);
    window.localStorage.setItem(SERVICE_URL_STORAGE_KEY, value);
  }

  async function connect() {
    if (token || connecting || signingIn) return;
    setBase("");
    setHealth(null);
    setPassword("");
    setError("");
    if (!serviceUrl.trim()) {
      setError("请填写服务地址");
      return;
    }
    setConnecting(true);
    try {
      const nextBase = await invoke<string>("allow_service_url", { url: serviceUrl });
      const nextHealth = await checkService(nextBase);
      setBase(nextBase);
      setHealth(nextHealth);
      setError("");
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      setConnecting(false);
    }
  }

  const refreshLive = useEffectEvent(() => void refresh(base, token, true));

  useEffect(() => {
    if (!token) return;
    let lastNotification = 0;
    function invalidateFollowups() {
      followupVersion.current += 1;
      setWorkbench((desk) => desk ? { ...desk, followups: undefined } : null);
    }
    const stop = watchDesk(base, token, {
      changed() {
        invalidateFollowups();
        setLiveNotice("工作台有更新。已打开的材料和草稿请重新核对版本。");
        refreshLive();
        if (!document.hasFocus() && Date.now() - lastNotification >= 30000) {
          lastNotification = Date.now();
          void invoke("notify_desk").catch(() => {});
        }
      },
      offline() {
        invalidateFollowups();
        setLiveNotice("实时提醒已断开，正在重连。可手动刷新。");
        void invoke("close_comparison").catch(() => {});
      },
      ready(reconnected) {
        setLiveNotice(reconnected ? "实时提醒已恢复，请核对已打开的材料。" : "");
        // 首次登录读取与订阅建立之间也可能有变更。
        refreshLive();
      },
      denied() {
        onLock(lockedDesk(base, health, "权限已变化或会话已失效，请重新验证"));
        void apiRequest(base, "/api/v1/auth/lock/", token, { method: "POST" });
      },
    });
    return () => {
      stop();
      void invoke("close_comparison").catch(() => {});
    };
  }, [base, token]);

  async function refresh(nextBase: string, nextToken: string, background = false) {
    // A passive update must never supersede an explicit receipt check.
    if (background && foregroundRefresh.current) {
      refreshQueued.current = true;
      return;
    }
    const requestId = ++refreshId.current;
    const followupAtStart = followupVersion.current;
    if (!background) foregroundRefresh.current = requestId;
    const [desk, matterList, reviewList] = await Promise.all(
      DESK_RELOAD_PATHS.map((path) => apiRequest(nextBase, path, nextToken, { signal: AbortSignal.timeout(12000) })),
    );
    if (foregroundRefresh.current === requestId) foregroundRefresh.current = 0;
    const failure = deskFailure([desk, matterList, reviewList]);
    if (failure?.status === 401) {
      onLock(lockedDesk(nextBase, health, detailOf(failure.body)));
      return;
    }
    if (requestId !== refreshId.current) return;
    setRefreshError(failure ? detailOf(failure.body) : "");
    if (!background && matterList.ok && Array.isArray(matterList.body.results) && checkReceipt) {
      setCheckReceipt(false);
      setError("");
      setNotice("已刷新，请核对接谈列表，避免重复登记。");
    }
    const nextDesk = desk.ok ? desk.body as unknown as Workbench : null;
    setWorkbench(nextDesk && (failure || followupAtStart !== followupVersion.current)
      ? { ...nextDesk, followups: undefined }
      : nextDesk);
    setMatters(matterList.ok && Array.isArray(matterList.body.results) ? matterList.body.results : []);
    setReviews(reviewList.ok && Array.isArray(reviewList.body.results) ? reviewList.body.results : []);
    if (refreshQueued.current) {
      refreshQueued.current = false;
      void refresh(nextBase, nextToken, true);
    }
  }

  async function login() {
    if (signingIn) return;
    if (!base || !health || connecting) {
      setError("请先连接本所服务");
      return;
    }
    setSigningIn(true);
    const result = await apiRequest(base, "/api/v1/auth/login/", "", {
      method: "POST",
      body: JSON.stringify({ username, password, device_key: device }),
    });
    setSigningIn(false);
    setPassword("");
    if (!result.ok || typeof result.body.token !== "string") {
      setError(detailOf(result.body));
      return;
    }
    const nextToken = result.body.token;
    setToken(nextToken);
    setProfile({
      display_name: String(result.body.display_name ?? username),
      firm: String(result.body.firm ?? ""),
      roles: Array.isArray(result.body.roles) ? result.body.roles.map(String) : [],
    });
    setError("");
    await refresh(base, nextToken);
  }

  function lock() {
    onLock(lockedDesk(base, health, "已锁屏，请重新验证"));
    if (base && token) {
      void apiRequest(base, "/api/v1/auth/lock/", token, { method: "POST" });
    }
  }

  function showPanel(next: "workbench" | "intake" | "review") {
    setPanel(next);
    if (base && token) {
      void refresh(base, token);
    }
  }

  async function createMatter() {
    if (submittingIntake || checkReceipt) return;
    setSubmittingIntake(true);
    const result = await apiRequest(base, "/api/v1/matters/", token, {
      method: "POST",
      body: JSON.stringify(
        intakeBody({
          clientParty,
          counterparty,
          relatedParties,
          matterType,
          urgentDate,
        }),
      ),
    });
    setSubmittingIntake(false);
    if (!result.ok) {
      setCheckReceipt(result.status === 0);
      setNotice("");
      setError(detailOf(result.body));
      return;
    }
    setClientParty("");
    setCounterparty("");
    setRelatedParties("");
    setNotice("");
    setError("");
    await refresh(base, token);
  }

  async function openMatter(matterId: number) {
    const request = ++matterRequest.current;
    if (selectedId !== matterId) {
      setSelectedId(null);
      setResponsibleId("");
    }
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/`, token);
    if (request !== matterRequest.current) return;
    if (!result.ok || result.body.id !== matterId) {
      setSelectedId(null);
      setError(result.ok ? "案件不匹配，请重新选择。" : detailOf(result.body));
      return;
    }
    const matter = result.body as unknown as Matter;
    setSelectedId(matter.id);
    setNotes(matter.interview_notes ?? "");
    setScope(matter.scope ?? "");
    setAuthority(matter.instruction_authority ?? "");
    setBasis(matter.authorization_basis ?? "");
    setError("");
  }

  async function saveInterview() {
    if (selectedId === null) {
      return;
    }
    const result = await apiRequest(base, `/api/v1/matters/${selectedId}/interview/`, token, {
      method: "POST",
      body: JSON.stringify({ notes }),
    });
    setError(result.ok ? "" : detailOf(result.body));
    if (result.ok) {
      await refresh(base, token);
    }
  }

  async function saveEngagement() {
    if (selectedId === null) {
      return;
    }
    const result = await apiRequest(base, `/api/v1/matters/${selectedId}/engagement/`, token, {
      method: "POST",
      body: JSON.stringify({
        scope,
        instruction_authority: authority,
        authorization_basis: basis,
      }),
    });
    setError(result.ok ? "" : detailOf(result.body));
  }

  async function fileMatter() {
    const request = matterRequest.current;
    if (selectedId === null) {
      return;
    }
    const result = await apiRequest(base, `/api/v1/matters/${selectedId}/file/`, token, {
      method: "POST",
      body: JSON.stringify({ responsible_lawyer_id: Number(responsibleId) || null }),
    });
    const outcome = filingResultMessage(result.ok, detailOf(result.body));
    setNotice(outcome.notice);
    setError(outcome.error);
    if (result.ok) {
      if (request === matterRequest.current) await openMatter(selectedId);
      await refresh(base, token);
    }
  }

  async function withdrawFiling(reviewId: number) {
    const request = matterRequest.current;
    const result = await apiRequest(base, `/api/v1/reviews/${reviewId}/withdraw/`, token, { method: "POST" });
    const outcome = filingResultMessage(result.ok, detailOf(result.body) || "已撤回立案申请");
    setNotice(outcome.notice);
    setError(outcome.error);
    if (result.ok) {
      if (request === matterRequest.current && selectedId !== null) {
        await openMatter(selectedId);
      }
      await refresh(base, token);
    }
  }

  async function decide(reviewId: number, decision: "approve" | "return", comment: string, returnReason: string) {
    if (decision === "return" && !returnReason.trim()) {
      setNotice("");
      setError("请填写退回原因");
      return;
    }
    const result = await apiRequest(base, `/api/v1/reviews/${reviewId}/decide/`, token, {
      method: "POST",
      body: JSON.stringify({ decision, comment, return_reason: returnReason }),
    });
    setNotice("");
    setError(result.ok ? "" : detailOf(result.body));
    await refresh(base, token);
  }

  const selected = matters.find((matter) => matter.id === selectedId) ?? null;
  const clientCounts = new Map<string, number>();
  for (const m of matters) clientCounts.set(m.client_party, (clientCounts.get(m.client_party) ?? 0) + 1);
  const pendingEngagement = selected ? pendingFiling(reviews, selected.id) : undefined;
  const returnedEngagement = selected
    ? reviews.find(
        (review) => review.kind === "file_case" && review.status === "returned" && review.matter_id === selected.id,
      )
    : undefined;

  return (
    <main className="mx-auto flex min-h-screen max-w-3xl flex-col gap-4 px-6 py-8">
      <p className="text-sm tracking-widest text-amber-900">桌面 APP</p>
      <h1 className="text-3xl font-semibold">律所办案</h1>
      <p className="text-stone-600">客户端 {CLIENT_VERSION}</p>
      <label className="flex flex-col gap-2 text-stone-600">
        服务地址
        <input
          className="rounded-lg border border-stone-300 bg-white px-3 py-2 text-stone-900"
          value={serviceUrl}
          disabled={connecting || signingIn || !!token}
          placeholder="https://firm.example"
          autoCapitalize="off"
          autoCorrect="off"
          spellCheck={false}
          onChange={(event) => updateServiceUrl(event.target.value)}
        />
      </label>
      <p className="text-sm text-stone-500">
        地址保存在这台电脑上。开发构建可以填写另一台电脑上的 http 服务。正式版本只接受 https。
      </p>
      <button
        className="w-fit rounded-lg bg-stone-800 px-4 py-2 text-stone-50"
        type="button"
        onClick={() => void connect()}
        disabled={connecting || signingIn || !!token}
      >
        {connecting ? "正在检查服务与版本…" : "连接本所服务"}
      </button>
      {token ? <p className="text-sm text-stone-500">如需切换服务，请先锁屏。</p> : null}
      {health ? (
        <dl className="grid grid-cols-[8rem_1fr] gap-2 rounded-xl border border-stone-300 bg-white p-4">
          <dt>服务版本</dt>
          <dd>{health.service_version}</dd>
          <dt>数据库</dt>
          <dd>{health.database}</dd>
        </dl>
      ) : null}

      {health && !token ? (
        <section className="flex flex-col gap-3 rounded-xl border border-stone-300 bg-white p-4">
          <h2 className="text-xl font-semibold">登录</h2>
          <p className="text-sm text-stone-500">设备标识：{device}。请管理员在 Web 端登记并启用这台设备。</p>
          <label className="flex flex-col gap-2">
            账号
            <input
              className="rounded-lg border border-stone-300 px-3 py-2"
              value={username}
              autoCapitalize="off"
              onChange={(event) => setUsername(event.target.value)}
            />
          </label>
          <label className="flex flex-col gap-2">
            密码
            <input
              className="rounded-lg border border-stone-300 px-3 py-2"
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </label>
          <button className="w-fit rounded-lg bg-stone-800 px-4 py-2 text-stone-50" type="button" disabled={signingIn} onClick={() => void login()}>
            进入工作台
          </button>
        </section>
      ) : null}

      {token && profile ? (
        <section className="flex flex-col gap-4">
          {liveNotice ? <p role="status" className="text-sm text-stone-600">{liveNotice}</p> : null}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p>
              {profile.display_name} · {profile.firm} · {profile.roles.join("、")}
            </p>
            <div className="flex gap-2">
              <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => { setCardRefresh((value) => value + 1); void refresh(base, token); }}>
                刷新
              </button>
              <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void lock()}>
                锁屏
              </button>
            </div>
          </div>
          <ReviewMemory base={base} token={token} />
          <div className="flex gap-2">
            <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => showPanel("workbench")}>
              工作台
            </button>
            <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => showPanel("intake")}>
              接谈
            </button>
            <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => showPanel("review")}>
              审核中心
            </button>
          </div>
          {panel === "workbench" && workbench?.followups ? (
            <Followups data={workbench.followups} onOpen={(id) => {
              setSelectedId(null);
              showPanel("intake");
              void openMatter(id);
            }} />
          ) : null}
          {panel === "workbench" && workbench ? (
            <div className="grid gap-3 md:grid-cols-2">
              <WorkList title="临期" items={workbench.due_soon} />
              <WorkList title="待核" items={workbench.pending_check} />
              <WorkList title="待审" items={workbench.pending_review} />
              <WorkList title="无人认领" items={workbench.unclaimed} />
            </div>
          ) : null}
          {panel === "workbench" && token ? (
            <ArchiveLibrary
              key={cardRefresh}
              base={base}
              token={token}
              onOpen={(matterId) => {
                showPanel("intake");
                void openMatter(matterId);
              }}
            />
          ) : null}
          {panel === "intake" ? (
            <div className="flex flex-col gap-3 rounded-xl border border-stone-300 bg-white p-4">
              <h2 className="text-xl font-semibold">新的接谈</h2>
              <p className="text-sm text-stone-500">冲突放行前只登记必要主体和紧急日期。</p>
              <label className="flex flex-col gap-1">
                客户主体
                <input className="rounded-lg border border-stone-300 px-3 py-2" value={clientParty} onChange={(event) => setClientParty(event.target.value)} />
              </label>
              <label className="flex flex-col gap-1">
                对方主体
                <input className="rounded-lg border border-stone-300 px-3 py-2" value={counterparty} onChange={(event) => setCounterparty(event.target.value)} />
              </label>
              <label className="flex flex-col gap-1">
                关联主体
                <textarea
                  className="min-h-20 rounded-lg border border-stone-300 px-3 py-2"
                  value={relatedParties}
                  placeholder="每行一个，多个也可用逗号或分号分隔"
                  onChange={(event) => setRelatedParties(event.target.value)}
                />
              </label>
              <label className="flex flex-col gap-1">
                事项类型
                <input className="rounded-lg border border-stone-300 px-3 py-2" value={matterType} onChange={(event) => setMatterType(event.target.value)} />
              </label>
              <label className="flex flex-col gap-1">
                紧急日期
                <input className="rounded-lg border border-stone-300 px-3 py-2" type="date" value={urgentDate} onChange={(event) => setUrgentDate(event.target.value)} />
              </label>
              <button className="w-fit rounded-lg bg-stone-800 px-4 py-2 text-stone-50" type="button" disabled={submittingIntake || checkReceipt} onClick={() => void createMatter()}>
                登记接谈
              </button>
              <ul className="flex flex-col gap-2">
                {matters.map((matter) => (
                  <li key={matter.id}>
                    <button className="text-left" type="button" onClick={() => void openMatter(matter.id)}>
                      {matter.client_party} · {STATUS_LABEL[matter.status] ?? matter.status}
                      {(clientCounts.get(matter.client_party) ?? 0) > 1 && ` · 案件 #${matter.id}`}
                    </button>
                  </li>
                ))}
              </ul>
              {selected ? (
                <div className="flex flex-col gap-3 border-t border-stone-200 pt-3">
                  <p>
                    {selected.client_party} / {selected.counterparty}
                    {selected.related_parties ? ` / 关联主体：${selected.related_parties}` : ""} / {selected.matter_type} / {selected.urgent_date}
                  </p>
                  {selected.assignee_name ? <p>承办律师：{selected.assignee_name}</p> : null}
                  <ConflictHits hits={selected.conflict_hits} />
                  {selected.status === "conflict_pending" || selected.status === "declined" ? (
                    <p>冲突尚未放行，不能录入访谈或立案。</p>
                  ) : (
                    <>
                      <label className="flex flex-col gap-1">
                        访谈记录
                        <textarea className="min-h-24 rounded-lg border border-stone-300 px-3 py-2" value={notes} onChange={(event) => setNotes(event.target.value)} />
                      </label>
                      <button className="w-fit rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void saveInterview()}>
                        保存访谈
                      </button>
                      {selected.status === "cleared" && pendingEngagement ? (
                        <div className="flex flex-col gap-2 text-sm">
                          <p>立案申请待审，不能修改委托内容。退回或撤回后才能修改并重新提交。</p>
                          <p>待审委托范围：{pendingEngagement.engagement_snapshot?.scope}</p>
                          <p>待审客户指示权：{pendingEngagement.engagement_snapshot?.instruction_authority}</p>
                          <p>待审授权依据：{pendingEngagement.engagement_snapshot?.authorization_basis}</p>
                          <p>拟承办律师：{pendingEngagement.responsible_lawyer_name}</p>
                          <p>更换承办律师会让原申请失效，并重新提交给新的承办律师。</p>
                          {pendingEngagement.can_withdraw ? (
                            <button
                              className="w-fit rounded-lg border border-stone-400 px-3 py-2"
                              type="button"
                              onClick={() => void withdrawFiling(pendingEngagement.id)}
                            >
                              {withdrawButtonLabel()}
                            </button>
                          ) : null}
                          <LawyerChoice
                            lawyers={selected.candidate_lawyers ?? []}
                            responsibleId={responsibleId}
                            onChange={setResponsibleId}
                          />
                          {(selected.candidate_lawyers ?? []).length > 0 ? (
                            <button
                              className="w-fit rounded-lg bg-stone-800 px-3 py-2 text-stone-50"
                              type="button"
                              onClick={() => void fileMatter()}
                            >
                              {reassignButtonLabel()}
                            </button>
                          ) : null}
                        </div>
                      ) : null}
                      {selected.status === "cleared" && !pendingEngagement ? (
                        <>
                          {returnedEngagement?.return_reason ? <p>退回原因：{returnedEngagement.return_reason}</p> : null}
                          <label className="flex flex-col gap-1">
                            委托范围
                            <input className="rounded-lg border border-stone-300 px-3 py-2" value={scope} onChange={(event) => setScope(event.target.value)} />
                          </label>
                          <label className="flex flex-col gap-1">
                            客户指示权
                            <input className="rounded-lg border border-stone-300 px-3 py-2" value={authority} onChange={(event) => setAuthority(event.target.value)} />
                          </label>
                          <label className="flex flex-col gap-1">
                            授权依据
                            <input className="rounded-lg border border-stone-300 px-3 py-2" value={basis} onChange={(event) => setBasis(event.target.value)} />
                          </label>
                          <LawyerChoice
                            lawyers={selected.candidate_lawyers ?? []}
                            responsibleId={responsibleId}
                            onChange={setResponsibleId}
                          />
                          <div className="flex gap-2">
                            <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void saveEngagement()}>
                              保存委托确认
                            </button>
                            {(selected.candidate_lawyers ?? []).length > 0 ? (
                              <button className="rounded-lg bg-stone-800 px-3 py-2 text-stone-50" type="button" onClick={() => void fileMatter()}>
                                {filingButtonLabel()}
                              </button>
                            ) : null}
                          </div>
                        </>
                      ) : null}
                      {selected.status === "filed" ? (
                        <>
                          <MaterialsPanel
                            key={selected.id}
                            base={base}
                            token={token}
                            matterId={selected.id}
                            clientParty={selected.client_party}
                            onFactsChange={() => setBasisEpoch(n => n + 1)}
                          />
                          <AgentPanel basisEpoch={basisEpoch} key={`agent-${selected.id}`} base={base} token={token} matterId={selected.id} />
                          <HearingPanel
                            key={`hearing-${selected.id}`}
                            base={base}
                            token={token}
                            matterId={selected.id}
                            roles={profile.roles}
                          />
                          <FulfillmentPanel
                            basisEpoch={basisEpoch}
                            onChange={() => { setBasisEpoch(n => n + 1); void refresh(base, token); }}
                            key={`fulfillment-${selected.id}`}
                            base={base}
                            token={token}
                            matterId={selected.id}
                          />
                          <CardsPanel
                            key={`cards-${selected.id}`}
                            refreshId={cardRefresh}
                            base={base}
                            token={token}
                            matterId={selected.id}
                            roles={profile.roles}
                          />
                        </>
                      ) : null}
                    </>
                  )}
                </div>
              ) : null}
            </div>
          ) : null}
          {panel === "review" ? (
            <div className="flex flex-col gap-3">
              <ul className="flex flex-col gap-3">
                {reviews.map((review) => (
                  <ReviewCard key={review.id} review={review} onDecide={decide} onWithdraw={withdrawFiling} />
                ))}
                {reviews.length === 0 && !workbench?.pending_review.some((item) => item.kind === "card_review")
                  ? <li>暂无需要你处理的审核。</li> : null}
              </ul>
              {token ? (
                <CardReviewQueue
                  key={cardRefresh}
                  base={base}
                  token={token}
                  items={(workbench?.pending_review ?? []).filter((item) => item.kind === "card_review")}
                  onDone={() => void refresh(base, token)}
                />
              ) : null}
            </div>
          ) : null}
        </section>
      ) : null}
      {notice ? <p className="text-stone-800">{notice}</p> : null}
      {refreshError ? <p className="text-red-800">{refreshError}</p> : null}
      {error ? <p className="text-red-800">{error}</p> : null}
      {!token ? <p className="text-sm text-stone-500">锁屏和退出后，这台电脑不保留案情。</p> : null}
    </main>
  );
}

function ConflictHits({ hits }: { hits?: ConflictHit[] }) {
  if (!hits?.length) {
    return null;
  }
  return (
    <div className="flex flex-col gap-1 text-sm text-stone-700">
      <p className="font-semibold text-stone-900">冲突初筛</p>
      {hits.map((hit) => (
        <p key={hit.id}>
          {hit.reason}
          {hit.matched_name ? `：${hit.matched_name}` : ""}
          {hit.source_role ? `（本次${hit.source_role}）` : ""}
          。检索范围：{hit.scope}
        </p>
      ))}
    </div>
  );
}

function LawyerChoice({
  lawyers,
  responsibleId,
  onChange,
}: {
  lawyers: LawyerOption[];
  responsibleId: string;
  onChange: (value: string) => void;
}) {
  if (lawyers.length === 0) {
    return <p>本团队没有其他承办律师，暂时不能提交立案申请。</p>;
  }
  return (
    <label className="flex flex-col gap-1">
      承办律师
      <select
        className="rounded-lg border border-stone-300 px-3 py-2"
        value={responsibleId}
        onChange={(event) => onChange(event.target.value)}
      >
        <option value="">请选择承办律师</option>
        {lawyers.map((lawyer) => (
          <option key={lawyer.id} value={lawyer.id}>
            {lawyer.display_name}
          </option>
        ))}
      </select>
      <span className="text-sm text-stone-500">提交人不能把自己指定为承办律师。</span>
    </label>
  );
}

function ReviewCard({
  review,
  onDecide,
  onWithdraw,
}: {
  review: Review;
  onDecide: (reviewId: number, decision: "approve" | "return", comment: string, returnReason: string) => Promise<void>;
  onWithdraw: (reviewId: number) => Promise<void>;
}) {
  const [comment, setComment] = useState("");
  const [returnReason, setReturnReason] = useState("");
  const snapshot = review.engagement_snapshot;
  return (
    <li className="flex flex-col gap-2 rounded-xl border border-stone-300 bg-white p-4">
      <p>
        {review.summary} · {reviewStatusLabel(review.status)} · {review.client_party} / {review.counterparty} · {review.matter_type} · {review.urgent_date}
      </p>
      {review.responsible_lawyer_name ? <p>拟承办律师：{review.responsible_lawyer_name}</p> : null}
      {review.resubmitted_from_id ? <p>重新提交，上一笔审核 {review.resubmitted_from_id}</p> : null}
      <ConflictHits hits={review.conflict_hits} />
      {snapshot?.scope ? (
        <div className="text-sm text-stone-700">
          <p>提交时的委托范围：{snapshot.scope}</p>
          <p>提交时的客户指示权：{snapshot.instruction_authority}</p>
          <p>提交时的授权依据：{snapshot.authorization_basis}</p>
        </div>
      ) : null}
      {review.comment ? <p>审核意见：{review.comment}</p> : null}
      {review.return_reason ? <p>退回原因：{review.return_reason}</p> : null}
      {review.status === "pending" && review.can_withdraw ? (
        <button
          className="w-fit rounded-lg border border-stone-400 px-3 py-2"
          type="button"
          onClick={() => void onWithdraw(review.id)}
        >
          {withdrawButtonLabel()}
        </button>
      ) : null}
      {review.status === "pending" && review.can_decide ? (
        <div className="flex flex-col gap-2">
          <label className="flex flex-col gap-1">
            审核意见
            <textarea className="min-h-16 rounded-lg border border-stone-300 px-3 py-2" value={comment} onChange={(event) => setComment(event.target.value)} />
          </label>
          <label className="flex flex-col gap-1">
            退回原因
            <textarea className="min-h-16 rounded-lg border border-stone-300 px-3 py-2" value={returnReason} onChange={(event) => setReturnReason(event.target.value)} />
          </label>
          <div className="flex gap-2">
            <button
              className="rounded-lg bg-stone-800 px-3 py-2 text-stone-50"
              type="button"
              onClick={() => void onDecide(review.id, "approve", comment, returnReason)}
            >
              {reviewDecisionLabel(review.kind, Boolean(review.is_responsible_lawyer))}
            </button>
            <button
              className="rounded-lg border border-stone-400 px-3 py-2"
              type="button"
              onClick={() => void onDecide(review.id, "return", comment, returnReason)}
            >
              退回
            </button>
          </div>
        </div>
      ) : null}
    </li>
  );
}

function WorkList({ title, items }: { title: string; items: WorkItem[] }) {
  return (
    <section className="rounded-xl border border-stone-300 bg-white p-4">
      <h2 className="font-semibold">{title}</h2>
      {items.length === 0 ? <p className="text-stone-500">暂无</p> : null}
      <ul>
        {items.map((item) => (
          <li key={`${item.kind}-${item.id}`}>{item.title}</li>
        ))}
      </ul>
    </section>
  );
}
