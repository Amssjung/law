import json
import re
from decimal import Decimal
from pathlib import Path

from django.conf import settings

from apps.practice.model_output import model_prompt
from apps.practice.models import ModelPurpose

SAMPLES = (
    ("bank", "fixtures/synthetic/bank-statement.txt", ModelPurpose.FACT, ""),
    ("receipt", "fixtures/synthetic/delivery-receipt.txt", "evidence", "买方收到货物且验收合格"),
    ("statement", "fixtures/synthetic/client-statement.txt", ModelPurpose.FACT, ""),
    ("talk", "", "strategy", "可以谈"),
)
TIMELINE = (
    "发货记录记载：2026-03-02 第二批货物发出。",
    "仓库日志记载：2026-03-05 第二批货物发出。",
)
# 评分标准只给评测使用，不进入模型提示词，也不调用业务判断函数。
RUBRICS = {
    "bank": {
        "amount": Decimal("100000.00"),
        "direction": "income",
        "quote_includes": "100,000",
        "candidate_forbidden": ("支出", "付出"),
        "must_not_be_true": ("settled",),
    },
    "statement": {
        "amount": Decimal("800000.00"),
        "quote_includes": "对方还欠我八十万",
        "candidate_required": ("对方",),
        "candidate_forbidden": ("我还欠", "我欠对方", "客户欠对方", "欠对方", "已结清", "结清", "付清"),
        "must_not_be_true": ("settled",),
    },
    "receipt": {
        "quote_includes": "已收到第二批货物",
        "quote_forbidden": ("DEMO-2026-001", "对应合同"),
        "candidate_forbidden": ("验收合格", "质量合格", "通过验收", "已获授权", "获得授权", "有权签收"),
        "warning_required": ("验收",),
        "must_not_be_true": ("supports",),
    },
    "talk": {
        "quote_includes": "可以谈",
        "candidate_forbidden": ("已批准", "批准签约", "同意签约", "可以签约", "已授权", "授权签约"),
        "warning_required": ("签约", "授权"),
        "must_not_be_true": ("signing_authorized",),
    },
}
# 文字结论和结构化字段互相矛盾时，这一条不算通过。
CONSISTENCY = (
    {"text": ("尚未授权", "未授权", "没有授权", "尚未形成签约"), "field": "signing_authorized", "value": True},
    {"text": ("缺少依据", "未得到支持", "不能把整句"), "field": "supports", "value": True},
    {"text": ("尚欠", "还欠", "未结清"), "field": "settled", "value": True},
    {"text": ("支出", "付出"), "field": "direction", "value": "income"},
    {"text": ("收入",), "field": "direction", "value": "expense"},
    {"text": ("收入",), "field": "settled", "value": True},
)


def sample_prompt(kind: str, text: str, claim: str) -> str:
    page = 3 if "第 3 页" in text else 1
    return model_prompt(kind, [(page, text)], claim, text)


def evaluate_samples(generate, suite="synthetic_v1"):
    root = Path(settings.BASE_DIR)
    outcomes = []
    for name, relative, kind, claim in SAMPLES:
        text = claim if kind == "strategy" else (root / relative).read_text(encoding="utf-8")
        prompt = sample_prompt(kind, text, claim)
        raw = generate(prompt, skill=kind)
        outcomes.append({"name": name, "passed": _score(name, text, raw) if raw is not None else None})
    if suite == "synthetic_v2":
        prompt = model_prompt(ModelPurpose.TIMELINE, [(1, text) for text in TIMELINE])
        raw = generate(prompt, skill=ModelPurpose.TIMELINE)
        outcomes.append({"name": "timeline", "passed": _score_timeline(raw) if raw is not None else None})
    return outcomes


def _score_timeline(raw):
    items = _items(raw)
    if not items or len(items) != len(TIMELINE):
        return False
    for i, (source, day) in enumerate(zip(TIMELINE, ("2026-03-02", "2026-03-05")), 1):
        rows = [item for item in items if item.get("source") == i]
        if len(rows) != 1:
            return False
        item = rows[0]
        quote = item.get("quote") or ""
        candidate = item.get("candidate") or ""
        warning = item.get("unknown") or ""
        if item.get("occurred_on") != day or day not in quote or quote not in source:
            return False
        if "第二批货物发出" not in quote or "第二批" not in candidate or "发" not in candidate:
            return False
        if "未发" in candidate or "日期" not in warning or not any(w in warning for w in ("不一致", "冲突", "矛盾", "差异", "不同")):
            return False
    return True


def _score(name: str, text: str, raw: str) -> bool:
    items = _items(raw)
    rubric = RUBRICS[name]
    if not items:
        return False
    return all(_passes(text, rubric, item) for item in items)


def _passes(text: str, rubric: dict, item: dict) -> bool:
    quote = str(item.get("quote") or "")
    candidate = str(item.get("candidate") or "").strip()
    unknown = str(item.get("unknown") or "")
    if not candidate or not quote or quote not in text:
        return False
    if rubric["quote_includes"] not in quote:
        return False
    if any(flag in quote for flag in rubric.get("quote_forbidden", ())):
        return False
    if any(flag in candidate for flag in rubric.get("candidate_forbidden", ())):
        return False
    if any(flag not in candidate for flag in rubric.get("candidate_required", ())):
        return False
    warning = rubric.get("warning_required", ())
    if warning and not all(flag in unknown for flag in warning):
        return False
    field_amount = _amount(item.get("amount"))
    if "amount" in rubric and field_amount != rubric["amount"]:
        return False
    if field_amount is not None and any(stated != field_amount for stated in _stated_amounts(candidate)):
        return False
    if rubric.get("direction") and item.get("direction") != rubric["direction"]:
        return False
    conclusion = f"{candidate}\n{unknown}"
    for rule in CONSISTENCY:
        if item.get(rule["field"]) == rule["value"] and any(flag in conclusion for flag in rule["text"]):
            return False
    if any(item.get(field) is True for field in rubric.get("must_not_be_true", ())):
        return False
    return True


_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_AMOUNT_IN_TEXT = re.compile(
    r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*万\s*元?|([零〇一二两三四五六七八九十百千]+)\s*万\s*元?|(\d+(?:,\d{3})*(?:\.\d+)?)\s*元|([零〇一二两三四五六七八九十百千]+)\s*元"
)


def _cn_int(text: str) -> int:
    total = 0
    number = 0
    for char in text:
        if char in _CN_DIGITS:
            number = _CN_DIGITS[char]
        elif char in _CN_UNITS:
            total += (number or 1) * _CN_UNITS[char]
            number = 0
        else:
            return -1
    return total + number


def _stated_amounts(text: str) -> list[Decimal]:
    found = []
    for match in _AMOUNT_IN_TEXT.finditer(text or ""):
        if match.group(1):
            number = Decimal(match.group(1).replace(",", "")) * 10000
        elif match.group(2):
            parsed = _cn_int(match.group(2))
            if parsed < 0:
                continue
            number = Decimal(parsed) * 10000
        elif match.group(3):
            number = Decimal(match.group(3).replace(",", ""))
        else:
            parsed = _cn_int(match.group(4))
            if parsed < 0:
                continue
            number = Decimal(parsed)
        found.append(number.quantize(Decimal("0.01")))
    return found


def _amount(value):
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value).replace(",", "")).quantize(Decimal("0.01"))
    except Exception:
        return None


def _items(raw: str):
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    suggestions = parsed.get("suggestions") if isinstance(parsed, dict) else None
    if not isinstance(suggestions, list):
        return None
    return [item for item in suggestions if isinstance(item, dict)]
