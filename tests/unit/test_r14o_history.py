import unittest
from dataclasses import replace
from datetime import date, timedelta
from itertools import permutations
from unittest.mock import patch

from scripts.r14g import handoff
from scripts.r14m import collect, review
from scripts.r14n import clarify as c
from scripts.r14o import demo, history as h, score
from tests.unit.test_r14m_timeline import LATE, fixture


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.task = fixture(LATE + "更正为清江未交付手册。")
        self.grant = c.Access(True, True, "审核甲", True, 1)
        self.calls = []
        self.start(self.task)
        self.third = self.doc("V3", 6, "更正版本V2为甲方已交付手册")
        self.fourth = self.doc("V4", 7, "更正版本V3为清江公司未交付手册")

    def start(self, task):
        self.task = task
        def ask(role, claim, prompt):
            self.calls.append(role)
            return handoff.Receipt(task, role, ("反驳", "不足"), claim)
        self.session = c.Session(task, lambda: (self.task, self.grant), ask)
        self.base = h.Bundle(task, 1, self.session.view().ticket, ())

    def doc(self, key, day, text, *, ref=None, occurred=""):
        ref = ref or self.task.scope.reference
        stamp = f"2026年3月{day}日，" if day else ""
        return h.Material(self.task.scope, key, ref + stamp + text + "。", occurred)

    def inspect(self, *docs, **fields):
        bundle = replace(self.base, materials=docs, **fields)
        return h.trace(self.session, bundle, lambda: bundle)

    def test_successive_corrections_never_make_latest_claim_a_fact(self):
        calls = self.calls[:]
        before = self.inspect()
        after = self.inspect(self.third)
        final = self.inspect(self.third, self.fourth)
        self.assertEqual((before.items[0].tip, after.items[0].tip, final.items[0].tip), ("V2", "V3", "V4"))
        self.assertTrue(all(t.items[0].source is None for t in (before, after, final)))
        self.assertEqual(final.items[0].path, ("V1", "V2", "V3", "V4"))
        self.assertEqual(final.items[0].counters, ("V2", "V4"))
        self.assertEqual(before.items[1], final.items[1])
        self.assertEqual(self.calls, calls)
        for n in final.nodes:
            for a in n.actions:
                self.assertEqual(n.quote[a.start:a.end], a.text)
        self.assertTrue(final.nodes[0].original_alert)
        self.assertEqual(final.nodes[0].notice, review.DISPUTE)
        self.assertIsNone(final.nodes[2].original_alert)

    def test_version_numbers_and_delivery_sequence_never_determine_chain(self):
        a = replace(self.third, key="V80")
        b = self.doc("V9", 7, "更正版本V80为清江未交付手册")
        other = self.doc("V3", 7, "更正版本V1为汤经理已归还钥匙")
        ref = self.inspect(a, b, other)
        self.assertEqual(ref.items[0].path, ("V1", "V2", "V80", "V9"))
        self.assertEqual(ref.items[1].path, ("V1", "V3"))
        self.assertEqual(ref.items[1].counters, ("V3",))
        self.assertIsNone(ref.items[1].source)
        for order in permutations((a, b, other)):
            self.assertEqual(self.inspect(*order), ref)

    def test_invalid_middle_keeps_disputes_and_blocks_dependents_only(self):
        void = self.doc("V5", 8, "版本V3失效")
        trace = self.inspect(self.third, self.fourth, void)
        changed, untouched = trace.items
        self.assertEqual((changed.tip, changed.invalid), ("", ("V3", "V4")))
        self.assertEqual(changed.counters, ("V2", "V4"))
        self.assertEqual(untouched, self.inspect().items[1])
        self.assertEqual(trace.nodes[-1].parent, "V3")
        self.assertIn(("V5", h.INVALID), changed.issues)
        self.assertEqual(untouched.source.name, "汤某")

    def test_withdraw_latest_does_not_reactivate_earlier_version(self):
        void = self.doc("V5", 8, "撤回版本V4")
        item = self.inspect(void, self.third, self.fourth).items[0]
        self.assertEqual((item.invalid, item.tip, item.source), (("V4",), "", None))
        self.assertEqual(item.counters, ("V2", "V4"))

    def test_withdraw_original_blocks_both_items_and_all_descendants(self):
        void = self.doc("V6", 8, "撤回版本V1")
        items = self.inspect(void, self.fourth, self.third).items
        self.assertEqual(items[0].invalid, ("V1", "V2", "V3", "V4"))
        self.assertEqual(items[1].invalid, ("V1",))
        self.assertTrue(all(not item.tip and not item.source for item in items))

    def test_earlier_withdrawal_holds_without_declaring_loss(self):
        void = self.doc("V4", 5, "版本V3失效")
        item = self.inspect(self.third, void).items[0]
        self.assertEqual(item.issues, (("V4", h.ORDER),))
        self.assertEqual((item.tip, item.invalid), ("", ()))

    def test_fork_does_not_pick_later_sibling(self):
        sibling = self.doc("V6", 9, "更正版本V2为甲方未交付手册")
        changed = self.inspect(sibling, self.third, self.fourth).items[0]
        self.assertIn(("V2", h.FORK), changed.issues)
        self.assertFalse(changed.tip)
        self.assertEqual(changed.counters, ("V2", "V4", "V6"))

    def test_disconnected_cycle_or_self_reference_never_ignored(self):
        for parent in ("V3", "V4"):
            start = self.doc("V3", 6, f"更正版本{parent}为清江已交付手册")
            item = self.inspect(start, self.fourth).items[0]
            self.assertIn(("V3", h.CYCLE), item.issues)
            self.assertFalse(item.tip)

    def test_missing_link_holds_until_complete_snapshot(self):
        before = self.inspect(self.fourth)
        self.assertEqual(before.items[0].issues, (("V4", h.MISSING),))
        self.assertEqual(before.items[0].counters, ("V2", "V4"))
        self.assertEqual(self.inspect(self.fourth, self.third, edition=2).items[0].tip, "V4")
        self.assertFalse(before.items[0].tip)

    def test_record_date_required_valid_and_strictly_later(self):
        for day in (0, 4, 5, 32):
            doc = self.doc("V3", day, "更正版本V2为清江未交付手册")
            item = self.inspect(doc).items[0]
            self.assertEqual(item.issues, (("V3", h.ORDER),))
            self.assertIn("V3", item.counters)
            self.assertFalse(item.tip)

    def test_event_date_is_not_document_date(self):
        old = "2026-02-23"
        for day in ("2026-02-24", "2026-02-29", "", "2026-03-09", "20260223", old):
            doc = replace(self.third, occurred=day)
            trace = self.inspect(doc, original_event=old, first_event=old)
            self.assertEqual(trace.nodes[-1].recorded, "2026-03-06")
            self.assertEqual(trace.nodes[-1].occurred, day)
            self.assertEqual(bool(trace.items[0].tip), day == old)
            self.assertTrue(trace.items[1].source)
        self.assertTrue(all(not item.tip for item in self.inspect(original_event="未来").items))

    def test_foreign_reference_isolated_even_if_its_text_names_current_version(self):
        separate = self.doc("V3", 6, "撤回版本V1", ref="【订单TX-12】")
        self.assertEqual(self.inspect(separate).items, self.inspect().items)
        linked = self.inspect(self.fourth, separate)
        self.assertEqual(linked.nodes[2].kind, h.FOREIGN)
        self.assertEqual(linked.items[0].issues, (("V4", h.CROSS),))
        self.assertTrue(linked.items[1].source)

    def test_cannot_switch_target_item_on_a_single_item_version(self):
        confused = self.doc("V4", 9, "更正版本V3为乙方已归还钥匙")
        for item in self.inspect(self.third, confused).items:
            self.assertEqual(item.issues, (("V4", h.ITEM),))
            self.assertFalse(item.tip)

    def test_unknown_scope_is_not_silently_discarded(self):
        for text in ("更正版本V2为经办人已交付手册", "更正为清江公司已交付手册", "版本V2可能失效",
                     "更正版本V2为甲方已交付手册，乙方已归还钥匙", "更正版本V2为甲方已交付手册后撤回"):
            doc = self.doc("V3", 7, text)
            trace = self.inspect(doc)
            self.assertEqual(trace.nodes[-1].quote, doc.quote)
            self.assertTrue(all(not item.tip and not item.source for item in trace.items))

    def test_duplicate_or_bad_version_and_cross_scope_are_rejected(self):
        for key in ("V1", "V2", "V03", "v3", "V3 ", "V9999999"):
            self.assertIsNone(self.inspect(replace(self.third, key=key)))
        self.assertIsNone(self.inspect(self.third, self.third))
        self.assertIsNone(self.inspect(self.third, edition=True))
        for field in ("case", "version", "reference", "goal"):
            scope = replace(self.task.scope, **{field: "另一份"})
            self.assertIsNone(self.inspect(replace(self.third, scope=scope)))
        self.assertIsNone(self.inspect(replace(self.third, quote="长" * 101)))

    def test_answer_is_bound_to_its_sentence_and_revocation_stops_history(self):
        self.start(fixture(LATE + "更正为经办人未交付手册。"))
        self.assertIsNone(self.inspect(self.third))
        view = self.session.respond(self.base.ticket, c.CONFIRM, "A")
        self.base = replace(self.base, ticket=view.ticket)
        trace = self.inspect(self.third)
        self.assertEqual(trace.answers, view.history)
        self.assertEqual(trace.nodes[1].actions[0].name, "经办人")
        ambiguous = self.doc("V4", 7, "更正版本V3为经办人未交付手册")
        self.assertFalse(self.inspect(self.third, ambiguous).items[0].tip)
        self.session.respond(view.ticket, c.WITHDRAW)
        self.assertIsNone(self.inspect(self.third))

    def test_same_scope_different_task_session_or_material_bundle_refused(self):
        base = self.base
        self.start(self.task)
        self.assertIsNone(h.trace(self.session, base, lambda: base))
        self.assertIsNone(self.inspect(task=replace(self.task, model="其他模型")))
        for change in (dict(edition=2), dict(materials=(self.third,)), dict(first_event="2026-03-01")):
            states = iter((self.base, replace(self.base, **change)))
            self.assertIsNone(h.trace(self.session, self.base, lambda: next(states)))

    def test_generation_change_while_tracing_blocks_return(self):
        original = h._read
        def revoke(*args):
            self.grant = replace(self.grant, generation=3)
            return original(*args)
        with patch.object(h, "_read", revoke):
            self.assertIsNone(self.inspect(self.third))
        self.assertIsNone(self.session.view())

    def test_bounded_long_chain_with_late_revocation(self):
        start = date(2026, 3, 5)
        docs = []
        for i in range(3, 67):
            day = start + timedelta(days=i-2)
            text = f"【订单TX-11】{day.year}年{day.month}月{day.day}日，更正版本V{i-1}为清江已交付手册。"
            docs.append(h.Material(self.task.scope, f"V{i}", text))
        self.assertEqual(self.inspect(*reversed(docs)).items[0].tip, "V66")
        loss = h.Material(self.task.scope, "V67", "【订单TX-11】2026年6月1日，版本V3失效。")
        self.assertIsNone(self.inspect(*docs, loss))
        result = self.inspect(*docs[:-1], loss)
        self.assertEqual(len(result.items[0].invalid), 63)
        self.assertEqual(result.items[1], self.inspect().items[1])

    def test_two_orders_do_not_share_a_withdrawal(self):
        other = self.doc("V5", 8, "撤回版本V1", ref="【交接单TX-11】")
        trace = self.inspect(self.third, self.fourth, other)
        self.assertEqual(trace.items, self.inspect(self.third, self.fourth).items)
        self.assertFalse(any(item.invalid for item in trace.items))

    def test_supplemental_name_path_preserves_manual_review(self):
        self.start(fixture(LATE + "更正为清江未交付说明书。",
                           claim="清江公司已交付说明书且汤某未归还钥匙",
                           first="【订单TX-11】2026年3月1日，清江公司已交付说明书，汤某未归还钥匙。"))
        trace = self.inspect(self.doc("V3", 6, "更正版本V2为甲方已交付说明书"))
        self.assertEqual(trace.original_status, review.HOLD)
        self.assertEqual(trace.items[0].tip, "V3")
        self.assertIsNone(trace.items[0].source)

    def test_revocation_during_processing_or_wrong_identity_blocks_history(self):
        self.start(fixture(LATE + "更正为经办人未交付手册。"))
        first = self.session.respond(self.base.ticket, c.CONFIRM, "B")
        self.assertIsNone(self.inspect(ticket=first.ticket))
        withdrawn = self.session.respond(first.ticket, c.WITHDRAW)
        reopened = self.session.respond(withdrawn.ticket, c.REOPEN)
        second = self.session.respond(reopened.ticket, c.CONFIRM, "A")
        self.assertEqual(len(self.inspect(ticket=second.ticket).answers), 4)
        def revoke():
            self.session.respond(second.ticket, c.WITHDRAW)
            return replace(self.base, ticket=second.ticket)
        self.assertIsNone(h.trace(self.session, replace(self.base, ticket=second.ticket), revoke))

    def test_demo_shows_disputes_and_remaining_source(self):
        lines = []
        demo.run(lines.append)
        text = "\n".join(lines)
        self.assertIn("保留相反记载 V2、V4", text)
        self.assertIn("停用 V3、V4", text)
        self.assertEqual(text.count("仍可回查 V1 原句“正禾厂已支付运费”"), 4)


class ScenarioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probes = [p for half in collect.trials() for p in half]
        cls.labels = score.baseline.gold()

    @staticmethod
    def simulate(p):
        return collect.exercise(p, "本地", lambda fields, prompt: dict(
            **fields, answer={"A": "不足", "B": "不足"}, tokens=1, output=1, ms=1, load_ms=0))

    def test_all_scenarios_in_both_orders_without_models(self):
        group = {p.identity: (p, *self.simulate(p)) for p in self.probes}
        result = score.summarize(group, "本地", self.labels)
        self.assertEqual(result["totals"]["sources"], 480)
        self.assertEqual(result["totals"]["held"], 432)
        self.assertEqual(result["totals"]["invalid"], 192)

    def test_changed_case_answer_or_omitted_material_refused(self):
        p = next(p for p in self.probes if p.kind == "amend")
        old, rows = self.simulate(p)
        labels = self.labels.copy()
        raw, slot = labels[p.claim]
        labels[p.claim] = raw, 1 - slot
        with self.assertRaises(ValueError):
            score.exercise(p, "本地", old, rows, labels)
        with patch.object(score, "scenarios", return_value={}):
            with self.assertRaises(ValueError):
                score.exercise(p, "本地", old, rows, self.labels)

    def test_frozen_receipts_and_program_are_required(self):
        with patch.object(score, "manifest", return_value={"changed": True}):
            with self.assertRaises(ValueError):
                score.report(None, {"changed": False})
