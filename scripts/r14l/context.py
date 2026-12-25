"""逐项核对完整段落。保留受限和相反的记载，不能只取有利的一句。"""
import re
from dataclasses import dataclass

from scripts.r14g import facts
from scripts.r14i import attribution
from scripts.r14k import source

DIRECT, AMENDED, LIMITED = "直接记载", "更正记载", "受限记载"
REVIEW, CONFLICT = "范围待核", "同项待核"
CUT = re.compile(r"([，,。；;]|" + facts.JOIN.pattern + ")")


@dataclass(frozen=True)
class Clause:
    start: int
    end: int
    kind: str
    note: str
    affected: tuple[int, ...]
    action: source.Span | None = None


@dataclass(frozen=True)
class Finding:
    direction: str
    clauses: tuple[int, ...]
    counter: bool


@dataclass(frozen=True)
class Page:
    quote: str
    clauses: tuple[Clause, ...]
    findings: tuple[Finding, Finding]
    problem: str = ""

    def supports(self, indices):
        return bool(indices) and not self.problem and all(
            type(i) is int and i in (0, 1) and self.findings[i].direction == "支持" for i in indices)

    @property
    def counter(self):
        return any(f.counter for f in self.findings)


def limited(raw, part, parent):
    """只接受耗尽分句的受限表述。对另一件事的限定不能证明其已做或未做。"""
    who, action = part.actor, part.verb + part.obj
    if re.fullmatch(r"(?:未见|未找到|尚未查到|未查到)(?:" + who + r")?" + action + r"的(?:记录|凭证)", raw):
        # 无主语的缺证语句只说明所指事项不明，不据此恢复任何履行状态。
        return "缺记录"
    mark = source.MARK
    subject = rf"(?:{who})?" if parent and parent.actor == who and not parent.passive else who
    if re.fullmatch(rf"(?:据说|听说|据称){who}{mark}{action}|{who}(?:称|自称|表示|否认){mark}{action}", raw):
        return "转述或否认"
    if re.fullmatch(rf"{subject}(?:计划|准备|打算){action}", raw):
        return "计划"
    if re.fullmatch(rf"{subject}(?:若|如果)(?:获批准|审批通过|验收通过|审核通过)才{action}", raw):
        return "附条件"
    if raw in (who + "是否" + action + "尚不明确", who + "是否" + action + "尚不清楚",
               part.obj + "由" + who + part.verb):
        return "未明示状态"
    return None


def classify(raw, start, sep, previous, parts):
    parent = previous if sep not in ("。", "；", ";") else None
    prefix = "更正为" if raw.startswith("更正为") else ""
    if re.search(r"更正|修正|改为|有误|误录|作废|撤销|不实|前述|上述|以上|存疑|失实|推翻", raw[len(prefix):]):
        return None
    if not prefix:
        limits = [(i, limited(raw, part, parent)) for i, part in enumerate(parts)]
        hits = [(i, note) for i, note in limits if note]
        if hits:
            return Clause(start, start + len(raw), LIMITED, hits[0][1], tuple(i for i, _ in hits))
    action = source.parse_clause(raw[len(prefix):], start + len(prefix), sep, None if prefix else parent)
    if not action:
        return None
    matches, uncertain = [], []
    for i, part in enumerate(parts):
        if action.verb != part.verb:
            continue
        if action.obj != part.obj:
            if action.obj in part.obj or part.obj in action.obj:
                uncertain.append(i)
        elif action.actor == part.actor:
            matches.append(i)
        elif not attribution.distinct(action.actor, part.actor):
            uncertain.append(i)
    if prefix and (len(matches) != 1 or uncertain):
        return None
    if uncertain:
        if matches:
            return None
        return Clause(start, start + len(raw), LIMITED, "主体或对象范围不清", tuple(uncertain), action)
    return Clause(start, start + len(raw), AMENDED if prefix else DIRECT, prefix or DIRECT, tuple(matches), action)


def finding(clauses, part, index, problem):
    related = tuple(i for i, c in enumerate(clauses) if index in c.affected)
    explicit = [clauses[i] for i in related if clauses[i].kind != LIMITED]
    counter = any(c.action.done != part.done for c in explicit)
    if problem:
        direction = REVIEW
    elif not explicit:
        direction = "不足"
    elif len(related) > 1 or explicit[0].kind == AMENDED:
        direction = CONFLICT
    else:
        direction = "反驳" if counter else "支持"
    return Finding(direction, related, counter)


def locate(quote, parts):
    if not isinstance(quote, str) or not parts or len(parts) != 2:
        return None
    ref = facts.REF.match(quote)
    offset = ref.end() if ref else 0
    problem, clauses = "", []
    if not 0 < len(quote) <= 100 or quote != quote.strip():
        problem = "原文空白或超限"
    else:
        tokens = CUT.split(quote[offset:].removesuffix("。"))
        if len(tokens) > 9 or not all(tokens):
            problem = "原文结构超出范围"
        else:
            for i in range(0, len(tokens), 2):
                sep = tokens[i - 1] if i else ""
                offset += len(sep)
                # 受限内容的作用域可能延伸到后续并列项。没有明确句号时不局部放行。
                previous = clauses[-1] if clauses else None
                if previous and previous.kind != DIRECT and sep != "。":
                    problem = "前置限定或更正范围不清"
                    break
                clause = classify(tokens[i], offset, sep, previous.action if previous else None, parts)
                if not clause:
                    problem = "有未解释的内容，需通读原段"
                    break
                if clause.kind == AMENDED and sum(
                        c.kind == DIRECT and c.affected == clause.affected for c in clauses) != 1:
                    problem = "更正没有唯一对应的原事项"
                    break
                clauses.append(clause)
                offset = clause.end
    findings = tuple(finding(clauses, part, i, problem) for i, part in enumerate(parts))
    return Page(quote, tuple(clauses), findings, problem)
