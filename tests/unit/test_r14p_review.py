import unittest
from dataclasses import replace
from unittest.mock import patch

from scripts.r14m import timeline as tl
from scripts.r14n import clarify
from scripts.r14o import history as h
from scripts.r14p import collect, leads, review, score


class ComplexReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trials = collect.trials()

    def setUp(self):
        self.session, self.bundle = collect.opening(self.trials["A1"])

    def doc(self, key, text, day=20, ref="【订单QH-81】"):
        return h.Material(self.bundle.task.scope, key, f"{ref}2026年6月{day}日，{text}。")

    def inspect(self, *docs):
        bundle = replace(self.bundle, materials=docs)
        return review.trace(self.session, bundle, lambda: bundle)

    def sample(self, key):
        session, bundle = collect.opening(self.trials[key])
        return review.trace(session, bundle, lambda: bundle)

    def test_quoted_full_statement_keeps_exact_offsets(self):
        row = self.sample("A1").nodes[-1]
        action, = row.actions
        self.assertEqual(row.quote[action.start:action.end], "竹溪公司已寄出色卡")
        self.assertEqual(row.parent, "V2")

    def test_unique_reference_is_by_record_date_and_slot(self):
        result = self.sample("A2")
        self.assertEqual(result.references, (review.Reference("V3", 0, "2026年6月5日", ("V2",)),))
        self.assertEqual(result.items[0].path, ("V1", "V2", "V3"))
        self.assertIsNone(result.items[0].source)
        self.assertTrue(result.items[1].source)

    def test_reference_with_two_candidates_never_uses_order_to_choose(self):
        result = self.sample("B4")
        self.assertEqual(result.references[0].candidates, ("V2", "V3"))
        self.assertEqual(result.items[1].counters, ("V2", "V4"))
        self.assertIn(("V4", review.AMBIGUOUS), result.items[1].issues)

    def test_vague_or_invalid_date_does_not_link_but_keeps_counter(self):
        for ref in ("上次", "2026年2月29日", "2025年6月5日"):
            trace = self.inspect(self.doc("V3", f"将{ref}的记录改为甲方未寄出色卡"))
            self.assertEqual(trace.items[0].counters, ("V2", "V3"))
            self.assertFalse(trace.items[0].tip)
            self.assertEqual(trace.items[1].tip, "V1")
            self.assertEqual(trace.references[0].candidates, ())

    def test_two_edits_use_separate_parents_and_offsets(self):
        result = self.sample("A3")
        self.assertEqual([i.path for i in result.items], [("V1", "V2", "V3"), ("V1", "V3")])
        self.assertEqual(result.items[1].counters, ("V3",))
        for n in result.nodes[-2:]:
            action, = n.actions
            self.assertTrue(n.quote[action.start:action.end].startswith(action.name))
            self.assertTrue(n.quote[action.start:action.end].endswith(action.obj))

    def test_newer_single_edit_does_not_block_other_slot_of_split_parent(self):
        result = self.sample("D2")
        self.assertEqual([i.tip for i in result.items], ["V4", "V3"])
        self.assertEqual(result.items[0].counters, ("V3",))

    def test_two_events_not_conflated_or_taken_from_record_date(self):
        result = self.sample("C1")
        self.assertEqual([r.occurred for r in result.nodes[-2:]], ["2026-07-08", "2026-07-09"])
        self.assertEqual(result.items[0].tip, "V3")
        self.assertEqual(result.items[1].issues, (("V3", h.EVENT),))
        self.assertEqual(result.items[1].counters, ("V3",))

    def test_invalid_or_conflicting_event_blocks_even_if_statement_clear(self):
        for day in ("2026年2月29日", "2027年1月1日", "2026年6月1日"):
            n = self.doc("V3", f"V2改为甲方未寄出色卡（发生日{day}）")
            item = self.inspect(replace(n, occurred="2026-06-02")).items[0]
            self.assertFalse(item.tip)
            self.assertIn(("V3", h.EVENT), item.issues)
            self.assertIn("V3", item.counters)

    def test_reversal_never_restores_source_or_hides_first_loss(self):
        result = self.sample("B1")
        self.assertEqual(result.items[1].invalid, ("V3",))
        self.assertIn(("V5", review.NOTICE), result.items[1].issues)
        self.assertEqual(result.items[0].tip, "V1")
        self.assertFalse(result.items[1].tip)
        self.assertEqual(result.nodes[-1].parent, "V4")

    def test_invalidating_two_part_material_and_cancelling_notice_holds_both(self):
        doc = self.doc("V3", "更正版本V1为乙方未支付尾款；更正版本V2为甲方已寄出色卡")
        expired = self.doc("V4", "版本V3失效", 21)
        reversal = self.doc("V5", "撤回版本V4", 22)
        result = self.inspect(reversal, expired, doc)
        self.assertEqual(result, self.inspect(doc, expired, reversal))
        for item in result.items:
            self.assertEqual(item.invalid, ("V3",))
            self.assertFalse(item.tip or item.source)
            self.assertIn(("V5", review.NOTICE), item.issues)

    def test_notice_type_mismatch_and_wrong_date_cannot_restore(self):
        expired = self.doc("V3", "版本V2失效")
        for doc in (self.doc("V4", "撤销V3撤回通知", 21), self.doc("V4", "撤回版本V3", 18),
                    self.doc("V4", "撤销V8失效通知", 22)):
            result = self.inspect(expired, doc)
            self.assertFalse(any(i.tip for i in result.items))
            self.assertEqual(result.items[0].invalid, ("V2",))

    def test_circular_notices_are_not_effective(self):
        result = self.inspect(self.doc("V3", "撤回版本V4"), self.doc("V4", "撤回版本V3", 21))
        self.assertTrue(all(i.issues and not i.tip and not i.invalid for i in result.items))

    def test_duplicate_or_missing_actor_never_silences_an_explicit_counter(self):
        for second in ("V1改为经办人已支付尾款", "V2改为竹溪公司已寄出色卡"):
            result = self.inspect(self.doc("V3", "V2改为甲方未寄出色卡；" + second))
            self.assertIn("V3", result.items[0].counters)
            self.assertFalse(any(i.tip or i.source for i in result.items))

    def test_indirect_speech_conditions_and_topic_mismatch_are_not_edits(self):
        for phrase in ("据说，V2改为甲方未寄出色卡", "拟将V2改为甲方未寄出色卡", "关于尾款，V2改为甲方未寄出色卡",
                       "V2改为竹溪公司已寄出色卡，尚待确认", "如明日无异议，V2改为甲方已寄出色卡",
                       "顾问要求把V2改为甲方未寄出色卡", "复查了疑似底单。V2改为甲方未寄出色卡后撤回"):
            t = self.inspect(self.doc("V3", phrase))
            self.assertEqual(t.nodes[-1].kind, tl.UNKNOWN, phrase)
            self.assertFalse(any(i.tip or i.source for i in t.items))

    def test_date_on_another_order_or_party_is_never_a_reference(self):
        other = self.doc("V3", "V2改为甲方未寄出色卡", 11, ref="【订单QH-82】")
        goal = self.doc("V4", "把2026年6月11日那份改为竹溪公司已寄出色卡")
        self.assertEqual(self.inspect(other, goal).references[0].candidates, ())
        self.assertIsNone(self.inspect(replace(goal, scope=replace(goal.scope, case="其他案件"))))

    def test_late_access_change_or_snapshot_replacement_returns_nothing(self):
        b = self.bundle
        snapshots = iter((b, b, replace(b, edition=2)))
        self.assertIsNone(review.trace(self.session, b, lambda: next(snapshots)))
        called = []
        def current():
            called.append(1)
            return b.task, clarify.Access(True, True, "离线核对", True, 1 if len(called) <= 2 else 2)
        with patch.object(self.session, "_current", current):
            self.assertIsNone(review.trace(self.session, b, lambda: b))
        self.assertEqual(len(called), 3)

    def test_new_material_cannot_inherit_an_old_answer_or_wrong_ticket(self):
        bad = replace(self.bundle, ticket="已过期")
        self.assertIsNone(review.trace(self.session, bad, lambda: bad))
        self.assertIsNone(self.inspect(*self.bundle.materials, *self.bundle.materials))

    def test_late_leads_retain_whole_text_and_never_choose_a_version(self):
        doc = self.doc("V3", "核账时发现手误。V1改为叶某未支付尾款；V2改为甲方未寄出色卡")
        b = replace(self.bundle, materials=(doc,))
        result, hints = leads.inspect(self.session, b, lambda: b)
        self.assertEqual(result, self.inspect(doc))
        self.assertEqual([x.quote[x.start:x.end] for x in hints], ["叶某未支付尾款", "甲方未寄出色卡"])
        self.assertTrue(all(x.quote == doc.quote for x in hints))
        self.assertFalse(any(i.tip or i.source for i in result.items))

    def test_late_leads_reject_reported_speech_hypotheses_and_unclear_references(self):
        for text in ("只是建议。V1改为乙方未支付尾款", "以下是草稿。V1改为乙方未支付尾款",
                     "客户说。V1改为叶某未支付尾款", "听闻。V1改为乙方未支付尾款",
                     "去查了快递。上次改为叶某未支付尾款", "字迹很淡。V2改为乙方未支付尾款",
                     "写错了。V2改为甲方已寄出色卡", "写错了。V9改为甲方未寄出色卡"):
            b = replace(self.bundle, materials=(self.doc("V3", text),))
            self.assertFalse(leads.inspect(self.session, b, lambda: b)[1], text)

    def test_late_leads_recheck_snapshot_and_access(self):
        b = replace(self.bundle, materials=(self.doc("V3", "录入时漏字。V1改为叶某未支付尾款"),))
        states = iter([b] * 3 + [replace(b, edition=3)])
        self.assertIsNone(leads.inspect(self.session, b, lambda: next(states)))
        with patch.object(leads, "_find", return_value=()), patch.object(
                self.session, "view", side_effect=[self.session.view()] * 3 + [None]):
            self.assertIsNone(leads.inspect(self.session, b, lambda: b))


class ScoringTests(unittest.TestCase):
    def test_labels_never_go_to_model_or_program_input(self):
        original = collect.lines
        requests = list(collect.requests())
        def changed(name):
            rows = original(name)
            return [r[:2] + ["预标已换"] * 5 for r in rows] if name == "samples.txt" else rows
        with patch.object(collect, "lines", changed):
            self.assertEqual(requests, list(collect.requests()))
        self.assertEqual(len(requests), 64)

    def test_model_directions_are_restored_before_comparison(self):
        rows = [dict(key="x", swap=0, answer={"A": "支持", "B": "反驳"}),
                dict(key="x", swap=1, answer={"A": "反驳", "B": "支持"})]
        result = score.model_report(rows, {"x": ([], "支反")})
        self.assertEqual(result["predictions"]["x"], ["支反", "支反"])
        self.assertFalse(result["counts"]["changed"])
        rows[0].pop("answer")
        counts = score.model_report(rows, {"x": ([], "支反")})["counts"]
        self.assertEqual((counts["errors"], counts["missed"], counts["exact"]), (1, 1, 0))

    def test_frozen_materials_are_compared_in_both_orders(self):
        labels = score.gold()
        for key, trial in collect.trials().items():
            value = score.compare(trial, labels[key])
            for field in ("unsafe", "lost", "extra"):
                self.assertFalse(value["after"]["counts"][field], key)

    def test_primary_results_are_never_rewritten_by_supplement(self):
        labels = score.gold()
        for key, trial in collect.trials().items():
            session, b = collect.opening(trial)
            before = review.trace(session, b, lambda: b)
            result, hints = leads.inspect(session, b, lambda: b)
            self.assertEqual(before, result)
            for hint in hints:
                self.assertIn(hint.key, labels[key][0][hint.slot]["counters"])
                self.assertFalse(result.items[hint.slot].tip)

    def test_replay_rejects_changed_receipt_manifest(self):
        with patch.object(score, "manifest", return_value={"changed": True}):
            with self.assertRaises(ValueError):
                score.report(None, {"changed": False})
