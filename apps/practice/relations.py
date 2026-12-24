"""一案一套付款线索。原页是唯一文字来源，律师勾选只表示需要结合本案目标核对。"""
import hashlib
import re

from django.db import transaction

from apps.accounts.audit import record_audit
from apps.practice import coverage, model_gateway, retrieval
from apps.practice.access import HIDDEN, can_view_matter, is_lawyer
from apps.practice.amount_mentions import mentions, normalized
from apps.practice.fulfillment import archive_locked
from apps.practice.model_access import active_actor, current_materials
from apps.practice.models import MaterialPage, MatterRelations, PotentialMatter
from apps.practice.team_analysis import digest

GOALS = {"verify": "核对付款情况", "recover": "核对追款依据", "defend": "核对付款抗辩"}
ROLES = {"client": "委托方", "counterparty": "相对方"}
STATES = {"已": "已付", "已经": "已付", "尚未": "未付", "未": "未付", "应": "应付", "应当": "应付",
          "拟": "拟付", "": "状态待核"}
LINE = re.compile(r"[^。！？!?；;\r\n]+[。！？!?；;]?")
LIMIT = 100
HINT_BYTES = 480
FINAL_INSTRUCTION = '\n本段勾选付款句的例外要求：不要概括。candidate 与 quote 两个字段必须相同，逐字复制整句，包括双方全名、金额与标点；direction 必须为 ""。'


def _events(matter, pages, basis):
    # 只接受原页上的完整双边表述。绝不借用全所别名、简写或另一案的角色。
    parties = {matter.client_party.strip(): "client", matter.counterparty.strip(): "counterparty"}
    if len(parties) != 2 or "" in parties:
        return
    name = "(?:" + "|".join(map(re.escape, parties)) + ")"
    state = "(已经|尚未|应当|已|未|应|拟)?"
    pattern = re.compile(rf"({name})\s*{state}\s*向\s*({name})\s*{state}\s*"
                         r"(?:支付|给付|偿还|汇款|转账)\s*(本金|利息|违约金|尾款|货款|租金|服务费)?\s*(.{1,64})")
    for page in pages:
        for sentence in LINE.finditer(page.text):
            raw = sentence[0]
            quote = raw.strip()
            match = pattern.fullmatch(quote.rstrip("。；;").rstrip())
            if not match or match[1] == match[3] or (match[2] and match[4]):
                continue
            token = normalized(match[6].strip())
            values = list(mentions(token))
            if len(values) != 1 or values[0][:2] != (0, len(token)):
                continue
            value, currency = values[0][2]
            if not currency or value is None or value <= 0:
                continue
            start = sentence.start() + len(raw) - len(raw.lstrip())
            yield dict(key=digest([basis, page.pk, start, quote]), material=page.material_id,
                       version=page.material.version_number, page=page.page_number, start=start,
                       end=start + len(quote), quote=quote, payer=parties[match[1]], recipient=parties[match[3]],
                       state=STATES[match[2] or match[4] or ""], purpose=match[5] or "",
                       amount=format(value, "f"), currency=currency)


def _edge(event):
    return {key: value for key, value in event.items() if key != "quote"}


def _project(matter, pages, record):
    basis = digest(["relations_v1", matter.firm_id, matter.pk, matter.team_id, matter.client_party,
                    matter.counterparty, matter.related_parties, matter.matter_type, matter.scope,
                    matter.instruction_authority, matter.authorization_basis,
                    [[p.material_id, p.material.version_number, p.material.sha256, p.pk, p.page_number,
                      hashlib.sha256(p.text.encode()).hexdigest()] for p in pages]])
    events = []
    overflow = False
    for event in _events(matter, pages, basis):
        if len(events) == LIMIT:
            # 不把前 100 条当成全卷，也不让旧关系阻止撤回或无提示阅卷。
            events.clear()
            overflow = True
            break
        events.append(event)
    selected = []
    stale = False
    if record and (record.events or record.goal):
        reviewer = record.reviewed_by
        valid = (record.basis == basis and record.goal in GOALS and isinstance(record.events, list)
                 and reviewer.is_active and can_view_matter(reviewer, matter) and is_lawyer(reviewer))
        if valid:
            keys = {e["key"] for e in record.events if isinstance(e, dict) and isinstance(e.get("key"), str)}
            selected = [e for e in events if e["key"] in keys]
            valid = bool(selected) and [_edge(e) for e in selected] == record.events
        stale = not valid
    return dict(matter_id=matter.pk, client=matter.client_party, counterparty=matter.counterparty,
                revision=record.revision if record else 0, basis=basis, events=events, stale=stale, overflow=overflow,
                goal=record.goal if record and not stale else "",
                selected=[] if stale else [e["key"] for e in selected], goals=GOALS)


def _record(matter):
    return MatterRelations.objects.select_for_update().filter(matter=matter).select_related("reviewed_by").first()


@transaction.atomic
def relation_request(user, session, matter_id, payload=None):
    matter = PotentialMatter.objects.select_for_update().filter(pk=matter_id, firm_id=user.firm_id,
                                                               status=PotentialMatter.FILED).first()
    if not matter or not active_actor(user, session) or not can_view_matter(user, matter):
        return 404, HIDDEN, None
    try:
        retrieval.check_restore()
        record = _record(matter)
        materials = list(current_materials(matter).select_for_update().order_by("pk"))
        pages = list(MaterialPage.objects.select_for_update().filter(material__in=materials)
                     .select_related("material").order_by("material_id", "page_number"))
        if not coverage.complete(materials, pages):
            return 409, "材料尚未完整解析，请先核对原件。", None
        view = _project(matter, pages, record)
    except model_gateway.AccessChanged as exc:
        return exc.response
    if not active_actor(user, session) or not can_view_matter(user, matter):
        return 404, HIDDEN, None
    view["can_edit"] = is_lawyer(user) and not archive_locked(matter)
    if payload is None:
        return 200, "", view
    if not view["can_edit"]:
        return 403, "仅获本案授权的律师可在未锁定案件中核对关系。", None
    if (not isinstance(payload, dict) or set(payload) != {"revision", "basis", "goal", "selected"}
            or type(payload["revision"]) is not int or not isinstance(payload["basis"], str)):
        return 400, "请提供当前版本和来源。", None
    if payload["revision"] != view["revision"] or payload["basis"] != view["basis"]:
        return 409, "本案关系或原件已变化，请刷新后重新核对。", None
    keys, goal = payload["selected"], payload["goal"]
    if (not isinstance(keys, list) or len(keys) > LIMIT or not all(isinstance(k, str) for k in keys)
            or not isinstance(goal, str) or (goal not in GOALS if keys else goal != "")
            or len(set(keys)) != len(keys) or not set(keys) <= {e["key"] for e in view["events"]}):
        return 400, "请选择本案有效线索和核对目标，或同时清空。", None
    record = record or MatterRelations(matter=matter)
    record.revision += 1
    record.basis, record.goal, record.reviewed_by = view["basis"], goal, user
    record.events = [_edge(e) for e in view["events"] if e["key"] in keys]
    record.save()
    record_audit(user, "relations.review", f"核对本案关系第 {record.revision} 版，共 {len(keys)} 条",
                 target_type="matter", target_id=matter.pk)
    view.update(revision=record.revision, goal=goal, selected=[e["key"] for e in record.events], stale=False)
    return 200, "", view


def bind(matter, pages, focus):
    """原件已由联合分析加锁并检查。快照只留指纹，工作进程每次从本案重建提示。"""
    record = _record(matter)
    if not record:
        return None, False
    if not record.events and not record.goal:
        return digest(["cleared", matter.pk, record.revision]), False
    view = _project(matter, pages, record)
    stamp = digest(["relation_prompt_v1", record.revision, view["basis"], view["goal"], view["selected"], view["stale"]])
    events = [e for e in view["events"] if e["key"] in view["selected"] and [e["material"], e["page"]] == focus]
    if events:
        page = next(p for p in pages if [p.material_id, p.page_number] == focus)
        page.relation_context = (GOALS[view["goal"]], events)
    return stamp, bool(events)


def consistent(pages, rows):
    """勾选付款句被事实候选引用时，拒绝截掉主体、逆转方向或改写应付为已付。"""
    for page in pages:
        if not hasattr(page, "relation_context"):
            continue
        for row in rows:
            if (row["material_id"], row["page_number"]) != (page.material_id, page.page_number):
                continue
            start = row["source_offset"]
            end = start + len(row["support_quote"])
            for event in page.relation_context[1]:
                if start >= event["end"] or end <= event["start"]:
                    continue
                original = event["quote"].rstrip("。；;")
                if (row.get("direction") or row["candidate"].strip().rstrip("。；;") != original
                        or row["support_quote"].rstrip("。；;") != original):
                    return False
    return True


def hint(page, span):
    """只对分配给事实角色的当前片段给出角色提示。过长时不选取部分方向。"""
    if not hasattr(page, "relation_context"):
        return ""
    goal, events = page.relation_context
    rows = []
    for e in events:
        if span[0] == page.pk and span[1] <= e["start"] and e["end"] <= span[2]:
            rows.append(f"第{e['start'] - span[1] + 1}字起，{ROLES[e['payer']]}向{ROLES[e['recipient']]}，{e['state']}")
    if not rows:
        return ""
    prefix = (f"本案核对目标为{goal}。人工勾选的本段付款线索仅供核查，不能作证据，须逐字回查原文和反证。"
              '以下付款句不是银行流水，direction 必须填空字符串 ""，禁止填 income 或 expense。'
              "付款句的 candidate 和 quote 均逐字复制原句，保留双方全称、应付或已付状态。")
    result = prefix + "；".join(rows) + "。\n"
    return result if len(result.encode()) <= HINT_BYTES else prefix + "线索较多，请逐笔核对方向。\n"
