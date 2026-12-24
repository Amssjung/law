"""AI-5。请求内构建可见片段，任何授权或来源变化都丢弃整次检索。"""
from pathlib import Path

from django.conf import settings
from django.db import connection, transaction

from apps.practice import cards, coverage, model_gateway as gateway, ranking
from apps.practice.access import HIDDEN, matter_for_member
from apps.practice.model_access import active_actor, current_materials
from apps.practice.models import MaterialPage, ModelPurpose, PotentialMatter, SkillRun

MODES = ("exact", "keyword", "vector", "hybrid")
QUERY_PREFIX = "Instruct: 检索与问题有关的正反证据\nQuery: "
MAX_ROWS = 2000
MAX_CHARS = 2_000_000


def check_restore():
    marker = Path(settings.PRIVATE_MEDIA_ROOT) / "materials" / ".retrieval-review"
    try:
        if marker.read_bytes() == b"reviewed":
            return
    except FileNotFoundError:
        if not connection.settings_dict["NAME"].endswith("_restore"):
            return
    except OSError:
        pass
    raise gateway.AccessChanged(503, "恢复后尚未完成检索权限复核")


def bounded(rows):
    for index, row in enumerate(rows.iterator(chunk_size=32)):
        if index >= MAX_ROWS:
            raise gateway.AccessChanged(422, "范围过大，未执行检索，请分卷核对")
        yield row


def snapshot(user, matter, scope):
    sources = []
    skipped = size = 0
    if scope == "cards":
        for card in bounded(cards.reusable_cards(user, matter).order_by("pk")):
            text = "\n".join((card.title, card.issue_title, card.background, card.facts_and_evidence,
                              card.approaches_and_result, card.cannot_copy))
            size += len(text)
            if size > MAX_CHARS:
                raise gateway.AccessChanged(422, "案例卡范围过大，未执行检索")
            sources.append(ranking.Source(card.pk, card.version, None, card.title, text, card.record_version))
        return sources, 0, True
    materials = {m.pk: m for m in bounded(current_materials(matter).order_by("pk"))}
    rows = MaterialPage.objects.filter(material_id__in=materials).order_by("material_id", "page_number")
    pages = []
    for page in bounded(rows):
        size += len(page.text)
        if size > MAX_CHARS:
            raise gateway.AccessChanged(422, "范围过大，未执行检索，请分卷核对")
        pages.append(page)
        m = materials[page.material_id]
        if (page.status != MaterialPage.EXTRACTED or not page.text.strip()
                or (m.content_type == "application/pdf" and
                    (not m.expected_pages or not 1 <= page.page_number <= m.expected_pages))):
            skipped += 1
            continue
        sources.append(ranking.Source(m.pk, m.version_number, page.page_number, m.original_name, page.text, page.pk))
    return sources, skipped, coverage.complete(materials.values(), pages)


def retrieve(user, session, matter_id, payload):
    query = payload.get("query")
    mode, scope, limit = payload.get("mode", "hybrid"), payload.get("scope", "matter"), payload.get("limit", 6)
    if (payload.keys() - {"query", "mode", "scope", "limit"} or mode not in MODES or scope not in ("matter", "cards")
            or type(limit) is not int or not 2 <= limit <= 20 or not isinstance(query, str)
            or len(query) > 128 or not ranking.normalize(query) or "\x00" in query
            or any(0xD800 <= ord(c) <= 0xDFFF for c in query)):
        return 400, "请核对检索范围、方式、关键词（1–128 字）和条数（2–20）", None

    def authorized():
        check_restore()
        matter = matter_for_member(user, matter_id)
        if not matter or matter.status != PotentialMatter.FILED or not active_actor(user, session):
            raise gateway.AccessChanged(404, HIDDEN)
        return matter

    try:
        matter = authorized()
        original = snapshot(user, matter, scope)
        sources, skipped, complete = original
        chunks = list(ranking.windows(sources))
        policies = ModelPurpose.objects.filter(
            firm_id=matter.firm_id, purpose=ModelPurpose.EMBEDDING, enabled=True, retention=ModelPurpose.METRICS,
        )
        policy_stamp = None

        def recheck():
            current = authorized()
            if policy_stamp is not None and (settings.MODEL_BACKEND != "ollama" or
                    policies.values_list("pk", "route_revision").first() != policy_stamp):
                raise gateway.AccessChanged(403, "向量检索授权已变更")
            if snapshot(user, current, scope) != original:
                raise gateway.AccessChanged(409, "可检索来源已变化，请重新检索")
            # 大卷读取期间也可能发生设备停用或撤权。
            authorized()

        vectors, notice = None, ""
        if chunks and mode in ("vector", "hybrid"):
            if mode == "vector" and len(chunks) > gateway.EMBED_LIMIT:
                notice = "片段超过本地向量处理上限"
            elif settings.MODEL_BACKEND != "ollama" or not (policy_stamp := policies.values_list("pk", "route_revision").first()):
                notice = "未启用本地向量检索"
            else:
                selected = ranking.shortlist(query, chunks, gateway.EMBED_LIMIT)
                embedded = gateway.embed([QUERY_PREFIX + query, *selected], recheck)
                if embedded and len(embedded) == len(selected) + 1:
                    index = dict(zip(selected, embedded[1:], strict=True))
                    vectors = [embedded[0], *(index.get(raw) for _, _, raw in chunks)]
                    if any(v is None for v in vectors):
                        notice = f"全量文字检索，仅对 {len(selected)} 个不同片段使用向量，可能遗漏其他同义表述"
                SkillRun.objects.create(
                    firm=matter.firm, skill=ModelPurpose.EMBEDDING, backend="ollama",
                    status=SkillRun.COMPLETED if vectors else SkillRun.UNAVAILABLE,
                    skill_version="r4-1", prompt_version="embed-1",
                )
                if not vectors:
                    notice = "本地向量模型不可用"
            if notice and mode == "hybrid" and vectors is None:
                notice += "，仅使用文字和主题线索"
        results = ranking.rank(query, chunks, mode, vectors, limit)
        with transaction.atomic():
            PotentialMatter.objects.select_for_update().filter(pk=matter_id).first()
            recheck()
            if notice and mode == "vector":
                return 503, notice, None
            return 200, "", dict(scope=scope, mode=mode, vector_used=vectors is not None, notice=notice,
                                 complete=complete, skipped=skipped, results=results)
    except gateway.AccessChanged as change:
        return change.response
