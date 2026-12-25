"""主试验后追加的原句检查。只能将待审建议降为待核，不改变任何判断或异议。"""
import argparse
import json
import re
from collections import Counter
from dataclasses import replace
from pathlib import Path

from scripts.r14c import review
from scripts.r14f import recheck
from scripts.r14g import facts, handoff
from scripts.r14i import attribution
from scripts.r14j import collect, score

HOLD = "支持项与原句未逐一对应，待核"
POSITIVE = r"(?:已经|已)"
NEGATIVE = r"(?:尚未|仍未|还未|至今未|明确没有|没有|并未|未)"


def clause_matches(clause, part, allow_ellipsis):
    # 从待核目标构造完整短句，逐字比对，不采信程序报告里的动作或归属。
    actor, verb, obj = map(re.escape, (part.actor, part.verb, part.obj))
    mark = POSITIVE if part.done else NEGATIVE
    if re.fullmatch(obj + r"(?:也|亦)?" + mark + "由" + actor + verb, clause):
        return True
    subject = "(?:" + actor + ")?" if allow_ellipsis else actor
    action = "(?:" + mark + verb + "了?|" + verb + "了)" if part.done else mark + verb
    return bool(re.fullmatch(subject + action + obj, clause))


def anchored(quote, parts):
    if not parts:
        return True
    text = facts.REF.sub("", quote.strip().removesuffix("。"), count=1)
    pieces = re.split("[，,]", text) if re.search("[，,]", text) else facts.JOIN.split(text)
    if len(pieces) != len(parts) or not all(pieces):
        return False
    if len(parts) == 1:
        return clause_matches(text, parts[0], False)
    second = re.sub(r"^(?:也|亦|但|却|另)", "", pieces[1])
    for first, last in (parts, parts[::-1]):
        ellipsis = first.actor == last.actor and "由" not in pieces[0]
        if clause_matches(pieces[0], first, False) and clause_matches(second, last, ellipsis):
            return True
    return False


def checked_status(task, items, current):
    if not recheck.permitted(task, current):
        return None
    parts = attribution.split(task.claim)
    if (not parts or len(items) != 2 or any(len(item.evidence) != 2 for item in items)
            or tuple(item.claim for item in items) != tuple(p.text for p in parts)):
        return None
    status = handoff.status(items)
    for i, source in enumerate(task.frame.pages):
        cells = [item.evidence[i] for item in items]
        if any(cell.quote != source.text or cell.page != "AB"[i] for cell in cells):
            return None
        if status in (handoff.FULL, handoff.LINK):
            support = tuple(part for part, cell in zip(parts, cells, strict=True) if cell.reported == "支持")
            if not anchored(source.text, support):
                status = HOLD
    return status if recheck.permitted(task, current) else None


def probe(result, truth):
    """重放主试验的同一批单位置故障，区分整句误报与附带来源指错。"""
    counts = Counter()
    if result is None:
        return counts
    task = result.task

    def current():
        return task, review.Access(True, True)

    status = checked_status(task, result.items, current)
    counts.update(original=result.status == handoff.FULL, retained=status == handoff.FULL,
                  unexpected=status != result.status and status != HOLD)
    for j, item in enumerate(result.items):
        for i, cell in enumerate(item.evidence):
            if cell.checked is None:
                continue
            for value in (("支持", "反驳") if cell.checked == "不足" else ("不足",)):
                evidence = list(item.evidence)
                evidence[i] = replace(cell, checked=value, counter="反驳" in (value, cell.reported))
                items = list(result.items)
                items[j] = replace(item, evidence=tuple(evidence))
                counts["injected"] += 1
                if (value == truth[i][j + 1] or value != cell.reported
                        or handoff.status(items) not in (handoff.FULL, handoff.LINK)):
                    continue
                after = checked_status(task, items, current)
                target = tuple(t[0] for t in truth)
                counts.update(wrong=1, wrong_whole=result.prediction != target,
                              wrong_reference=result.prediction == target, blocked=after == HOLD,
                              remaining=after in (handoff.FULL, handoff.LINK))
    return counts


def report(folder):
    groups, hashes = score.inputs(folder)
    marks = score.gold()
    stats = {}
    for name, group in groups.items():
        totals = Counter()
        for p, selected, results, calls, rows in group.values():
            totals.update(probe(results["separate"], tuple(marks[p.claim][t] for t in p.texts)))
        stats[name] = totals
    return dict(manifest=collect.verify(folder), hashes=hashes, models=stats,
                source=collect.exp.digest(Path(__file__).read_text(encoding="utf-8")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    print(json.dumps(report(args.folder), ensure_ascii=False))
