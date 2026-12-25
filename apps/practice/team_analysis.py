"""AI-8。本轮的依赖只能由服务端生成，独立复核只读取有效原页。"""
import hashlib
import json
import re

from apps.practice import long_review, model_gateway as gateway, reading_rules, review_cards, skills
from apps.practice.models import EvidenceLink, Issue, ModelPurpose
from apps.practice.retrieval import check_restore

LEGACY_RECIPE = "team_v1"
RECIPE = "team_v2"
CHECK = "original_check"
EVIDENCE = "issue_review"
COMPARE = "reconcile"
MAX_BATCHES = 32
MAX_ALERTS = 128
SHIPMENT = re.compile(r"第[一二三四五六七八九十百0-9]{1,8}批(?:次)?(?:货物)?(?:发出|发货|签收|交付|入库)")
NEGATIVE = re.compile(r"尚未交付|未交货|未签收|拒收|未验收|未履行|不予认可|未付清|未付款|未到账|未收到|未支付")


class Halt(Exception):
    """仅使用可向调用者展示的固定错误。"""


def digest(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def counter_version():
    return digest([review_cards.CARDS, {code: rule.pattern for code, rule in review_cards.TRIGGERS.items()}])


def issues(matter, pages):
    visible = {(p.material_id, p.page_number): p.material.version_number for p in pages}
    items = {i.pk: dict(id=i.pk, title=i.title, revision=i.record_version, evidence=[])
             for i in Issue.objects.select_for_update().filter(matter=matter).order_by("pk")}
    links = EvidenceLink.objects.select_for_update().filter(issue_id__in=items, status=EvidenceLink.RECORDED)
    for link in links.order_by("pk"):
        version = visible.get((link.material_id, link.page_number))
        if version is not None:
            items[link.issue_id]["evidence"].append(dict(
                id=link.pk, revision=link.record_version, material=link.material_id, version=version,
                page=link.page_number, supports=link.supports, scope=link.support_scope, limitation=link.limitation,
            ))
    return list(items.values())


def plan(matter, pages, focus, fact_scope):
    try:
        check_restore()
    except gateway.AccessChanged as exc:
        raise Halt("恢复后需先复核检索权限，暂不能使用多角色分析") from exc
    batches, facts, spans = partition(pages, focus, fact_scope)
    context = issues(matter, pages)
    return dict(recipe=RECIPE, batches=batches, fact_steps=facts, spans=spans, checkpoints={},
                review_issues=bool(context),
                context=digest([matter.matter_type, context])), context


def fact_prompt(scope, pair):
    return scope + skills.model_prompt(ModelPurpose.FACT, [pair]) + (
        "\n原文结束。逐句回看整页，包括页首。目录、标题和装订说明不影响正文事件提取。没有金额的事件也要保留原文、日期和否定词，并给出具体核对步骤。"
    )


def partition(pages, focus, fact_scope):
    batches, facts, spans = {}, [], {}
    batch = []

    def safe(pairs):
        return gateway._safe_prompt(skills.model_prompt(ModelPurpose.TIMELINE, pairs))

    for page in pages:
        selected = [page.material_id, page.page_number] == focus

        def fits(text):
            pair = (page.page_number, text)
            return safe([pair]) and (not selected or gateway._safe_prompt(fact_prompt(fact_scope, pair)))

        try:
            for start, end in long_review.split(page.text, fits):
                pair = (page.page_number, page.text[start:end])
                span = [page.pk, start, end]
                if selected:
                    fact = ModelPurpose.FACT if not facts else f"fact_{len(facts) + 1}"
                    facts.append(fact)
                    spans[fact] = [span]
                # 同页的两段不能进入同一批，避免同页码相同引文被错误归属。
                if not batch or start or not safe(batch + [pair]) or len(batch) >= 32:
                    if len(batches) >= MAX_BATCHES:
                        raise Halt("时间线超过批次预算，请分卷或人工核对")
                    name = f"timeline_{len(batches) + 1}"
                    batches[name], spans[name], batch = [], [], []
                batch.append(pair)
                batches[name].append(page.pk)
                spans[name].append(span)
        except ValueError as exc:
            raise Halt("单句超过安全分段预算，请分卷或人工核对") from exc
    return batches, facts, spans


def timeline_batches(pages, focus, fact_scope):
    # 旧版独立探针只接收整页编号，不能把分段误读为整页。
    batches, _, spans = partition(pages, focus, fact_scope)
    if any(start for name in batches for _, start, _ in spans[name]):
        raise Halt("请使用支持分段的阅卷入口")
    return batches


def enabled(snapshot):
    return snapshot["recipe"] in (RECIPE, LEGACY_RECIPE)


def roots(snapshot):
    facts = snapshot.get("fact_steps", [ModelPurpose.FACT])
    return [*facts, *snapshot["batches"], CHECK] + ([EVIDENCE] if snapshot["review_issues"] else [])


def review_issues(context):
    """按争点及证明范围分组，登记为不支持不等于已证明相反事实。"""
    assessments = {}
    for issue in context:
        groups = {}
        for item in issue["evidence"]:
            groups.setdefault(item["scope"], set()).add(item["supports"])
        if not groups:
            note = "尚缺有效引证，请补查原件。"
        elif any(len(sides) == 2 for sides in groups.values()):
            note = "同一范围有支持与不支持记录，请查明差异，不能按数量决定。"
        elif len({item["supports"] for item in issue["evidence"]}) == 2:
            note = "支持与不支持记录涉及不同范围，请分项核对，不宜相互抵消。"
        else:
            note = "仅见单侧记录，请补查相反材料。"
        assessments[str(issue["id"])] = note
    return assessments


def shipment_conflicts(excerpts):
    """同一句有明确批次、动作和单一完整日期才对照，不合并交易。"""
    dates = {}
    for index, row in enumerate(excerpts):
        matches = SHIPMENT.findall(row["quote"])
        if len(matches) == len(row["dates"]) == 1 and row["dates"][0]["iso"] and not row["uncertain"]:
            dates.setdefault((row["anchor"], matches[0]), {}).setdefault(row["dates"][0]["iso"], index)
    return [list(variants.values()) for variants in dates.values() if len(variants) > 1]


def independent(pages):
    # 此角色没有主分析参数，逐页另查。偏移和长度均对应原始页文本。
    refs = [dict(material_id=p.material_id, version=p.material.version_number,
                 page=p.page_number, reason="", text=p.text) for p in pages]
    scan = reading_rules.scan(refs, ())
    if any(p["reason"] or p["long_line"] for p in refs):
        raise Halt("原文复核遇到长句或候选超限，请分卷核对")
    alerts, counterpoints = [], []

    def challenge(row, code):
        if len(counterpoints) >= MAX_ALERTS:
            raise Halt("反方核对线索超限，请分卷核对")
        counterpoints.append(dict(material=row["material_id"], version=row["version"], page=row["page"],
                                  offset=row["offset"], length=len(row["quote"]), code=code,
                                  **review_cards.CARDS[code]))

    def add(row, kind, question):
        if len(alerts) >= MAX_ALERTS:
            raise Halt("复核线索超限，请分卷核对")
        alerts.append(dict(material=row["material_id"], version=row["version"], page=row["page"],
                           offset=row["offset"], length=len(row["quote"]), kind=kind, question=question))

    for diff in scan["differences"]:
        for variant in diff["variants"]:
            add(scan["excerpts"][variant["index"]], diff["kind"] + "存在差异", diff["question"])
    for indices in shipment_conflicts(scan["excerpts"]):
        for index in indices:
            challenge(scan["excerpts"][index], "date")
            add(scan["excerpts"][index], "同批次动作日期不一", "请核对交易编号、实际批次、发货和签收凭证。")
    for batch, action, indices in long_review.opposite_actions(scan["excerpts"]):
        for index in indices:
            add(scan["excerpts"][index], f"{batch}{action}表述相反", "请核对编号、陈述主体、时间先后和原始凭证。")
    for page, ref in zip(pages, refs):
        for quote, offset, _ in reading_rules.segments(page.text):
            if NEGATIVE.search(quote):
                add(dict(ref, quote=quote, offset=offset), "否定或限制措辞", "请核对批次、时点、条件及相反凭证。")
            if reading_rules.TEMPLATE.search(quote):
                continue
            for code, pattern in review_cards.TRIGGERS.items():
                if pattern.search(quote):
                    challenge(dict(ref, quote=quote, offset=offset), code)
    return dict(pages=[p.pk for p in pages], alerts=alerts, counterpoints=counterpoints)


def branches(snapshot, results):
    ordered = sorted(snapshot["batches"], key=lambda name: int(name.rsplit("_", 1)[1]))
    events = [item for name in ordered for item in results[name]]
    facts = [item for name in snapshot.get("fact_steps", [ModelPurpose.FACT]) for item in results[name]]
    events.sort(key=lambda item: item.get("occurred_on") or "9999-12-31")
    return {ModelPurpose.FACT: facts, ModelPurpose.TIMELINE: events}


def reconcile(snapshot, pages, results):
    check = results[CHECK]
    if check["pages"] != [p.pk for p in pages]:
        raise Halt("原文复核页次不完整，请重新发起")
    original = {(p.material_id, p.material.version_number, p.page_number): p.text for p in pages}
    rows = branches(snapshot, results)
    objections = []
    for alert in check["alerts"]:
        key = alert["material"], alert["version"], alert["page"]
        start = alert["offset"]
        quote = original[key][start:start + alert["length"]]
        cited = [role for role, items in rows.items() if any(
            (item["material_id"], item["material_version"], item["page_number"]) == key
            and quote in item["support_quote"]
            and ("source_offset" not in item or item["source_offset"] <= start
                 and start + len(quote) <= item["source_offset"] + len(item["support_quote"]))
            for item in items)]
        missing = not cited
        objections.append(dict(alert, quote=quote, cited=cited,
                               level="反对直接采信" if missing else "保留异议",
                               impact="主分析引文未覆盖本句，可能影响履行认定或金额归属。" if missing
                               else "已引用仍需判断适用范围，不能据此合并主体、交易或事件。"))
    referenced = {(item["material_id"], item["page_number"]) for item in rows[ModelPurpose.TIMELINE]}
    uncovered = [[p.material_id, p.page_number] for p in pages if (p.material_id, p.page_number) not in referenced]
    batches = long_review.summaries(snapshot, results, pages) if "spans" in snapshot else []
    counterpoints = []
    for item in check.get("counterpoints", []):
        text = original[item["material"], item["version"], item["page"]]
        start = item["offset"]
        counterpoints.append(dict(item, quote=text[start:start + item["length"]]))
    return dict(objections=objections, counterpoints=counterpoints, uncovered=uncovered,
                batches=batches, assessments=results.get(EVIDENCE, {}),
                limitation="各批均以原页为依据，原文另由规则复核。引文覆盖不代表整段已核实，意见一致不能证明事实。",
                decision="请承办律师核对各方依据，决定是否补证或调整分析。核对不会消除异议。",
                follow_up="请在首轮阅卷中核验法域、时点、适用条件和例外，补充材料后重新发起。")
