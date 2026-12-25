"""只在独立测试库，用真实队列生成虚构轮次，测量个人复验列表的读放大。"""
from statistics import median
from time import perf_counter

from django.conf import settings
from django.db import connection
from django.test import TestCase, override_settings

from apps.practice.models import AnalysisStep
from tests.integration import test_ai9_memory


@override_settings(MODEL_BACKEND="fixture")
class History(TestCase):
    def measure(self, case, n):
        times, queries = [], []

        def count(execute, sql, params, many, context):
            queries[-1] += 1
            return execute(sql, params, many, context)

        for _ in range(3):
            queries.append(0)
            with connection.execute_wrapper(count):
                start = perf_counter()
                rows = case.request(local=True)
                times.append(round(1000 * (perf_counter() - start), 1))
            self.assertEqual([len(r["assessments"]) for r in rows], [n, n])
        print("rounds", n, "prompts", len(rows), "sql", queries, "elapsed_ms", times,
              "median_ms", median(times), flush=True)
        return {row["code"]: row for row in rows}

    def test_personal_history(self):
        self.assertEqual((settings.APP_ENV, settings.DATABASES["default"]["NAME"]), ("test", "test_law_eval"))
        case = test_ai9_memory.MemoryTests()
        case.client = self.client
        case.setUp()
        source = case.complete()
        base = dict(case.pref, scope="feedback", run=source["id"], revision=source["revision"])
        for code in ("acceptance", "date"):
            case.request(dict(base, code=code), local=True)
        rows = self.measure(case, 0)
        first = rows["acceptance"]
        pattern = ("repeated", "not_repeated", "not_repeated", "helped", "irrelevant", "", "", "")
        runs = []
        for n in range(1, 33):
            run = case.complete()
            runs.append(run)
            outcome = pattern[(n - 1) % len(pattern)]
            if outcome:
                case.request(dict(action="assess", id=first["id"], revision=first["revision"], run=run["id"],
                                  run_revision=run["revision"], outcome=outcome, outcome_revision=0), local=True)
            if n in (8, 16, 32):
                rows = self.measure(case, n)
                self.assertEqual(rows["acceptance"]["recurrence"], dict(
                    repeated=n // 8, not_repeated=n // 4, answered=n * 3 // 8,
                    helped=n // 8, irrelevant=n // 8, unrated=n * 3 // 8))
                self.assertEqual(rows["date"]["recurrence"]["unrated"], n)
        # 首个后续轮次的汇总不再可信，其他轮次仍独立有效。
        AnalysisStep.objects.filter(run_id=runs[0]["id"], name="summary").update(result={})
        rows = self.measure(case, 31)
        self.assertEqual(rows["acceptance"]["recurrence"]["repeated"], 3)
        self.assertEqual(rows["acceptance"]["recurrence"]["answered"], 11)
        for row in rows.values():
            case.action(row, "withdraw", local=True)
        self.assertFalse(any("recurrence" in r for r in case.request(local=True)))
        self.assertNotIn("reading", case.latest())
        print("32 rounds, 4/12 explicit before, 3/11 after invalidation, withdrawal verified", flush=True)
