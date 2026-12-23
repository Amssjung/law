"""同一长卷的整卷、分批与争用实验。"""
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from queue import PriorityQueue
from time import perf_counter

from .corpus import snapshot
from .local import MODEL, OPTIONS, api, generate
from .model import emit

TASK = "逐页找出云舟实际送达日或末笔款项到账与否的记录。忽略模板。返回全部对应页标识，逐字复制标识，没找到返回空数组。"
SCHEMA = {"type": "object", "required": ["ids"], "properties": {
    "ids": {"type": "array", "items": {"type": "string"}}}, "additionalProperties": False}
EXPECTED = {"A01-v1", "B01-v1", "A17-v1", "B50-v1"}


def extract(batch):
    try:
        result, stats = generate(TASK + json.dumps(batch, ensure_ascii=False) + TASK, SCHEMA)
        ids = result["ids"]
        if not isinstance(ids, list) or not all(isinstance(k, str) for k in ids):
            raise ValueError
        return set(ids) & batch.keys(), len(set(ids) - batch.keys()), stats
    except (OSError, TypeError, ValueError, KeyError) as exc:
        return set(), 0, {"error": type(exc).__name__}


def measure(pages, size, mode):
    start = perf_counter()
    found, invalid, stats = set(), 0, []
    for pos in range(0, len(pages), size):
        batch = {k: pages[k] for k in list(pages)[pos:pos + size]}
        hits, unknown, timing = extract(batch)
        found.update(hits)
        invalid += unknown
        stats.append(timing)
    emit(mode=mode, batch=size, required=sorted(EXPECTED), hits=sorted(found & EXPECTED),
         extra=len(found - EXPECTED), missing=sorted(EXPECTED - found), invalid=invalid,
         calls=stats, ms=round(1000 * (perf_counter() - start), 2))


def build_index(stop, ready, pages):
    count = 0
    while not stop.is_set():
        postings = {}
        for key, text in pages.items():
            for word in re.findall("..", text):
                postings.setdefault(word, set()).add(key)
        count += 1
        ready.set()
    return count


def schedule(pages, load):
    stop, ready = threading.Event(), threading.Event()
    jobs = PriorityQueue()
    small = {k: pages[k] for k in sorted(EXPECTED)}
    with ThreadPoolExecutor(max_workers=2) as pool:
        worker = pool.submit(build_index, stop, ready, pages) if load else None
        try:
            if worker and not ready.wait(5):
                raise TimeoutError
            queued = perf_counter()
            for job in [(2, "background"), (2, "cancelled"), (1, "interactive")]:
                jobs.put(job)
            order = []
            while not jobs.empty():
                _, name = jobs.get()
                if name == "cancelled":
                    continue
                wait = round(1000 * (perf_counter() - queued), 2)
                hits, extra, timing = extract(small)
                order.append(dict(job=name, wait_ms=wait, exact=hits == EXPECTED and extra == 0, **timing))
        finally:
            stop.set()
        emit(mode="queue", indexing=load, cycles=worker.result() if worker else 0,
             cancelled_before_dispatch=1, runs=order)


def main():
    pages, gaps = snapshot()
    emit(read=len(pages), gaps=gaps, complete=not gaps, options=OPTIONS,
         already_loaded=any(m["name"] == MODEL for m in api("ps")["models"]))
    measure({k: pages[k] for k in sorted(EXPECTED)}, 4, "short")
    emit(loaded=[{k: m[k] for k in ("name", "digest", "size_vram", "context_length")}
                 for m in api("ps")["models"]])
    measure(pages, 100, "whole")
    measure(pages, 20, "batches")
    for _ in range(3):
        for load in (False, True):
            schedule(pages, load)


if __name__ == "__main__":
    main()
