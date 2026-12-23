"""与 V13 同一组本机文字样本，同机另跑合成 OCR、向量和生成请求。"""
import json
import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter
from unittest import skipUnless

from django.conf import settings

from scripts.ai0.corpus import snapshot
from scripts.ai0.longrun import EXPECTED, extract
from scripts.ai0.retrieval import embed
from scripts.ai3.check_ocr import sample
from tests.e2e import ai12_desktop


@skipUnless(os.environ.get("LAW_AI14_LOAD") == "1", "需要显式启用本机争用复验")
class ConcurrentHearing(ai12_desktop.HearingSpeed):
    def test_visible_citation_latency_and_cleanup(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        pages = snapshot()[0]
        short = {key: pages[key] for key in sorted(EXPECTED)}
        scan = sample(6)
        stop = threading.Event()
        counts = {}
        peak = []

        def run_ocr():
            result = subprocess.run(
                [os.environ["LAW_OCR_PYTHON"], "-I", "apps/practice/ocr_local.py", "41"],
                input=scan, stdout=subprocess.PIPE, timeout=30, check=True,
            )
            if "780" not in json.loads(result.stdout)["41"]["text"]:
                raise ValueError("OCR 未完成")

        def run_generate():
            _, _, stats = extract(short)
            if "error" in stats:
                raise ValueError("本机生成请求未完成")

        def sample_gpu():
            value = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits", "-i", "0"],
                timeout=10,
            )
            peak.append(int(value))

        def repeat(name, action):
            times = []
            while not stop.is_set():
                start = perf_counter()
                action()
                times.append(perf_counter() - start)
                counts[name] = len(times)
                if name == "gpu":
                    stop.wait(0.5)
            return len(times), round(1000 * max(times), 2)

        actions = {"ocr": run_ocr, "generate": run_generate, "embed": lambda: embed(list(pages.values())[:16]),
                   "gpu": sample_gpu}
        with ThreadPoolExecutor(max_workers=len(actions)) as pool:
            jobs = {name: pool.submit(repeat, name, action) for name, action in actions.items()}
            try:
                deadline = perf_counter() + 60
                while len(counts) < len(actions):
                    for future in jobs.values():
                        if future.done():
                            future.result()
                    if perf_counter() >= deadline:
                        self.fail("后台预热未完成")
                    stop.wait(0.1)
                before = counts.copy()
                print("同机并行 OCR、本地向量和生成。以下单路指庭审窗口，检索本身不调用模型。")
                super().test_visible_citation_latency_and_cleanup()
                for name in actions:
                    self.assertGreater(counts[name], before[name])
            finally:
                stop.set()
            for name, future in jobs.items():
                calls, maximum = future.result()
                print(f"background={name} calls={calls} max_ms={maximum}")
            print(f"gpu_peak_mib={max(peak)}")
