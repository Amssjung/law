"""V02，固定 K=3，规则重排只看混合前十，结构化路径读取全部可读页。"""
import json
import math
import re
from time import perf_counter

from .corpus import snapshot
from .local import VECTOR, api
from .model import emit

QUERIES = ["云舟项目尾款付清", "云舟项目送达日", "青溪仓库收货数量", "车辆维修发票"]
# 每对第二项是反证或冲突，供汇总时评分。
GOLD = [("A17-v1", "B50-v1"), ("A01-v1", "B01-v1"), ("A30-v1", "B32-v1"), ()]
FIELDS = {
    "payment": r"尾款|到账|入账",
    "service": r"送达日",
    "quantity": r"收货数量|入库复点",
}
K = 3


def features(text):
    if "留空" in text:
        return []
    return [name for name, pattern in FIELDS.items() if re.search(pattern, text)]


def grams(text):
    return sorted(set(text[i:i + 2] for i in range(len(text) - 1)))


def embed(texts):
    result = api("embed", {"model": VECTOR, "input": texts, "truncate": False})
    vectors = result["embeddings"]
    if len(vectors) != len(texts) or any(not v or not all(map(math.isfinite, v)) for v in vectors):
        raise ValueError("invalid embeddings")
    return vectors


def rank(scores, cutoff=0):
    return sorted((k for k, v in scores.items() if v > cutoff), key=lambda k: (-scores[k], k))


def fuse(*lists):
    scores = {}
    for keys in lists:
        for pos, k in enumerate(keys, 1):
            scores[k] = scores.get(k, 0) + 1 / (60 + pos)
    return rank(scores)


def elapsed(start):
    return round(1000 * (perf_counter() - start), 4)


def main():
    pages, gaps = snapshot()
    start = perf_counter()
    words = {key: grams(text) for key, text in pages.items()}
    word_ms = elapsed(start)
    start = perf_counter()
    fields = {key: features(text) for key, text in pages.items()}
    field_ms = elapsed(start)
    start = perf_counter()
    vectors = {}
    for offset in range(0, len(pages), 16):
        keys = list(pages)[offset:offset + 16]
        vectors.update(zip(keys, embed([pages[k] for k in keys]), strict=True))
    vector_ms = elapsed(start)
    emit(model=next(m["digest"] for m in api("tags")["models"] if m["name"] == VECTOR),
         pages=len(pages), gaps=gaps, k=K, dimensions=len(next(iter(vectors.values()))),
         build_ms=[word_ms, vector_ms, field_ms],
         payload_bytes=[len(json.dumps(words, ensure_ascii=False).encode()),
                        sum(len(v) * 4 for v in vectors.values()),
                        len(json.dumps(fields).encode())])
    for i, query in enumerate(QUERIES):
        start = perf_counter()
        exact = [k for k, text in pages.items() if query in text]
        exact_ms = elapsed(start)
        start = perf_counter()
        tokens = set(grams(query))
        lexical = rank({k: len(tokens.intersection(ws)) for k, ws in words.items()})
        lexical_ms = elapsed(start)
        start = perf_counter()
        q, = embed(["Instruct: 检索与问题有关的正反证据\nQuery: " + query])
        dense = rank({k: math.sumprod(q, vec) for k, vec in vectors.items()}, .45)
        dense_ms = elapsed(start)
        start = perf_counter()
        mixed = fuse(lexical, dense)
        mixed_ms = round(elapsed(start) + dense_ms + lexical_ms, 4)
        start = perf_counter()
        reranked = sorted(mixed[:10], key=lambda k: "留空" in pages[k])
        rerank_ms = round(mixed_ms + elapsed(start), 4)
        start = perf_counter()
        target = set(features(query))
        structured = [k for k, attrs in fields.items()
                      if query[:2] in pages[k] and target.intersection(attrs)]
        structured_ms = elapsed(start)
        for method, keys, ms in (
            ("exact", exact, exact_ms), ("keyword", lexical, lexical_ms),
            ("dense", dense, dense_ms), ("rrf", mixed, mixed_ms),
            ("rerank", reranked, rerank_ms), ("structured", structured, structured_ms),
        ):
            top = keys[:K]
            emit(query=i + 1, method=method, ids=top, ms=ms, hits=len(set(top) & set(GOLD[i])),
                 extra=len(set(top) - set(GOLD[i])), counter=GOLD[i][-1] in top if GOLD[i] else None)


if __name__ == "__main__":
    main()
