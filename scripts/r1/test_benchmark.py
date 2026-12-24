import unittest
from collections import Counter
from dataclasses import replace

from scripts.ai0 import local, model
from scripts.r1 import collect, score
from scripts.r1.corpus import ROUNDS, corpus
from unittest.mock import patch


def sample():
    probes = corpus()
    rows = [dict(files=collect.sources(), model="a" * 64, options=local.OPTIONS, name=local.MODEL,
                 rounds=ROUNDS, planned=len(probes) * ROUNDS, think=False)]
    for p in probes.values():
        for run in range(1, ROUNDS + 1):
            rows.append(dict(key=p.key, run=run, valid=True, label=p.label, refs=p.refs, exact=True, ms=1))
    return [*rows, {"complete": True}]


class BenchmarkTests(unittest.TestCase):
    def test_splits_and_coverage(self):
        probes = list(corpus().values())
        self.assertEqual(Counter(p.label for p in probes), {label: 60 for label in model.LABELS})
        self.assertEqual(Counter(p.split for p in probes), {"dev": 144, "regression": 96})
        dev = {p.claim for p in probes if p.split == "dev"}
        self.assertTrue(dev.isdisjoint(p.claim for p in probes if p.split == "regression"))
        self.assertEqual(len({(p.claim, p.texts) for p in probes}), 240)
        self.assertEqual(set(Counter(p.group for p in probes).values()), {20})

    def test_reject_missing_repeated_invalid_stale(self):
        rows = sample()
        for changed in (rows[:-1], rows[:-2] + rows[-1:], rows + rows[-1:], rows[:1] + rows[2:],
                        rows[:1] + rows[1:2] + rows[1:], [{**rows[0], "files": {}}] + rows[1:]):
            with self.assertRaises(ValueError):
                score.report(changed)
        for patch_row in (dict(ms=float("nan")), dict(valid=False), dict(run=True), dict(run=4),
                          dict(key="unknown"), dict(label="未确认"), dict(exact=False)):
            with self.assertRaises(ValueError):
                score.report([rows[0], {**rows[1], **patch_row}, *rows[2:]])

    def test_timeouts_do_not_shrink_denominator(self):
        rows = sample()
        rows[1] = dict(run=1, key=rows[1]["key"], valid=False, error="TimeoutError", ms=60000)
        counts = score.report(rows)["metrics"]["all"]
        self.assertEqual((counts["planned"], counts["complete"], counts["errors"]), (720, 719, 1))
        self.assertEqual((counts["stable"], counts["all_correct"]), (239, 239))
        self.assertEqual(counts["complete"], counts["held_correct"] + counts["after_complete"])

    def test_blocking_wrong_never_adds_credit(self):
        p = replace(next(iter(corpus().values())), claim="已交付", texts=("计划明天交付。", "无关。"),
                    label="不足", refs="")
        hold = score.gate(p.claim, p.texts, "支持", "A")
        self.assertTrue(hold.hold)
        row = dict(label="支持", refs="A", valid=True, exact=True, ms=1)
        counts = score.summarize([(p, row, hold)])
        self.assertEqual((counts["complete"], counts["after_complete"], counts["held_wrong"]), (0, 0, 1))

    @patch("scripts.r1.collect.local.generate")
    def test_only_material_and_claim_sent(self, generate):
        generate.return_value = ({"label": "支持", "A": "已收货。", "B": ""}, {})
        row = collect.observe("已收货", ("已收货。", "票据。"))
        self.assertTrue(row["valid"])
        self.assertEqual(generate.call_args.args[0], model.RULE + '["已收货", {"A": "已收货。", "B": "票据。"}]')
        self.assertNotIn("已收货", str(row))
        generate.return_value = ({"label": "支持", "A": None, "B": ""}, {})
        self.assertFalse(collect.observe("已收货", ("已收货。", "票据。"))["valid"])
