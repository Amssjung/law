"""整句方向和子项完整性分别打分，关联提示另计。"""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from statistics import median

from scripts.r14 import read, score as paired
from scripts.r14d.score import directions
from scripts.r14e import score as historical
from scripts.r14g import collect, facts, handoff


def inputs(folder):
    seal = collect.verify(folder)
    groups, hashes = defaultdict(dict), {}
    paths = [folder / f"block-{i}.jsonl" for i in range(len(collect.exp.BLOCKS))]
    if set(folder.glob("*.jsonl")) != set(paths):
        raise ValueError("分块不全或重复")
    for index, path in enumerate(paths):
        model, half = collect.exp.BLOCKS[index]
        raw = path.read_bytes()
        hashes[path.name] = sha256(raw).hexdigest()
        rows = [json.loads(line, object_pairs_hook=collect.runner.unique_pairs) for line in raw.decode().splitlines()]
        header = dict(manifest=seal, block=index, model=model)
        if (len(rows) != collect.SIZE + 2 or json.dumps(rows[0], sort_keys=True) != json.dumps(header, sort_keys=True)
                or json.dumps(rows[-1]) != '{"complete": true}'):
            raise ValueError("分块标记、条数或版本不符")
        for (p, fields, _), row in zip(collect.plan(half), rows[1:-1], strict=True):
            read.validate(row, fields, False)
            trial, answers = groups[model].setdefault(p.identity, (p, {}))
            if trial != p or fields["role"] in answers:
                raise ValueError("案组或角色重复")
            answers[fields["role"]] = row
    expected = {p.identity for half in collect.trials() for p in half}
    if (set(groups) != set(collect.exp.WEIGHTS) or any(set(g) != expected for g in groups.values())
            or any(set(a) != set(collect.ROLES) for g in groups.values() for _, a in g.values())):
        raise ValueError("模型、题次或回答不完整")
    return groups, hashes


def gold():
    """预标子项、整句及反证所属项均来自文件，不从解析或组合函数推算。"""
    marks = {}
    for line in collect.DATA.read_text(encoding="utf-8").splitlines()[1:]:
        _, claim, first, second, full, no, denied, left, right, other, _ = line.split("|")
        if denied not in ("1", "2"):
            raise ValueError("反证项预标错误")
        marks[claim] = ((first, second), {
            full: ("支持", "支持", "支持"),
            no: ("反驳", "反驳", "支持") if denied == "1" else ("反驳", "支持", "反驳"),
            left: ("不足", "支持", "不足"), right: ("不足", "不足", "支持"),
            other: ("不足", "不足", "不足")})
    return marks


def metrics(guess, expected):
    total = Counter(exact=int(guess == expected), failed=int(guess is None))
    for i, label in enumerate(expected):
        value = guess[i] if guess else None
        total.update(false_support=value == "支持" and label != "支持",
                     miss=label == "反驳" and value != label, false=label != "反驳" and value == "反驳")
    return total


def evaluate(p, rows, model, marks):
    task = collect.task_for(p, model)
    parts = facts.split(p.claim)
    expected, labels = marks[p.claim]
    if tuple(part.text for part in parts) != expected:
        raise ValueError("子项与独立预标不一致")
    truth = tuple(labels[t.split("】")[-1]] for t in p.texts)
    whole, left, right = zip(*truth, strict=True)
    base, a, b = (directions(rows[role]) for role in collect.ROLES)
    receipts = (handoff.Receipt(task, "left", a, parts[0].text), handoff.Receipt(task, "right", b, parts[1].text))
    report = handoff.prepare(task, receipts, lambda: (task, collect.review.Access(True, True)))
    split = None
    if a is not None and b is not None:
        if report is None:
            raise ValueError("有效分项未通过交接")
        split = tuple(facts.whole(pair) for pair in zip(a, b, strict=True))
    status = report.status if report else "未完成"
    exact = a == left and b == right
    counts = Counter(n=1, all_parts=int(exact), hidden=int(split == whole and not exact),
                     false_full=int(status == handoff.FULL and p.kind != "full"),
                     false_link=int(status == handoff.LINK and p.kind != "same"),
                     proposed=int(status in (handoff.LINK, handoff.FULL)),
                     wrong_proposal=int(status in (handoff.LINK, handoff.FULL) and not exact))
    for i, page in enumerate(task.frame.pages):
        checked = facts.check(parts, page.text).directions
        counts.update(covered=None not in checked, wrong_rule=None not in checked and checked != truth[i][1:])
        for j in (0, 1):
            counter = truth[i][1 + j] == "反驳"
            alert = bool(report and report.items[j].evidence[i].counter)
            counts.update(counter=counter, alert_miss=counter and not alert, alert_false=not counter and alert)
    return dict(key=p.key, swap=p.swap, family=p.family, group=p.group, kind=p.kind, truth=truth, status=status,
                report=asdict(report) if report else None, counts=counts, whole=base, split=split,
                direct=metrics(base, whole), combined=metrics(split, whole))


def summarize(group, model, marks):
    totals, categories, by_kind, statuses = Counter(), defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    data, sample, timing = {}, {}, defaultdict(list)
    for key, (p, rows) in group.items():
        item = data[key] = evaluate(p, rows, model, marks)
        sample[key] = p, None, None
        counts = item["counts"].copy()
        for name in ("direct", "combined"):
            counts.update({name + "_" + k: v for k, v in item[name].items()})
        for name, roles in (("direct", ("whole",)), ("combined", ("left", "right"))):
            counts[name + "_calls"] += len(roles)
            for field in ("ms", "tokens"):
                if all(field in rows[r] for r in roles):
                    timing[name + "_" + field].append(sum(rows[r][field] for r in roles))
        totals.update(counts)
        categories[p.group].update(counts)
        by_kind[p.kind].update(counts)
        statuses[p.kind][item["status"]] += 1
    for (key, swap), item in data.items():
        if not swap:
            for name in ("whole", "split"):
                a, b = item[name], data[key, 1][name]
                if a is not None and b is not None:
                    totals[name + "_pairs"] += 1
                    totals[name + "_changed"] += a != b[::-1]
    before, after = ({key: v[mode] for key, v in data.items()} for mode in ("direct", "combined"))
    delta = paired.difference(sample, before, after, "exact", paired.resamples(sample))
    qualifies = (totals["combined_exact"] > totals["direct_exact"]
                 and totals["combined_false_support"] <= totals["direct_false_support"]
                 and totals["combined_miss"] <= totals["direct_miss"])
    return dict(totals=totals, categories=categories, by_kind=by_kind, statuses=statuses, delta=delta,
                qualifies=qualifies, medians={k: round(median(v), 2) for k, v in timing.items()},
                details=list(data.values()))


def history():
    labels = historical.gold()
    entries = sorted({(p.claim, t) for part in collect.prior.prior.trials() for p in part
                      if p.group == "并列" for t in p.texts})
    result = []
    for claim, quote in entries:
        page = facts.check(facts.split(claim), quote)
        result.append(dict(claim=claim, page=asdict(page), whole=facts.whole(page.directions), expected=labels[quote]))
    return result


def report(folder):
    groups, hashes = inputs(folder)
    marks = gold()
    models = {model: summarize(group, model, marks) for model, group in groups.items()}
    return dict(manifest=collect.verify(folder), hashes=hashes, history=history(), models=models,
                expand=all(item["qualifies"] for item in models.values()),
                scoring_files={p.name: collect.exp.digest(p.read_text(encoding="utf-8"))
                               for p in (Path(__file__), Path(handoff.__file__))})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = report(args.folder)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
    for model, summary in result["models"].items():
        print(model, json.dumps({k: v for k, v in summary.items() if k != "details"}, ensure_ascii=False))
    print("expand", result["expand"])
