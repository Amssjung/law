"""检查本轮日志的完整性和评分分母，得分高低不决定实验记录是否合格。"""
import json
from pathlib import Path

from .corpus import snapshot
from .questions import CASES
from .retrieval import GOLD as SOURCES
from .score import grade


def check(condition, name):
    if not condition:
        raise ValueError(name)


def verify(root):
    def read(name):
        return [json.loads(line) for line in (root / name).read_text(encoding="utf-8-sig").splitlines()]

    meta, *rows, result = read("model.jsonl")
    expected = {(n, i + 1) for n in (1, 2, 3) for i in range(len(CASES))}
    check(len(expected) == len(rows) == result["planned"] == 90, "denominator")
    check({(row["run"], row["case"]) for row in rows} == expected, "missing or duplicate row")
    correct = sum(grade(row["case"] - 1, row) == "通过" for row in rows)
    check(correct == result["raw_correct"] == result["validated_correct"], "grade")
    check(sum(r["valid"] for r in rows) - correct == result["accepted_wrong"], "unsafe answers")
    manifest, short, loaded, whole, batches, *queue = read("longrun.jsonl")
    pages, gaps = snapshot()
    check(manifest["gaps"] == gaps and manifest["read"] == len(pages) and not manifest["complete"], "gaps")
    check(any(m["digest"] == meta["model"] for m in loaded["loaded"]), "model mismatch")
    check([x["mode"] for x in (short, whole, batches)] == ["short", "whole", "batches"], "modes")
    check(len(queue) == 6 and sum(x["indexing"] for x in queue) == 3, "load conditions")
    check(all([r["job"] for r in x["runs"]] == ["interactive", "background"] for x in queue), "order")
    index, *queries = read("retrieval.jsonl")
    check(index["pages"] == len(pages) and index["gaps"] == gaps, "index snapshot")
    methods = {"exact", "keyword", "dense", "rrf", "rerank", "structured"}
    check(len(queries) == len(methods) * len(SOURCES), "retrieval rows")
    for method in sorted(methods):
        group = [q for q in queries if q["method"] == method]
        check([q["query"] for q in group] == list(range(1, 5)), "queries")
        for row, gold in zip(group, SOURCES, strict=True):
            ids = set(row["ids"])
            check(ids <= pages.keys() and len(ids) == len(row["ids"]) <= index["k"], "scope")
            check(row["hits"] == len(ids.intersection(gold)), "retrieval grade")
        print(method, "hits", sum(q["hits"] for q in group), "counter",
              sum(bool(q["counter"]) for q in group), "extra", sum(q["extra"] for q in group))
    flows = read("workflow.log")
    check(len(flows) == 6, "workflow count")
    for kind in ("native", "langgraph", "pydantic_ai"):
        first, second = [row for row in flows if row["kind"] == kind]
        check(first["checkpoint"] == {"version": 1, "stage": "waiting"}, "waiting")
        check(second["checkpoint"] == {"version": 2, "stage": "review"}, "resume")
        check(first["disputes"] == 2 and second["disputes"] == 1, "unresolved")
        check(second["policy"] == ["blocked", "reject", "reject", "reject", "partial", "duplicate"], "policy")
    print("Evidence complete. Correct", correct, "/", len(rows), "wrong but accepted", result["accepted_wrong"])


if __name__ == "__main__":
    verify(Path("logs/ai/ai-0"))
