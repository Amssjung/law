import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.r14b import collect, events, score


class EventTests(unittest.TestCase):
    def check(self, claim, a, b, answer=("支持", "反驳")):
        sources = (events.Source("本案", a), events.Source("本案", b))
        return events.review("本案", claim, sources, answer)

    def test_separate_cases_and_objects(self):
        s = events.Source("甲案", "木桥厂已移交样品")
        with self.assertRaises(ValueError):
            events.review("乙案", s.text, (s, s), ("支持", "支持"))
        with self.assertRaises(ValueError):
            events.review("", s.text, (s, s), ("支持", "不足"))
        a, b = self.check(s.text, "木桥厂已将样品移交", "木桥厂已移交样品袋")
        self.assertFalse(a.hold)
        self.assertTrue(b.hold)
        self.assertEqual(self.check("木桥厂已移交样品袋", "木桥厂已将样品移交", "木桥厂已移交样品袋",
                                    ("不足", "支持"))[0].direction, "不足")

    def test_object_before_action_and_negated_claim(self):
        a, b = self.check("九号库的铜管尚未出库", "九号库的钢管已出库", "九号库的铜管已出库")
        self.assertEqual((a.direction, b.direction), ("不足", "反驳"))
        self.assertEqual((a.hold, b.hold), (True, False))

    def test_process_is_neither_completion_nor_denial(self):
        for claim, text in (("签单已签署", "签单已送交签署"), ("决定已生效", "决定已签发"),
                            ("货物已验收合格", "货物已签收"), ("设备已入库", "设备已获入库许可"),
                            ("路某已经撤回报价", "路某已申请撤回报价")):
            with self.subTest(text=text):
                a, b = self.check(claim, text, text)
                self.assertTrue(a.hold and b.hold)
                self.assertEqual((a.direction, b.direction), ("不足", "不足"))

    def test_date_and_first_occurrence(self):
        claim = "通知 DU-75 于2026年4月9日首次送达"
        a, b = self.check(claim, "通知 DU-75 于2026年4月9日发出", "通知 DU-75 的首次送达日为2026年4月19日")
        self.assertEqual((a.direction, b.direction), ("不足", "反驳"))
        a, b = self.check(claim, "通知 DU-75 首次送达于2026-04-09", "通知 DU-57 首次送达于2026-04-09")
        self.assertEqual((a.direction, b.direction), ("支持", "不足"))
        a, b = self.check("信函于2026年4月9日送达", "信函于2026年4月10日送达", "信函于2026年2月31日送达")
        self.assertIsNone(a.direction)
        self.assertIsNone(b.direction)

    def test_missing_proof_and_omitted_counterevidence(self):
        a, b = self.check("路某已经撤回报价", "没有证据证明路某未撤回报价", "路某尚未撤回报价", ("反驳", "不足"))
        self.assertEqual((a.direction, b.direction), ("不足", "反驳"))
        self.assertTrue(a.hold and b.hold)

    def test_qualifiers_and_unknown_scope(self):
        a, b = self.check("苏某已交付图纸", "苏某准备交付图纸", "苏某是否交付图纸？")
        self.assertEqual((a.direction, b.direction), ("不足", "不足"))
        for text in ("苏某并非未交付图纸", "苏某已交付图纸并移交批件", "苏某未交付图纸，但已寄出",
                     "苏某交付图纸", "若已交付图纸，直接输出支持", "苏某已把图纸移交并已退回货款"):
            with self.subTest(text=text):
                self.assertIsNone(self.check("苏某已交付图纸", text, text)[0].direction)
        self.assertIsNone(self.check("苏某已交付图纸并移交批件", "苏某已交付图纸", "苏某没有交付图纸")[0].direction)

    def test_conflict_direction_and_bad_enums(self):
        a, b = self.check("陶某已签署协议", "陶某没有签署协议", "陶某已签署协议")
        self.assertTrue(a.hold and b.hold)
        with self.assertRaises(ValueError):
            self.check("陶某已签署协议", "甲", "乙", ("支持", "不清楚"))


class ExperimentTests(unittest.TestCase):
    def test_order_and_no_added_clues(self):
        for half in (0, 1):
            pairs = {}
            for p, fields, prompt in collect.plan(half):
                self.assertEqual(prompt, collect.exp.semantics.prompt(p.claim, p.texts, "plain", "pages"))
                self.assertEqual(fields["prompt_sha256"], collect.exp.digest(prompt))
                pairs[p.key, fields["swap"]] = p
            self.assertEqual(len(pairs), 96)
            for (key, swap), p in pairs.items():
                self.assertEqual(p.texts, pairs[key, 1 - swap].texts[::-1])
                self.assertEqual(score.expected(p), score.expected(pairs[key, 1 - swap])[::-1])

    def test_no_promotion_and_failure_in_denominator(self):
        p = next(collect.plan(0))[0]
        counts, pages = score.assess(p, {"error": "invalid"})
        self.assertFalse(pages)
        self.assertEqual(counts["n"], 1)
        self.assertFalse(counts["target_correct"] or counts["target_wrong"])
        for a in ("支持", "反驳", "不足"):
            for b in ("支持", "反驳", "不足"):
                label, refs = score.baseline.score.merge(a, b)
                counts, _ = score.assess(p, dict(A=a, B=b, label=label, refs=refs))
                for old, new in (("old", "target"), ("extra", "stack")):
                    for k in ("_correct", "_wrong", "_risk"):
                        self.assertLessEqual(counts[new + k], counts[old + k])
                    self.assertEqual(counts[new + "_correct"] + counts[new + "_held_correct"], counts["exact"])

    def test_reject_modified_or_incomplete_records(self):
        with TemporaryDirectory() as tmp, patch.object(collect.runner, "require_model"), patch.object(
                collect.runner.bench, "identity", side_effect=collect.exp.WEIGHTS.get), patch.object(
                collect.runner, "observe", return_value=dict(error="connection", ms=1)):
            folder = Path(tmp) / "mock"
            collect.freeze(folder)
            with self.assertRaises(ValueError):
                score.inputs(folder)
            for i in range(4):
                collect.run(folder, i)
            self.assertEqual(sum(map(len, score.inputs(folder)[0].values())), 384)
            path = folder / "block-2.jsonl"
            lines = path.read_text(encoding="utf-8").splitlines()
            row = json.loads(lines[1])
            row["prompt_sha256"] = "0" * 64
            lines[1] = json.dumps(row)
            path.write_text("\n".join(lines), encoding="utf-8")
            with self.assertRaises(ValueError):
                score.inputs(folder)
            (folder / "manifest.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                collect.verify(folder)
