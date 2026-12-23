"""在测试配置下复用生产分段、网关和排序，每个问题重新对整卷生成临时向量。"""
import json
import os
from time import perf_counter

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings_test")
django.setup()

from django.conf import settings
from django.test import override_settings

from apps.practice import model_gateway as gateway, ranking
from apps.practice.retrieval import MODES, QUERY_PREFIX
from scripts.ai0.corpus import snapshot
from scripts.ai0.retrieval import GOLD, K, QUERIES


def measure(label, pages, queries, answers):
    sources = [ranking.Source(i, 1, i, key, text) for i, (key, text) in enumerate(pages.items(), 1)]
    chunks = list(ranking.windows(sources))
    counts = {mode: [0, 0, 0, 0, 0] for mode in MODES}
    for i, (query, gold) in enumerate(zip(queries, answers, strict=True)):
        start = perf_counter()
        vectors = gateway.embed([QUERY_PREFIX + query, *(c[2] for c in chunks)], lambda: None)
        if not vectors:
            raise RuntimeError("本地向量未完成，不能以文字排序冒充真实模型")
        build = perf_counter() - start
        for mode in MODES:
            dense = mode in ("hybrid", "vector")
            start = perf_counter()
            hits = ranking.rank(query, chunks, mode, vectors if dense else None, K)
            elapsed = perf_counter() - start + (build if dense else 0)
            names = [row["name"] for row in hits]
            for row in hits:
                assert pages[row["name"]][row["offset"]:].startswith(row["quote"])
            values = (len(set(names) & set(gold)), int(bool(gold) and gold[1] in names),
                      len(set(names) - set(gold)), int(not gold and bool(names)), 1000 * elapsed)
            counts[mode] = [a + b for a, b in zip(counts[mode], values, strict=True)]
            print(json.dumps(dict(group=label, q=i+1, mode=mode, hits=names, ms=round(values[-1], 2))))
    for mode, (hits, opposite, extras, false_positive, total) in counts.items():
        print(label, mode, "gold", hits, "opposite", opposite, "extra", extras, "empty_query_fp", false_positive,
              "mean_ms", round(total / len(queries), 2))
    if label == "V02" and (counts["hybrid"][:2] != [6, 3] or counts["hybrid"][3]):
        raise AssertionError("开发卷正反证据或无关问题未通过")


if __name__ == "__main__":
    if settings.APP_ENV != "test" or settings.DATABASES["default"]["NAME"] != "law_eval":
        raise SystemExit("仅允许独立测试配置")
    with override_settings(MODEL_BACKEND="ollama", OLLAMA_BASE_URL="http://127.0.0.1:11434"):
        measure("V02", snapshot()[0], QUERIES, GOLD)
        measure("extra", {
            "C1": "星河授权代理人签署供货合同。", "C2": "星河通知已经撤销委托权限。",
            "C3": "南屿设备验收合格。", "C4": "南屿出厂复检，质量不合格。",
            "C5": "星河授权办理流程，空白模板。", "C6": "西岭设备验收合格。",
        }, ["星河授权", "南屿设备验收", "租赁押金"], [("C1", "C2"), ("C3", "C4"), ()])
