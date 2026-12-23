"""复用 AI-0 虚构卷宗，检查逐页线索和原文偏移。无需数据库、模型或网络。"""
import json
from time import perf_counter

from apps.practice.reading_rules import scan
from scripts.ai0.corpus import snapshot


def measure(version):
    pages, gaps = snapshot(version)
    rows = [dict(material_id=k[0], version=int(k[-1]), page=int(k[1:3]), text=pages.get(k, ""),
                 reason=gaps.get(k, "")) for k in sorted(pages.keys() | gaps.keys())]
    start = perf_counter()
    report = scan(rows, ())
    elapsed = (perf_counter() - start) * 1000
    names = []
    for row in report["excerpts"]:
        key = f"{row['material_id']}{row['page']:02}-v{row['version']}"
        assert pages[key][row["offset"]:].startswith(row["quote"])
        names.append(key)
    pairs = {d["kind"]: [names[v["index"]] for v in d["variants"]] for d in report["differences"]}
    expected = {"送达日期": ["A01-v1", "B01-v1"], "收货数量": ["A30-v1", "B32-v1"]}
    if version == 1:
        expected["付款表述"] = ["A17-v1", "B50-v1"]
    print(json.dumps(dict(version=version, visible=len(rows), scanned=sum(not r["reason"] for r in rows),
                          gaps=len(gaps), pairs=pairs, citations=len(names), ms=round(elapsed, 2)),
                     ensure_ascii=False))
    assert pairs == expected and len(names) == 6
    assert "A25-v1" not in names and f"B50-v{version}" in names


def large_volume():
    rows = [dict(material_id=1, version=1, page=i + 1, text="普通归档说明。" * 60, reason="") for i in range(5000)]
    rows[0]["text"] += "景原项目已付清。"
    rows[-1]["text"] += "景原项目并未到账。"
    start = perf_counter()
    report = scan(rows, ())
    elapsed = (perf_counter() - start) * 1000
    assert len(report["differences"]) == 1
    assert [r["page"] for r in report["excerpts"]] == [1, 5000]
    print("synthetic_pages=5000 first_last_pair=1 scan_ms=", round(elapsed, 2))


if __name__ == "__main__":
    measure(1)
    measure(2)
    large_volume()
