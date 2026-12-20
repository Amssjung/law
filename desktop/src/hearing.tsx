import { useEffect, useMemo, useRef, useState } from "react";
import { apiRequest, apiUpload, detailOf } from "@/api";
import { CLIENT_VERSION } from "@/version";
import {
  HEARING_PERMISSIONS,
  emptyHearingPermission,
  hearingSocketUrl,
} from "@/desk";

type MaterialOption = { id: number; original_name: string };

type HearingPrompt = {
  headline: string;
  detail: string;
  citations: string[];
};

type HearingState = {
  id: number;
  title: string;
  status: string;
  record_version: number;
  permissions_confirmed: boolean;
  needs_reconfirm: boolean;
  permission: Record<string, boolean | string | number>;
  pack: { id: number; material_id: number; page_number: number; original_name: string }[];
  prompt: HearingPrompt | null;
  queue: { body: string; speaker: string }[];
  utterances: { body: string; speaker: string }[];
  notes: { body: string }[];
  records: { id: number; kind: string; body: string; speaker: string }[];
  filings: { id: number; material_id: number; status: string; original_name: string }[];
  audio_enabled: boolean;
  can_file: boolean;
  closed_lookup: boolean;
};

const STATUS_LABEL: Record<string, string> = {
  preparing: "庭前准备",
  live: "开庭中",
  recessed: "休庭",
  closed: "已闭庭",
};

type HearingSummary = Pick<HearingState, "id" | "title" | "status" | "record_version">;

export function HearingPanel({
  base,
  token,
  matterId,
  roles,
}: {
  base: string;
  token: string;
  matterId: number;
  roles: string[];
}) {
  const [hearings, setHearings] = useState<HearingSummary[]>([]);
  const [selected, setSelected] = useState<number | null>(null);
  const [materials, setMaterials] = useState<MaterialOption[]>([]);
  const [error, setError] = useState("");

  async function loadList() {
    const [hearingList, materialList] = await Promise.all([
      apiRequest(base, `/api/v1/matters/${matterId}/hearings/`, token),
      apiRequest(base, `/api/v1/matters/${matterId}/materials/`, token),
    ]);
    if (!hearingList.ok) {
      setError(detailOf(hearingList.body));
      return;
    }
    setHearings((hearingList.body.results as HearingSummary[]) ?? []);
    setMaterials((materialList.body.results as MaterialOption[]) ?? []);
  }

  async function createHearing() {
    const result = await apiRequest(base, `/api/v1/matters/${matterId}/hearings/`, token, {
      method: "POST",
      body: JSON.stringify({ title: "本次开庭" }),
    });
    if (!result.ok) {
      setError(detailOf(result.body));
      return;
    }
    setError("");
    setSelected(Number(result.body.id));
    await loadList();
  }

  useEffect(() => {
    setSelected(null);
    void loadList();
  }, [base, token, matterId]);

  function updateStatus(id: number, status: string) {
    setHearings((rows) => rows.map((row) => row.id === id ? { ...row, status } : row));
  }

  return (
    <section className="flex flex-col gap-3 rounded-xl border border-stone-300 bg-white p-4">
      <h2 className="text-lg font-semibold">庭审回放</h2>
      <p className="text-sm text-stone-500">首版回放虚构文字流，不接麦克风，不连接真实法庭。未明确许可的能力保持关闭。</p>
      <button className="w-fit rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void createHearing()}>
        建立庭次
      </button>
      <ul className="flex flex-col gap-1">
        {hearings.map((hearing) => (
          <li key={hearing.id}>
            <button className="text-left" type="button" onClick={() => setSelected(hearing.id)}>
              {hearing.title} · {STATUS_LABEL[hearing.status] ?? hearing.status}
            </button>
          </li>
        ))}
      </ul>
      {error ? <p className="text-red-800">{error}</p> : null}
      {selected !== null ? (
        <HearingDetail key={selected} hearingId={selected} base={base} token={token}
          lawyer={roles.includes("承办律师")} materials={materials} onStatus={updateStatus} reloadList={loadList} />
      ) : null}
    </section>
  );
}

// Each hearing owns its drafts, local-only notes and socket. Switching unmounts them together.
function HearingDetail({ hearingId, base, token, lawyer, materials, onStatus, reloadList }: {
  hearingId: number;
  base: string;
  token: string;
  lawyer: boolean;
  materials: MaterialOption[];
  onStatus: (id: number, status: string) => void;
  reloadList: () => Promise<void>;
}) {
  const [current, setCurrent] = useState<HearingState | null>(null);
  const latest = useRef(0);
  const version = useRef<number | null>(null);
  const [permission, setPermission] = useState(emptyHearingPermission);
  const [basis, setBasis] = useState("");
  const [materialId, setMaterialId] = useState("");
  const [page, setPage] = useState("1");
  const [speaker, setSpeaker] = useState("");
  const [utterance, setUtterance] = useState("");
  const [note, setNote] = useState("");
  const [localNotes, setLocalNotes] = useState<string[]>([]);
  const [expanded, setExpanded] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const transferAllowed = Boolean(current?.permission.allow_transfer);
  const analysisAllowed = Boolean(current?.permission.allow_analysis);

  const canInput = current?.status === "live" && current.permissions_confirmed &&
    Boolean(current.permission.allow_device && current.permission.allow_input);
  const canReplay = canInput && transferAllowed;
  const canNote = canInput && Boolean(current.permission.allow_temporary || current.permission.allow_retention);
  const socketAllowed = transferAllowed && Boolean(current?.permission.allow_device) && current?.status !== "closed";
  const pollPermission = !socketAllowed && current?.status === "live";

  function clearTemporary() {
    setLocalNotes([]);
    setSpeaker("");
    setNote("");
    setUtterance("");
    setExpanded(false);
    setNotice("");
  }

  async function refresh() {
    const request = ++latest.current;
    const result = await apiRequest(base, `/api/v1/hearings/${hearingId}/`, token);
    if (request !== latest.current) return;
    if (!result.ok) {
      clearTemporary();
      setCurrent(null);
      version.current = null;
      setError(detailOf(result.body));
      return;
    }
    const next = result.body as unknown as HearingState;
    setCurrent(next);
    if (version.current === next.record_version) return;
    if (version.current !== null) clearTemporary();
    setError("");
    version.current = next.record_version;
    onStatus(next.id, next.status);
    setPermission({
      allow_device: Boolean(next.permission.allow_device),
      allow_input: Boolean(next.permission.allow_input),
      allow_analysis: Boolean(next.permission.allow_analysis),
      allow_temporary: Boolean(next.permission.allow_temporary),
      allow_retention: Boolean(next.permission.allow_retention),
      allow_filing: Boolean(next.permission.allow_filing),
      allow_transfer: Boolean(next.permission.allow_transfer),
    });
    setBasis(String(next.permission.basis ?? ""));
  }

  useEffect(() => {
    void refresh();
    return () => { latest.current++; };
  }, [base, token, hearingId]);

  useEffect(() => {
    if (!socketAllowed) {
      if (!pollPermission) return;
      // No content socket without transfer permission. Recheck for a remote close or revocation.
      const timer = window.setInterval(() => void refresh(), 5000);
      return () => window.clearInterval(timer);
    }
    const socket = new WebSocket(hearingSocketUrl(base, hearingId));
    let disposed = false;
    socket.onopen = () => {
      socket.send(JSON.stringify({ type: "auth", token, client_version: CLIENT_VERSION }));
    };
    socket.onmessage = () => {
      if (!disposed) void refresh();
    };
    socket.onclose = (event) => {
      if (disposed) return;
      latest.current++;
      clearTemporary();
      setCurrent(null);
      version.current = null;
      if (event.code === 4403) {
        void refresh();
      } else {
        setError("庭审连接已断开，临时内容已清除。请重新打开庭次。");
      }
    };
    return () => {
      disposed = true;
      socket.close();
    };
  }, [base, token, hearingId, socketAllowed, pollPermission]);

  async function savePermissions() {
    if (!current) {
      return;
    }
    const result = await apiRequest(base, `/api/v1/hearings/${current.id}/permissions/`, token, {
      method: "POST",
      body: JSON.stringify({ ...permission, basis, record_version: current.permission.record_version }),
    });
    setError(result.ok ? "" : detailOf(result.body));
    if (result.ok) {
      await refresh();
      setNotice("已分别确认庭审许可");
    }
  }

  async function addPack() {
    if (!current) {
      return;
    }
    const result = await apiRequest(base, `/api/v1/hearings/${current.id}/pack/`, token, {
      method: "POST",
      body: JSON.stringify({ material_id: Number(materialId), page_number: Number(page) }),
    });
    setError(result.ok ? "" : detailOf(result.body));
    if (result.ok) {
      await refresh();
    }
  }

  async function act(path: string) {
    if (!current) {
      return;
    }
    const result = await apiRequest(base, `/api/v1/hearings/${current.id}/${path}/`, token, { method: "POST" });
    setError(result.ok ? "" : detailOf(result.body));
    if (result.ok) {
      await refresh();
    }
  }

  async function replay() {
    if (!current) {
      return;
    }
    if (!canReplay) {
      setError("未允许把发言传回律所，不建立内容流");
      return;
    }
    const result = await apiRequest(base, `/api/v1/hearings/${current.id}/utterances/`, token, {
      method: "POST",
      body: JSON.stringify({ body: utterance, speaker }),
    });
    setError(result.ok ? "" : detailOf(result.body));
    if (result.ok) {
      setUtterance("");
      await refresh();
    }
  }

  async function saveNote() {
    if (!current || !canNote || !note.trim()) return;
    if (!transferAllowed) {
      setLocalNotes((rows) => [...rows, note]);
      setNote("");
      setNotice("手记留在本机，未传回律所");
      return;
    }
    const result = await apiRequest(base, `/api/v1/hearings/${current.id}/notes/`, token, {
      method: "POST",
      body: JSON.stringify({ body: note }),
    });
    setError(result.ok ? "" : detailOf(result.body));
    if (result.ok) {
      setNote("");
      await refresh();
    }
  }

  async function uploadTranscript(file: File | undefined) {
    if (!current || !file || !current.permission.allow_filing) {
      return;
    }
    const active = latest.current;
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      if (active !== latest.current) {
        setError("庭次信息已刷新，请重新选择笔录。");
        return;
      }
      const result = await apiUpload(base, `/api/v1/hearings/${current.id}/transcript/`, token, { name: file.name, bytes }, {
        request_id: `hearing-${current.id}-${crypto.randomUUID()}`,
      });
      setError(result.ok ? "" : detailOf(result.body));
      if (result.ok) await refresh();
    } catch {
      setError("未收到笔录回执，请先核对待审核列表。");
    }
  }

  async function approveFiling(filingId: number) {
    if (!current) {
      return;
    }
    const result = await apiRequest(base, `/api/v1/hearings/${current.id}/file/`, token, {
      method: "POST",
      body: JSON.stringify({ filing_id: filingId }),
    });
    setError(result.ok ? "" : detailOf(result.body));
    if (result.ok) {
      await Promise.all([refresh(), reloadList()]);
    }
  }

  const prompt = current?.prompt;
  const citations = useMemo(() => prompt?.citations ?? [], [prompt]);

  return (
    <>
      {current ? (
        <div className="flex flex-col gap-3 border-t border-stone-200 pt-3">
          <p>
            {current.title} · {STATUS_LABEL[current.status] ?? current.status}
          </p>
          {current.needs_reconfirm ? <p>复庭前请重新核对许可。</p> : null}
          <div className="grid gap-2 md:grid-cols-2">
            {HEARING_PERMISSIONS.map(([field, label]) => (
              <label key={field} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={permission[field]}
                  onChange={(event) => setPermission((currentPermission) => ({ ...currentPermission, [field]: event.target.checked }))}
                />
                {label}
              </label>
            ))}
          </div>
          <label className="flex flex-col gap-1">
            许可依据
            <input className="rounded-lg border border-stone-300 px-3 py-2" value={basis} onChange={(event) => setBasis(event.target.value)} />
          </label>
          <button className="w-fit rounded-lg border border-stone-400 px-3 py-2" type="button" disabled={current.status === "closed"} onClick={() => void savePermissions()}>
            确认庭审许可
          </button>
          <p>音频入口关闭。首版不采集录音。</p>
          <div className="flex flex-wrap gap-2">
            <select className="rounded-lg border border-stone-300 px-3 py-2" value={materialId} onChange={(event) => setMaterialId(event.target.value)}>
              <option value="">选择庭前材料</option>
              {materials.map((material) => (
                <option key={material.id} value={material.id}>
                  {material.original_name}
                </option>
              ))}
            </select>
            <input className="w-20 rounded-lg border border-stone-300 px-3 py-2" value={page} onChange={(event) => setPage(event.target.value)} />
            <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" onClick={() => void addPack()}>
              加入庭前材料包
            </button>
          </div>
          <ul className="text-sm">
            {current.pack.map((item) => (
              <li key={item.id}>
                {item.original_name} · 第 {item.page_number} 页
              </li>
            ))}
          </ul>
          <div className="flex flex-wrap gap-2">
            <button className="rounded-lg bg-stone-800 px-3 py-2 text-stone-50" type="button" disabled={current.status !== "preparing" || !current.permissions_confirmed || !current.permission.allow_device} onClick={() => void act("open")}>
              开始回放
            </button>
            <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" disabled={current.status !== "live"} onClick={() => void act("recess")}>
              休庭
            </button>
            <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" disabled={current.status !== "recessed" || !current.permissions_confirmed || !current.permission.allow_device} onClick={() => void act("resume")}>
              复庭
            </button>
            <button className="rounded-lg border border-stone-400 px-3 py-2" type="button" disabled={current.status === "closed"} onClick={() => void act("close")}>
              闭庭
            </button>
          </div>
          <label className="flex flex-col gap-1">
            发言人
            <input className="rounded-lg border border-stone-300 px-3 py-2" disabled={!canReplay} value={speaker} onChange={(event) => setSpeaker(event.target.value)} />
          </label>
          <label className="flex flex-col gap-1">
            回放发言
            <textarea className="min-h-20 rounded-lg border border-stone-300 px-3 py-2" disabled={!canReplay} value={utterance} onChange={(event) => setUtterance(event.target.value)} />
          </label>
          <div className="flex flex-wrap gap-2">
            <button
              className="rounded-lg border border-stone-400 px-3 py-2"
              type="button"
              disabled={!canReplay}
              onClick={() => {
                setSpeaker("买方代理人");
                setUtterance("第二批货我们从来没收到。");
              }}
            >
              回放样本 A
            </button>
            <button
              className="rounded-lg border border-stone-400 px-3 py-2"
              type="button"
              disabled={!canReplay}
              onClick={() => {
                setSpeaker("仲裁员");
                setUtterance("即使签收了，为什么就代表质量验收合格？");
              }}
            >
              回放样本 B
            </button>
            <button className="rounded-lg bg-stone-800 px-3 py-2 text-stone-50" type="button" disabled={!canReplay || !utterance.trim()} onClick={() => void replay()}>
              提交发言
            </button>
          </div>
          {lawyer && prompt ? (
            <div className="rounded-lg border border-stone-200 p-3">
              <p>{prompt.headline}</p>
              <button className="text-sm underline" type="button" onClick={() => setExpanded((value) => !value)}>
                {expanded ? "收起依据" : "展开依据"}
              </button>
              {expanded ? (
                <>
                  <p>{prompt.detail}</p>
                  <ul>
                    {citations.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </>
              ) : null}
            </div>
          ) : null}
          {!lawyer ? (
            <div>
              <h3 className="font-medium">助理核对队列</h3>
              <ul>
                {current.queue.map((item, index) => (
                  <li key={`${item.body}-${index}`}>{item.body}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {canInput && !transferAllowed ? <p>禁止回传。手记只在本机本次庭审中显示，离开本庭即清空。</p> : null}
          {analysisAllowed ? null : <p>分析未获准，只保留已获准的人工功能。</p>}
          <label className="flex flex-col gap-1">
            电子手记
            <textarea className="min-h-16 rounded-lg border border-stone-300 px-3 py-2" disabled={!canNote} value={note} onChange={(event) => setNote(event.target.value)} />
          </label>
          <button className="w-fit rounded-lg border border-stone-400 px-3 py-2" type="button" disabled={!canNote || !note.trim()} onClick={() => void saveNote()}>
            保存手记
          </button>
          {localNotes.map((item, index) => (
            <p key={index}>{item}</p>
          ))}
          {current.closed_lookup ? (
            <ul>
              {current.records.map((row) => (
                <li key={row.id}>
                  {row.kind} · {row.body}
                </li>
              ))}
            </ul>
          ) : (
            <p>闭庭后不能回查当庭内容。</p>
          )}
          <label className="flex flex-col gap-1">
            正式笔录
            <input type="file" disabled={!current.permission.allow_filing} accept=".txt,.pdf" onChange={(event) => {
              void uploadTranscript(event.target.files?.[0]);
              event.target.value = "";
            }} />
          </label>
          <ul>
            {current.filings.map((filing) => (
              <li key={filing.id}>
                {filing.original_name} · {filing.status === "filed" ? "已入卷" : "待审核"}
                {current.can_file && filing.status !== "filed" ? (
                  <button className="ml-2 underline" type="button" onClick={() => void approveFiling(filing.id)}>
                    核准入卷
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {notice ? <p>{notice}</p> : null}
      {error ? <p className="text-red-800">{error}</p> : null}
      {!current && error ? <button type="button" onClick={() => void refresh()}>重新打开庭次</button> : null}
    </>
  );
}
