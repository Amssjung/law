"""同一批原始回答对比原有提示与跨段核对。角色先按案登记，不从模型提取。"""
import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from scripts.r14 import collect as runner, experiment as exp
from scripts.r14c import review
from scripts.r14d.score import directions
from scripts.r14g import handoff
from scripts.r14g.collect import Trial
from scripts.r14i import attribution
from scripts.r14l import collect as previous
from scripts.r14m import review as local, timeline as tl

DATA = Path(__file__).with_name("examples.txt")
EXPECTED = "46b47ca1d6bf6e80771d7ee34b5adbc53975fd6aad01bd13d6ab977c2bbff341"
SOURCES = (*previous.SOURCES, "scripts/r14m/examples.txt", "scripts/r14m/protocol.md",
           "scripts/r14m/timeline.py", "scripts/r14m/review.py", "scripts/r14m/collect.py")


@dataclass(frozen=True)
class Example(Trial):
    reference: str
    parties: tuple[tl.Party, ...]


def trials():
    text = DATA.read_text(encoding="utf-8").rstrip()
    if exp.digest(text) != EXPECTED:
        raise ValueError("预标案组摘要变化")
    used = {p.claim for mod in (previous, previous.previous, previous.previous.previous)
            for half in mod.trials() for p in half}
    halves, counts = [[], []], Counter()
    for family, line in enumerate(text.splitlines()[1:], 1):
        ref, a, x, b, y, claim, first, opposite, missing, other, index = line.split("|")
        parts = attribution.split(claim)
        if not parts or claim in used or not all((a, x, b, y, first, opposite, missing, other)) or index not in ("1", "2"):
            raise ValueError(f"第 {family} 组数据异常")
        used.add(claim)
        parties = tl.Party("1", a, "甲方", (x,)), tl.Party("2", b, "乙方", (y,))
        group = "".join("肯" if part.done else "否" for part in parts)
        half = counts[group] % 2
        counts[group] += 1
        ref = f"【{ref}】"
        base = ref + "2026年5月12日，" + first + "。"
        late = ref + "2026年5月18日，"
        correction = "更正为" + opposite + "。"
        actor = next((s for s in sorted((a, b, x, y, "甲方", "乙方"), key=len, reverse=True)
                      if opposite.startswith(s)), None)
        if not actor:
            raise ValueError("相反表述缺主体")
        ambiguous = "经办人" + opposite[len(actor):]
        # 八种组合只决定出题和离线评分。核对函数只收到被冻结的案件范围与原文。
        pairs = (("control", ref + first + "。", ref + other + "。"),
                 ("amend", base, late + correction),
                 ("inverted", base, ref + "2026年5月8日，" + correction),
                 ("history", base, late + opposite + "。"),
                 ("separate", base, "【订单ZZ-99】2026年5月18日，" + correction),
                 ("withdraw", base, late + "撤回本编号全部记录。"),
                 ("missing", base, late + "未查到" + missing + "的凭证。"),
                 ("unclear", base, late + "更正为" + ambiguous + "。"))
        for i, (kind, left, right) in enumerate(pairs):
            key = exp.digest("|".join((claim, left, right)))[:16]
            for swap in (0, 1):
                texts = (left, right) if (family + i + swap) % 2 else (right, left)
                halves[half].append(Example(family, group, claim, texts, key, swap, kind, ref, parties))
    if (len(counts) != 3 or set(counts.values()) != {4}
            or len({p.identity for h in halves for p in h}) != 192):
        raise ValueError("案组不完整")
    return [sorted(h, key=lambda p: exp.digest(str(p.identity))) for h in halves]


def task_for(p, model):
    case = f"r14m/{p.family}"
    frame = review.Frame(case, p.key, tuple(review.Page(case, p.key, text) for text in p.texts))
    scope = tl.Scope(case, p.key, p.claim, p.reference, p.parties)
    return tl.Task(frame, p.claim, f"{p.key}/{p.swap}", model, scope)


def exercise(p, model, observe):
    task = task_for(p, model)
    rows = {}

    def current():
        return task, review.Access(True, True)

    def ask(role, claim, text):
        if role in rows or len(rows) >= 2:
            raise ValueError("重复请求或预算超限")
        fields = dict(key=p.key, swap=p.swap, role=role, method="pages", prompt_sha256=exp.digest(text))
        rows[role] = observe(fields, text)
        return handoff.Receipt(task, role, directions(rows[role]), claim)

    result = local.execute(task, current, ask, reverse_parts=bool(p.swap))
    if result is None and not any("error" in row for row in rows.values()):
        raise ValueError("回执或任务不符")
    return result, rows


def manifest():
    return dict(files={f: exp.digest((exp.ROOT / f).read_text(encoding="utf-8")) for f in SOURCES},
                blocks=list(map(list, exp.BLOCKS)), weights=exp.WEIGHTS, options=exp.local.OPTIONS,
                schema=runner.SCHEMAS["pages"], think=False, trials=384, max_per_strategy=2)


def verify(folder):
    data = json.loads((folder / "manifest.json").read_text(encoding="utf-8"), object_pairs_hook=runner.unique_pairs)
    if json.dumps(data, sort_keys=True) != json.dumps(manifest(), sort_keys=True):
        raise ValueError("冻结清单不符")
    return exp.digest(json.dumps(data, sort_keys=True))


def freeze(folder):
    for model in exp.WEIGHTS:
        runner.require_model(model)
    for half in trials():
        for p in half:
            exercise(p, exp.SMALL, lambda fields, text: dict(**fields, answer={"A": "不足", "B": "不足"}))
    folder.mkdir(exist_ok=False)
    with (folder / "manifest.json").open("x", encoding="utf-8") as out:
        json.dump(manifest(), out, ensure_ascii=False, indent=2)
    print("frozen", verify(folder), "384 trials")


def run(folder, index):
    seal = verify(folder)
    model, half = exp.BLOCKS[index]
    runner.require_model(model)
    with (folder / f"block-{index}.jsonl").open("x", encoding="utf-8") as out:
        def write(row):
            print(json.dumps(row, ensure_ascii=False), file=out, flush=True)

        def observe(fields, text):
            if runner.bench.identity(model) != exp.WEIGHTS[model]:
                raise RuntimeError("本机权重变化")
            row = dict(**fields, **runner.observe(model, text, "pages"))
            write(row)
            return row

        write(dict(manifest=seal, block=index, model=model))
        count = 0
        for i, p in enumerate(trials()[half], 1):
            _, rows = exercise(p, model, observe)
            count += len(rows)
            if i % 12 == 0:
                print("block", index, model, i, "/ 96 trials", count, "requests", flush=True)
        runner.require_model(model)
        verify(folder)
        write(dict(complete=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("action", choices=("freeze", "all", "0", "1", "2", "3"))
    args = parser.parse_args()
    if args.action == "freeze":
        freeze(args.folder)
    else:
        for index in range(len(exp.BLOCKS)) if args.action == "all" else (int(args.action),):
            run(args.folder, index)
