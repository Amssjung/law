"""仅用原工程题做一轮较高推理预算的配对试验。只记结构化结果和计时。"""
import json
from collections import Counter
from statistics import median
from time import perf_counter

from scripts.ai0.local import MODEL, OPTIONS, api
from scripts.ai0.model import RULE, SCHEMA, emit, validate
from scripts.ai0.questions import CASES


def main():
    digest = next(m["digest"] for m in api("tags")["models"] if m["name"] == MODEL)
    options = {**OPTIONS, "num_predict": 2048}
    emit(model=digest, options=options, think=True)
    rows = []
    for i, (_, claim, *texts) in enumerate(CASES):
        pages = dict(zip("AB", texts))
        prompt = RULE + json.dumps([claim, pages], ensure_ascii=False)
        start = perf_counter()
        try:
            data = api("generate", dict(model=MODEL, prompt=prompt, options=options,
                                        format=SCHEMA, think=True, stream=False))
            if data.get("done_reason") != "stop":
                row = dict(error="incomplete", valid=False)
            else:
                row = validate(json.loads(data["response"]), pages)
            row.update(output=data.get("eval_count"), has_thinking=bool(data.get("thinking")))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            row = dict(error=type(exc).__name__, valid=False)
        row["ms"] = round(1000 * (perf_counter() - start), 2)
        rows.append(row)
        emit(case=i + 1, **row)
    from scripts.ai0.score import GOLD, grade

    if len(rows) != 30 or len(GOLD) != 30:
        raise ValueError("题数不符")
    outcomes = Counter(grade(i, row) for i, row in enumerate(rows))
    emit(summary="thinking", outcomes=outcomes, total=len(rows),
         labels=sum(row.get("label") == GOLD[i][0] for i, row in enumerate(rows)),
         accepted_wrong=sum(row["valid"] for row in rows) - outcomes["通过"],
         median_ms=median(row["ms"] for row in rows),
         failed=[i + 1 for i, row in enumerate(rows) if grade(i, row) != "通过"])


if __name__ == "__main__":
    main()
