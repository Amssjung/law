import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from unittest.mock import patch

from scripts.r14g import handoff
from scripts.r14m import collect, review, timeline as tl
from scripts.r14n import clarify as c, demo, score
from tests.unit.test_r14m_timeline import LATE, fixture


class ClarificationTests(unittest.TestCase):
    def setUp(self):
        self.task = fixture(LATE + "更正为经办人未交付手册。")
        self.grant = c.Access(True, True, "审核甲", True, 1)
        self.calls = []

    def start(self, task=None, *, directions=("支持", "反驳"), current=None):
        task = task or self.task

        def ask(role, claim, prompt):
            self.calls.append(role)
            return handoff.Receipt(task, role, directions, claim)

        return c.Session(task, current or (lambda: (task, self.grant)), ask)

    def test_question_bound_to_source_no_default_or_model_hints(self):
        first = self.start().view()
        other = self.start(directions=("不足", "支持")).view()
        q = first.question
        self.assertEqual(q, other.question)
        self.assertEqual((q.page, q.quote, q.term), (1, self.task.frame.pages[1].text, "经办人"))
        self.assertIn(q.quote, q.prompt())
        self.assertEqual(q.choices, (("A", "清江公司", "甲方"), ("B", "汤某", "乙方")))
        self.assertEqual(first.report.check.usable, ((), ()))
        self.assertIs(first.report, first.original)

    def test_only_reparse_edited_record_preserving_sources_and_dissent(self):
        s = self.start()
        v = s.view()
        calls = self.calls[:]
        with patch.object(tl, "parse", wraps=tl.parse) as parse, patch.object(tl, "assess", side_effect=AssertionError):
            result = s.respond(v.ticket, c.CONFIRM, "A")
        self.assertEqual(parse.call_count, 1)
        self.assertEqual(parse.call_args.args[0], v.question.quote)
        self.assertEqual(self.calls, calls)
        check = result.report.check
        self.assertIs(check.records[0], v.report.check.records[0])
        self.assertIs(result.report.previous, v.report.previous)
        self.assertIs(result.original, v.original)
        self.assertEqual(result.report.original_alerts, v.report.original_alerts)
        self.assertEqual(result.report.notices[1], review.MATCH)
        self.assertEqual(result.history[0].source, v.question)
        self.assertEqual(result.history[0].reviewer, "审核甲")
        self.assertEqual((check.relation, check.affected, check.usable), (tl.LINKED, (0,), ((1,), ())))
        self.assertEqual(check.counters, (False, True))
        entry, = check.records[1].actions
        self.assertEqual(v.question.quote[entry.start:entry.end], "经办人未交付手册")
        self.assertEqual((entry.party, entry.name), ("A", "经办人"))
        self.assertNotIn("经办人", tl.registry(self.task))
        self.assertEqual(tl.assess(self.task), v.original.check)

    def test_opposing_record_is_visible_even_when_model_missed_it(self):
        s = self.start(directions=("不足", "不足"))
        v = s.respond(s.view().ticket, c.CONFIRM, "A")
        self.assertEqual(v.report.notices[1], review.MATCH)
        self.assertEqual(v.report.status, handoff.COUNTER)
        self.assertFalse(v.original.check.counters[1])

    def test_selecting_other_party_does_not_force_a_link(self):
        s = self.start()
        v = s.respond(s.view().ticket, c.CONFIRM, "B")
        self.assertEqual((v.report.check.relation, v.report.check.usable), (tl.UNBOUND, ((), ())))
        self.assertEqual(v.report.check.records[1].actions[0].party, "B")
        self.assertEqual(v.report.notices, v.original.notices)
        self.assertEqual(v.report.check.counters, (False, False))
        self.assertIsNone(s.respond(v.ticket, c.CONFIRM, "A"))

    def test_no_answer_no_binding_no_repeat_until_requested(self):
        for decision in (c.OTHER, c.UNSURE, c.DECLINE):
            s = self.start()
            v = s.respond(s.view().ticket, decision)
            self.assertIsNone(s.view().question)
            self.assertIs(v.original, v.report)
            self.assertIsNone(s.respond(v.ticket, c.WITHDRAW))
            self.assertIsNone(s.respond(v.ticket, c.CONFIRM, "A"))
            reopened = s.respond(v.ticket, c.REOPEN)
            self.assertEqual(reopened.question, v.history[-1].source)
            self.assertIsNone(s.respond(v.ticket, c.DECLINE))

    def test_withdraw_reverts_exact_report_and_keeps_history(self):
        s = self.start()
        original = s.view()
        v = s.respond(original.ticket, c.CONFIRM, "A")
        self.assertIsNone(s.respond(original.ticket, c.CONFIRM, "B"))
        w = s.respond(v.ticket, c.WITHDRAW)
        self.assertIs(w.report, original.report)
        self.assertIsNone(w.question)
        self.assertIsNone(s.respond(v.ticket, c.WITHDRAW))
        again = s.respond(w.ticket, c.REOPEN)
        end = s.respond(again.ticket, c.CONFIRM, "B")
        self.assertEqual([e.revision for e in end.history], [1, 2, 3, 4])
        self.assertEqual([e.party for e in end.history], ["A", "", "", "B"])
        self.assertEqual(end.history[0].check, v.report.check)
        self.assertEqual(end.history[1].check, original.report.check)
        self.assertFalse(any(end.report.check.counters))

    def test_confirmation_does_not_override_time_or_add_a_counter(self):
        for day in ("1", "2"):
            base = "【订单TX-11】2026年3月2日，清江公司已交付手册，汤某未归还钥匙。"
            s = self.start(fixture(f"【订单TX-11】2026年3月{day}日，更正为经手人未交付手册。", first=base))
            check = s.respond(s.view().ticket, c.CONFIRM, "A").report.check
            self.assertEqual((check.relation, check.usable, check.counters), (tl.ORDER, ((), ()), (False, True)))
        s = self.start(fixture(LATE + "更正为承办人已交付手册。"))
        result = s.respond(s.view().ticket, c.CONFIRM, "A")
        self.assertFalse(any(result.report.check.counters))
        self.assertEqual(result.report.notices, result.original.notices)
        self.assertNotIn(result.report.status, (handoff.FULL, handoff.LINK))

    def test_two_targets_same_verb_and_object_require_explicit_actor(self):
        task = fixture(LATE + "更正为经办人未交付手册。", claim="清江公司已交付手册且汤某已交付手册",
                       first="【订单TX-11】2026年3月1日，清江已交付手册，汤某已交付手册。")
        for party, index in (("A", 0), ("B", 1)):
            s = self.start(task)
            check = s.respond(s.view().ticket, c.CONFIRM, party).report.check
            self.assertEqual((check.affected, check.usable), ((index,), ((1-index,), ())))

    def test_only_specific_syntax_and_one_occurrence_can_trigger(self):
        for text in ("更正为经办人未交付手册，乙方已归还钥匙。", "更正为其未交付手册。", "更正为经办人未交付手册后撤回。",
                     "更正为经办人未交付收据。", "更正为经办人未交付经办人手册。", "据说经办人未交付手册。",
                     "更正为经办人可能未交付手册。", "更正为清江未交付手册。", "经办人未交付手册。"):
            s = self.start(fixture(LATE + text))
            self.assertIsNone(s.view().question, text)
            self.assertIsNone(s.respond(s.view().ticket, c.CONFIRM, "A"))
        for prefix in ("", "【订单TX-11】", LATE.replace("11", "12"), LATE.replace("5日", "32日")):
            self.assertIsNone(self.start(fixture(prefix + "更正为经办人未交付手册。")).view().question)

    def test_untrusted_alias_and_duplicate_name_block_even_before_model(self):
        a, b = self.task.scope.parties
        for change in (replace(b, name=a.name), replace(b, aliases=("经办人",)), replace(b, aliases=("清江",))):
            with self.assertRaises(ValueError):
                self.start(replace(self.task, scope=replace(self.task.scope, parties=(a, change))))
        self.assertFalse(self.calls)

    def test_reversed_roles_and_same_session_replay_are_separate(self):
        first = self.start()
        a, b = self.task.scope.parties
        other = self.start(fixture(LATE + "更正为经办人未交付手册。", case="另案",
                                   parties=(replace(b, role="甲方"), replace(a, role="乙方"))))
        for session in (other, self.start()):
            self.assertIsNone(session.respond(first.view().ticket, c.CONFIRM, "A"))
            self.assertFalse(session.view().history)
        first.respond(first.view().ticket, c.CONFIRM, "A")
        self.assertEqual(other.view().question.choices[0], ("B", "汤某", "甲方"))
        self.assertEqual(other.view().report.check.relation, tl.UNBOUND)

    def test_reject_malformed_decisions_and_aliases(self):
        s = self.start()
        v = s.view()
        for command, party in ((c.CONFIRM, "甲方"), (c.CONFIRM, ""), (c.CONFIRM, "清江公司"),
                               (c.CONFIRM, True), (c.UNSURE, "A"), ("同意", ""), (c.REOPEN, ""), (c.WITHDRAW, "")):
            self.assertIsNone(s.respond(v.ticket, command, party))
            self.assertIs(s.view(), v)

    def test_model_or_version_or_material_change_invalidates_session(self):
        t = self.task
        for changed in (replace(t, model="另一模型"), replace(t, run="新一轮"),
                        replace(t, frame=replace(t.frame, pages=t.frame.pages[::-1])),
                        replace(t, scope=replace(t.scope, goal="变更")),
                        replace(t, scope=replace(t.scope, parties=t.scope.parties[::-1])),
                        fixture(t.frame.pages[1].text, version="二版"), fixture(t.frame.pages[1].text, case="二案")):
            active = t
            s = self.start(current=lambda: (active, self.grant))
            v = s.view()
            active = changed
            self.assertIsNone(s.respond(v.ticket, c.CONFIRM, "A"))
            active = t
            self.assertIsNone(s.view())

    def test_without_confirmation_rights_never_calls_model(self):
        self.grant = replace(self.grant, can_confirm=False)
        with self.assertRaises(PermissionError):
            self.start()
        self.assertFalse(self.calls)

    def test_permission_lost_at_submit_or_reviewer_changed(self):
        grant = self.grant
        for change in (dict(readable=False), dict(confidential_use_allowed=False), dict(can_confirm=False),
                       dict(reviewer="审核乙"), dict(can_confirm=1)):
            self.grant = grant
            s = self.start()
            v = s.view()
            self.grant = replace(grant, **change)
            self.assertIsNone(s.respond(v.ticket, c.CONFIRM, "A"))
            self.grant = grant
            self.assertIsNone(s.view())

    def test_restored_rights_need_new_review_after_generation_change(self):
        s = self.start()
        v = s.view()
        self.grant = replace(self.grant, generation=3)
        self.assertIsNone(s.respond(v.ticket, c.CONFIRM, "A"))
        second = self.start()
        self.assertIsNone(second.respond(v.ticket, c.CONFIRM, "A"))
        w = second.respond(second.view().ticket, c.CONFIRM, "A")
        self.assertEqual(w.history[0].generation, 3)
        self.grant = replace(self.grant, generation=True)
        with self.assertRaises(PermissionError):
            self.start()

    def test_permission_rechecked_after_local_computation(self):
        s = self.start()
        v = s.view()
        original_parse = tl.parse
        def revoke(*args):
            self.grant = replace(self.grant, readable=False)
            return original_parse(*args)
        with patch.object(tl, "parse", revoke):
            self.assertIsNone(s.respond(v.ticket, c.CONFIRM, "A"))
        self.assertIsNone(s.view())

    def test_model_callback_cannot_switch_reviewers(self):
        def ask(role, claim, prompt):
            self.grant = replace(self.grant, reviewer="乙")
            return handoff.Receipt(self.task, role, ("不足", "不足"), claim)
        with self.assertRaises(ValueError):
            c.Session(self.task, lambda: (self.task, self.grant), ask)

    def test_concurrent_answers_have_one_winner(self):
        s = self.start()
        v = s.view()
        ready = Barrier(2)
        def submit(key):
            ready.wait(timeout=5)
            return s.respond(v.ticket, c.CONFIRM, key)
        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(submit, ("A", "B")))
        self.assertEqual(sum(a is not None for a in answers), 1)
        self.assertEqual(len(s.view().history), 1)

    def test_interactive_demo_withdraw_and_decline(self):
        lines = []
        choices = iter(["", "1", "1", "1", "5", "0"])
        demo.run(lambda _: next(choices), lines.append)
        text = "\n".join(lines)
        for term in ("未作变更", "仍可回查的原句　正禾厂已支付运费", "撤回确认", "第 4 次操作　演示审核人　暂不回答"):
            self.assertIn(term, text)


class ReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probes = [p for h in collect.trials() for p in h]
        cls.labels = score.previous.gold()

    @staticmethod
    def simulate(p):
        return collect.exercise(p, "本地", lambda fields, prompt: dict(
            **fields, answer={"A": "不足", "B": "不足"}, tokens=1, output=1, ms=1, load_ms=0))

    def test_all_variants_and_swaps_with_neutral_replies(self):
        group = {p.identity: (p, *self.simulate(p)) for p in self.probes}
        result = score.summarize(group, "本地", self.labels)
        self.assertEqual(len(result["details"]), 24)
        self.assertEqual(result["totals"]["withdrawals"], 48)
        self.assertEqual(result["extra_before"], result["extra_after"])

    def test_independent_of_answer_key_and_family_label(self):
        p = next(p for p in self.probes if p.kind == "unclear")
        old, rows = self.simulate(p)
        changed = replace(p, group="其他", kind="control")
        self.assertEqual(score.replay(changed, "本地", old, rows)[1].question,
                         score.replay(p, "本地", old, rows)[1].question)
        with self.assertRaises(ValueError):
            score.branches(changed, "本地", old, rows, self.labels, Counter())
        labels = self.labels.copy()
        text, index = labels[p.claim]
        labels[p.claim] = text, 1 - index
        with self.assertRaises(ValueError):
            score.branches(p, "本地", old, rows, labels, Counter())

    def test_original_report_or_prompt_mismatch_refused(self):
        p = next(p for p in self.probes if p.kind == "unclear")
        old, rows = self.simulate(p)
        with self.assertRaises(ValueError):
            score.replay(p, "本地", replace(old, status=handoff.FULL), rows)
        with self.assertRaises(ValueError):
            score.replay(p, "本地", old, dict(rows, extra={}))
        first = next(iter(rows))
        rows[first] = dict(rows[first], prompt_sha256="不匹配")
        with self.assertRaises(ValueError):
            score.replay(p, "本地", old, rows)

    def test_stale_manifest_refused_before_replay(self):
        with patch.object(score, "manifest", return_value={"revision": 2}):
            with self.assertRaises(ValueError):
                score.report(None, {"revision": 1})
