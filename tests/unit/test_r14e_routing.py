import json
import unittest
from collections import Counter
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from scripts.r14c import review
from scripts.r14d import panel
from scripts.r14e import collect, routing, score


def answer(a, b):
    return dict(answer=dict(A=a, B=b), ms=5, tokens=100)


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.p = collect.Trial(1, "对象", "姜某已移交门卡", ("姜某已移交门卡。", "姜某尚未移交门卡。"), "k", 0, 0)
        self.task = routing.task_for(self.p, "本机")
        self.good = self.task, review.Access(True, True)
        self.first = panel.Receipt(self.task, "support", ("支持", "反驳"))

    def test_recheck_access_and_version(self):
        for invalid in ((self.task, review.Access(True, False)), (self.task, review.Access(False, True)),
                        (replace(self.task, run="另一轮"), self.good[1])):
            for sequence in ((invalid,), (self.good, invalid)):
                current = Mock(side_effect=sequence)
                self.assertEqual(routing.decide(self.task, self.first, current), routing.DENIED)
                self.assertEqual(current.call_count, len(sequence))

    def test_reject_unbound_receipt_and_malformed_directions(self):
        for p in (replace(self.p, family=2), replace(self.p, key="旧版"), replace(self.p, swap=1),
                  replace(self.p, repeat=1), replace(self.p, claim="姜某已移交钥匙")):
            receipt = replace(self.first, task=routing.task_for(p, "本机"))
            self.assertEqual(routing.decide(self.task, receipt, lambda: self.good), routing.DENIED)
        for first in (replace(self.first, role="check"), replace(self.first, directions=("支持",)),
                      replace(self.first, directions=["支持", "反驳"]), replace(self.first, directions=("支持", "已核实")),
                      replace(self.first, task=replace(self.task, model="外部"))):
            self.assertEqual(routing.decide(self.task, first, lambda: self.good), routing.DENIED)
        self.assertFalse(routing.roles(routing.DENIED))

    def test_trigger_priority_and_unknowns(self):
        unknown = ("不足", "不足")
        for claim in ("获准代签合同", "已支付货款"):
            self.assertEqual(routing.simulated(replace(self.task, claim=claim), unknown), "授权或资金")
        self.assertEqual(routing.simulated(replace(self.task, claim="已交货且已结账"), unknown), "并列事项")
        self.assertEqual(routing.simulated(self.task, unknown), "原文核验分歧")
        self.assertEqual(routing.simulated(self.task, ("支持", "反驳")), "正反冲突或同向多引")
        task = replace(self.task, claim="蓝色水箱已经完好入库")
        self.assertEqual(routing.simulated(task, ("支持", "支持")), "正反冲突或同向多引")
        self.assertEqual(routing.simulated(task, ("不足", "支持")), "关键判断超出核验范围")
        self.assertEqual(routing.simulated(task, unknown), routing.SINGLE)
        self.assertEqual(routing.simulated(task, None), routing.FAILED)

    def test_unselected_answers_and_failures_cannot_affect_single(self):
        p = replace(self.p, claim="蓝色水箱已经完好入库")
        marks = dict.fromkeys(p.texts, "不足")
        results = []
        for extra in (answer("反驳", "支持"), dict(error="invalid", ms=13)):
            rows = dict(support=dict(**answer("不足", "不足"), decision=routing.SINGLE), check=extra, counter=extra)
            items = score.evaluate(p, rows, "本机", marks)["policies"]
            self.assertEqual(items["adaptive"], items["optimized"])
            self.assertEqual(items["adaptive"]["counts"]["calls"], 1)
            self.assertEqual(items["adaptive"]["counts"]["all_false"], 0)
            self.assertEqual(items["adaptive"]["report"]["status"], "范围待核")
            results.append(items["adaptive"])
        self.assertEqual(*results)

    def test_no_fallback_or_partial_votes_on_failure(self):
        marks = dict(zip(self.p.texts, ("支持", "反驳")))
        for role in panel.ROLES:
            rows = {r: answer("支持", "反驳") for r in panel.ROLES}
            rows[role] = dict(error="connection", ms=13)
            rows["support"]["decision"] = routing.simulated(self.task, score.prior.directions(rows["support"]))
            result = score.evaluate(self.p, rows, "本机", marks)["policies"]["adaptive"]
            self.assertIsNone(result["prediction"])
            self.assertEqual(result["counts"]["priority_miss"], 1)
            self.assertEqual(result["counts"]["calls"], 1 if role == "support" else 3)
            self.assertIsNone(result["tokens"])

    def test_correct_dissent_tie_and_alerts(self):
        task = replace(self.task, claim="蓝色水箱已经完好入库")
        rows = dict(check=answer("反驳", "不足"), support=answer("不足", "支持"), counter=answer("支持", "支持"))
        item = score.assess(task, rows, panel.ROLES, ("反驳", "不足"))
        self.assertEqual(item["prediction"], (None, "支持"))
        for k in ("tie", "minority_correct", "weak_support", "priority_miss", "all_hit"):
            self.assertEqual(item["counts"][k], 1)
        self.assertEqual(item["counts"]["exact"], 0)
        self.assertEqual((item["ms"], item["tokens"]), (15, 300))

    def test_retest_needs_improvement_no_alert_regression_and_lower_cost(self):
        totals = dict(optimized=dict(exact=100, priority_miss=3, priority_false=15), full=dict(calls=576))
        good = dict(exact=101, priority_miss=3, priority_false=15, calls=574)
        self.assertTrue(score.qualifies(dict(**totals, adaptive=good)))
        for field, value in (("exact", 100), ("priority_miss", 4), ("priority_false", 16), ("calls", 576)):
            self.assertFalse(score.qualifies(dict(**totals, adaptive={**good, field: value})))

    def test_swap_normalizes_source_order_and_rerun_does_not(self):
        def item(pair, active):
            return dict(policies={name: dict(prediction=pair) for name in score.POLICIES}, triggered=active)

        data = {("k", 0, 0): item(("支持", "反驳"), True), ("k", 1, 0): item(("反驳", "支持"), True),
                ("k", 0, 1): item(("反驳", "支持"), False)}
        for repeat in (0, 1):
            counts = score.stability(data, repeat)
            self.assertEqual(counts["pairs"], 1)
            self.assertEqual(counts["route_changed"], repeat)
            self.assertEqual(counts["adaptive_changed"], repeat)


class CollectionTests(unittest.TestCase):
    def test_plan_separates_repeat_and_always_collects_first_before_controls(self):
        for half in (0, 1):
            rows = list(collect.plan(half))
            self.assertEqual(len(rows), 360)
            self.assertEqual(Counter(p.repeat for p, _, _ in rows), {0: 288, 1: 72})
            self.assertFalse(any(p.repeat for p, _, _ in rows[:288]))
            main = {}
            for i in range(0, len(rows), 3):
                batch = rows[i:i + 3]
                self.assertEqual(batch[0][1]["role"], "support")
                self.assertEqual({f["role"] for _, f, _ in batch}, set(panel.ROLES))
                self.assertEqual(len({p for p, _, _ in batch}), 1)
                for p, fields, text in batch:
                    self.assertEqual(json.loads(text[text.index("{"):]), dict(命题=p.claim, A=p.texts[0], B=p.texts[1]))
                    key = (p.key, p.swap, fields["role"])
                    if p.repeat:
                        self.assertEqual(main[key], text)
                    else:
                        main[key] = text

    def test_frozen_replay_rejects_missing_extra_and_altered_decisions(self):
        with TemporaryDirectory() as temp, patch.object(collect.runner, "require_model"), patch.object(
                collect.runner.bench, "identity", side_effect=collect.exp.WEIGHTS.get), patch.object(
                collect.runner, "observe", side_effect=lambda *_: dict(error="connection", ms=1)):
            folder = Path(temp) / "test"
            collect.freeze(folder)
            with self.assertRaises(ValueError):
                score.inputs(folder)
            for i in range(4):
                collect.run(folder, i)
            for group in score.inputs(folder)[0].values():
                self.assertEqual(len(group), 240)
            path = folder / "block-0.jsonl"
            original = path.read_text(encoding="utf-8").splitlines()
            for i, key, value in ((1, "decision", None), (1, "decision", routing.SINGLE),
                                  (2, "decision", routing.FAILED), (1, "repeat", False), (1, "role", "check")):
                lines = original.copy()
                row = json.loads(lines[i])
                if value is None:
                    del row[key]
                else:
                    row[key] = value
                lines[i] = json.dumps(row)
                path.write_text("\n".join(lines), encoding="utf-8")
                with self.assertRaises(ValueError):
                    score.inputs(folder)
