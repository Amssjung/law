"""AI-10。推演、转述和复验只服务于本案阅卷，不写入正式事实或模型上下文。"""
import re
from collections import defaultdict

from apps.accounts.audit import record_audit
from apps.practice import reading_rules
from apps.practice.access import is_lawyer
from apps.practice.fulfillment import archive_locked
from apps.practice.model_gateway import AccessChanged
from apps.practice.models import FactConfirmation, FactStatement, InquiryEvent
from apps.practice.team_analysis import digest, shipment_conflicts

KINDS = {"client": "客户陈述（经办人转述，待核）", "lead": "人工补充线索（待核）",
         "relay": "转述推测（仍是假设）", "verify": "律师复验意见（仅限所引事实）",
         "defer": "暂缓提醒（不代表确认）"}
STALE = "问题、依据或回复已变化，请重新阅卷"
INVALID = "请核对追问、来源、回复内容和版本"
MAX_TOPICS = 100
PAYMENT = re.compile(r"未(?:全额|能|实际)?(?:付清|支付|付款|结清|到账|入账)|拒付|没有(?:到账|支付)|延期付款|申请展期")
EXCLUDED = re.compile(r"据称|客户称|转述|听说|猜测|推测|假设|拟议|传闻|据说|如果|尚待|计划|预计|或许|据悉|未经核实")
SUBJECT = re.compile("签约|签署|收款|开票|委托|代付|授权")
PAYMENT_PROOF = re.compile("支付|付款|付清|结清|到账|入账|收款|汇款|转账|展期|回款")


def location(row):
    return {key: row[key] for key in ("material_id", "version", "page", "offset", "quote")}


def reference(row):
    refs = reading_rules.REFERENCE.findall(row["quote"])
    return refs[0] if len(refs) == 1 else None


def topics(report, matter_id):
    """仅从规则已定位的完整原句提出问题。重复引用不新增独立依据。"""
    rows = report["excerpts"]
    items = []

    def add(kind, indices, level, impact, question, hypothesis=None, alternate=None, missing=None):
        sources = [location(rows[i]) for i in indices]
        key = digest(["inquiry_v1", matter_id, kind, sources, hypothesis])
        items.append(dict(key=key, kind=kind, sources=sources, level=level, impact=impact, question=question,
                          confidence="明确原文，实际原因待核" if hypothesis else "原文差异可定位，影响仍待核",
                          hypothesis=hypothesis, alternate=alternate, missing=missing))

    for diff in report["differences"]:
        kind = diff["kind"]
        indices = [v["index"] for v in diff["variants"]]
        if kind == "付款表述":
            add(kind, indices, "反对直接采信", "同一线索出现相反付款措辞。核对前不要据此认定已结清或执行抵扣。",
                "请承办律师优先向财务核实。" + diff["question"])
        elif kind == "主体名称":
            add(kind, indices, "争议意见", "合同主体与实际履行人可能不同。优先核对授权，避免把不同公司的款项合并。",
                "请向客户核实。" + diff["question"], "推测：可能存在受托收款或第三方履行安排。",
                "也可能涉及不同交易，或文件中的名称有误。", "缺少委托原件、权限范围、有效期间和交易对应关系。")
        else:
            add(kind, indices, "争议意见", "不同记载可能对应不同批次或口径。优先比对原件，暂不合并。",
                "请承办律师核实。" + diff["question"])

    for indices in shipment_conflicts(rows):
        add("同批次动作日期不一", indices, "争议意见", "可能是分批履行或记载差异。应先查原始凭证，不按出现次数判断。",
            "请业务经办人核对交易编号、批次、出库时间及签收回执。")
    for i, row in enumerate(rows):
        text = row["quote"]
        if row["uncertain"] or EXCLUDED.search(text) or not (row["dates"] or row["fields"] or row["anchor"] or row["roles"]):
            continue
        if PAYMENT.search(text) and not re.search("并未要求|并未申请|无需|未申请|未要求", text):
            add("付款进度", [i], "优先核实", "影响回款安排。先核对履行条件、沟通成本和客户目标，再讨论是否调整节奏。",
                "请承办律师向客户核实款项是否到期、是否存在争议，能否提供付款计划和银行凭证？",
                "推测：若确有到期未付，付款方可能面临短期资金周转压力。仅凭付款措辞无法判断其财务状况。",
                "也可能是验收争议、付款条件未满足或银行处理延迟。",
                "缺少到期依据、付款方说明、资金凭证和客户对回款时间的要求。")
        if any(d["label"] == "日期无效，待核" for d in row["dates"]):
            add("日期无效", [i], "优先核实", "可能影响期限计算，不登记推算日期。",
                "请承办律师立即核对原件、起算事件和送达凭证。真实日期是什么？")
        if re.search(r"([，。、；：])\1", text):
            add("重复标点", [i], "轻微提示", "仅提示文字格式，不影响原件或事实状态。",
                "请起草人核对原件后决定是否在草稿中修正。")
    priorities = {"反对直接采信": 0, "优先核实": 1, "争议意见": 2, "轻微提示": 3}
    return sorted(items, key=lambda item: priorities[item["level"]])


def confirmed(matter, report):
    # 人工确认时保存确认前的版本号，正式记录随后加一。只允许逐字完整句，拒绝片段和口述。
    by_text = {(r["material_id"], r["page"], r["quote"]): r for r in report["excerpts"]
               if not r["uncertain"] and not EXCLUDED.search(r["quote"]) and reference(r)}
    result = []
    records = FactConfirmation.objects.filter(
        fact__matter=matter, fact__status=FactStatement.CONFIRMED, fact__kind=FactStatement.OBSERVED,
        confirmed_by__isnull=False, fact__origin="", fact__source_material__isnull=False,
    ).select_related("fact")
    for approval in records:
        fact = approval.fact
        row = by_text.get((fact.source_material_id, fact.source_page, fact.body))
        if (row and approval.record_version + 1 == fact.record_version and approval.body == fact.body
                and approval.amount == fact.amount and approval.currency == fact.currency):
            result.append(dict(id=fact.pk, revision=fact.record_version, **location(row)))
    return result


def related(item, proof):
    refs = {reference(row) for row in item["sources"]}
    if None in refs or refs != {reference(proof)}:
        return False
    if any(s["material_id"] == proof["material_id"] or s["quote"] == proof["quote"] for s in item["sources"]):
        return False
    if item["kind"] in ("付款进度", "付款表述", "金额"):
        return bool(PAYMENT_PROOF.search(proof["quote"]))
    if item["kind"] == "主体名称":
        return bool(SUBJECT.search(proof["quote"]))
    if item["kind"] in ("日期无效", "送达日期", "同批次动作日期不一"):
        return any(d["iso"] for d in reading_rules.dates(proof["quote"]))
    return item["kind"] == "收货数量" and bool(reading_rules.QUANTITY.search(proof["quote"]))


def submit(user, matter, item, history, basis, data):
    kind = data.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise AccessChanged(400, INVALID)
    fields = {"client": {"body"}, "lead": {"body"}, "relay": {"parent"},
              "verify": {"body", "fact", "fact_version"}, "defer": set()}
    if (set(data) != {"key", "revision", "basis", "kind"} | fields[kind]
            or type(data["revision"]) is not int):
        raise AccessChanged(400, INVALID)
    if data["revision"] != len(history) or data["basis"] != basis:
        raise AccessChanged(409, STALE)
    if archive_locked(matter):
        raise AccessChanged(403, "案件已锁定，不能补充复核意见")
    event = InquiryEvent(matter=matter, topic=item["key"], revision=len(history) + 1,
                         kind=kind, actor=user, basis=basis)
    if "body" in data:
        body = data["body"]
        if (not isinstance(body, str) or not 1 <= len(body.strip()) <= 600
                or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", body)):
            raise AccessChanged(400, INVALID)
        event.body = body.strip()
    if kind == "verify":
        if not is_lawyer(user):
            raise AccessChanged(403, "仅有本案权限的律师可以复验")
        if not any(e.kind in ("client", "lead", "relay") for e in history):
            raise AccessChanged(409, "请先登记线索并核对补充材料")
        if type(data["fact"]) is not int or type(data["fact_version"]) is not int:
            raise AccessChanged(400, INVALID)
        if not any(p["id"] == data["fact"] and p["revision"] == data["fact_version"] for p in item["proofs"]):
            raise AccessChanged(409, "缺少当前同编号的独立确认原文，请补证后重新阅卷")
        event.fact_id, event.fact_version = data["fact"], data["fact_version"]
    if kind == "relay":
        parent = data["parent"]
        if not item["hypothesis"] or type(parent) is not int:
            raise AccessChanged(400, INVALID)
        if parent:
            event.parent = next((e for e in history if e.pk == parent and e.kind == "relay"), None)
            if not event.parent:
                raise AccessChanged(409, STALE)
    if kind == "defer" and item["level"] != "轻微提示":
        raise AccessChanged(400, "不能以忽略提示代替核实")
    event.save()
    record_audit(user, "inquiry." + kind, "登记阅卷追问处理记录", target_type="inquiry", target_id=event.pk)
    history.append(event)


def describe(item, history, basis):
    item["revision"] = len(history)
    item["events"] = [dict(id=e.pk, actor=e.actor.display_name or e.actor.username, kind=e.kind,
                           label=KINDS[e.kind], parent=e.parent_id, time=e.created_at.isoformat(),
                           body=item["hypothesis"] if e.kind == "relay" else e.body,
                           fact=e.fact_id, fact_version=e.fact_version) for e in history]
    item["unchanged"] = "原始引文、推测属性和不同意见均保留。正式事实、余额、期限、决定和文书未改动。"
    item["change"] = "尚无回复，等待人工核实。"
    item["current_proof"] = None
    if not history:
        return
    last = history[-1]
    if last.kind == "verify" and last.basis == basis and any(
            p["id"] == last.fact_id and p["revision"] == last.fact_version for p in item["proofs"]):
        item["current_proof"] = next(p for p in item["proofs"] if p["id"] == last.fact_id)
        item["change"] = f"已复验，仅更新核对意见，依据事实 #{last.fact_id} 第 {last.fact_version} 版。"
        item["question"] = "请律师另行评估是否需要修改方案或文书。该凭证不能单独证明动机或财务状况。"
    elif last.kind == "defer":
        item["change"] = "已暂缓本条格式提示。"
        item["question"] = "如需处理，可补充线索后重新核对。"
    else:
        item["change"] = ("依据或回复已变化，旧意见需重新核实。" if any(e.kind == "verify" for e in history)
                          else "新增待核线索，尚未证实。")
        if last.kind == "verify":
            item["question"] = "请重新核对变更的凭证、事实版本及证明范围，勿沿用历史意见。"
        elif last.kind == "relay":
            item["question"] = "转述没有增加独立证据。请承办律师提供可核对的原始记录，并核查其他解释。"
        elif re.search("资金|周转|现金流", last.body):
            item["question"] = "资金情况由谁、何时说明？能否提供对应交易的银行凭证、延期申请或书面付款计划？"
        elif re.search("委托|代付|代收|控制", last.body):
            item["question"] = "谁授权谁办理哪笔交易？请核对授权原件、有效期、收款账户和履行记录。"


def review(user, matter, report, snapshot, complete, context, reply):
    all_items = topics(report, matter.pk)
    items = all_items[:MAX_TOPICS]
    by_key = {item["key"]: item for item in items}
    if reply is not None and (not isinstance(reply.get("key"), str) or reply["key"] not in by_key):
        raise AccessChanged(409, STALE)
    proofs = confirmed(matter, report) if complete and items else []
    basis = digest([snapshot, context, proofs]) if items else ""
    history = defaultdict(list)
    if items:
        for event in InquiryEvent.objects.filter(matter=matter, topic__in=by_key).select_related("actor").order_by("pk"):
            history[event.topic].append(event)
    for item in items:
        item["proofs"] = [proof for proof in proofs if related(item, proof)]
        events = history[item["key"]]
        if reply is not None and reply["key"] == item["key"]:
            submit(user, matter, item, events, basis, reply)
        describe(item, events, basis)
    if reply is not None:
        if complete and confirmed(matter, report) != proofs:
            raise AccessChanged(409, STALE)
        if reply["kind"] == "verify" and not is_lawyer(user):
            raise AccessChanged(403, "律师权限已变化，请重新阅卷")
    return dict(items=items, basis=basis, omitted=len(all_items) - len(items), locked=archive_locked(matter),
                can_verify=is_lawyer(user))
