"""可在没有 Ollama、框架和数据库时执行的反例检查。"""
import unittest
from unittest.mock import patch

from .corpus import snapshot
from .model import ask, validate
from .questions import CASES
from .retrieval import features, fuse
from .score import GOLD, grade
from .workflow import deliver, join, runner


class LabTests(unittest.TestCase):
    def test_manifest(self):
        pages, gaps = snapshot()
        self.assertEqual(len(pages), 97)
        self.assertEqual(gaps, {"A08-v1": "parse_failed", "A09-v1": "scan"})
        self.assertNotIn("A25-v1", pages | gaps)
        self.assertNotEqual(pages["A01-v1"], pages["B01-v1"])
        self.assertIn("并未入账", pages["B50-v1"])
        updated, _ = snapshot(2)
        self.assertNotIn("B50-v1", updated)
        self.assertNotIn("并未入账", updated["B50-v2"])

    def test_disputes_and_replay(self):
        with self.assertRaises(ValueError):
            join({"dates": ["A01-v1"]})
        run = runner("native")
        for version in (1, 2):
            state = run({"version": version, "gaps": list(snapshot(version)[1])})
            seen = set()
            self.assertEqual(deliver(state, version, False, seen), "reject")
            self.assertEqual(deliver(state, version + 1, True, seen), "reject")
            self.assertIn("service_date", state["unresolved"])
            if version == 1:
                self.assertEqual(deliver(state, 1, True, seen), "blocked")
                self.assertEqual(deliver({**state, "stage": "review"}, 1, True, seen), "reject")
            else:
                for changed in ({"payment": ["B50-v1"]}, {"gaps": []}, {"unresolved": []},
                                {"dates": ["A01-v1"]}):
                    self.assertEqual(deliver({**state, **changed}, 2, True, seen), "reject")
                self.assertEqual(deliver(state, 2, True, seen), "partial")
                self.assertEqual(deliver(state, 2, True, seen), "duplicate")

    def test_grade_is_independent_of_syntax(self):
        self.assertEqual(len(GOLD), len(CASES))
        self.assertEqual(len(set(CASES)), 30)
        text = CASES[0][2]
        wrong = validate({"label": "反驳", "A": text, "B": ""}, {"A": text})
        self.assertTrue(wrong["valid"])
        self.assertEqual(grade(0, wrong), "错误断言")
        forged = validate({"label": "支持", "A": "未出现的原句", "B": ""}, {"A": text})
        self.assertFalse(forged["valid"])
        self.assertEqual(grade(0, forged), "引文不符")

    def test_timeout_is_not_a_successful_refusal(self):
        with patch("scripts.ai0.model.generate", side_effect=TimeoutError):
            self.assertEqual(grade(15, ask(CASES[15])), "TimeoutError")

    def test_unmatched_and_counterevidence(self):
        self.assertEqual(fuse([], []), [])
        self.assertEqual(features("车辆维修发票"), [])
        self.assertEqual(features(snapshot()[0]["B50-v1"]), ["payment"])
        self.assertEqual(fuse(["a", "b"], ["b", "c"])[0], "b")
