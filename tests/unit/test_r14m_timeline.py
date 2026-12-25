import unittest
from collections import Counter
from dataclasses import replace

from scripts.r14c import review as access
from scripts.r14g import handoff
from scripts.r14i import attribution
from scripts.r14m import collect, review, score, timeline as tl


def fixture(second, *, first="【订单TX-11】2026年3月1日，清江公司已交付手册，汤某未归还钥匙。",
            case="本案", version="一版", claim="清江公司已交付手册且汤某未归还钥匙", parties=None):
    pages = tuple(access.Page(case, version, t) for t in (first, second))
    roles = parties or (tl.Party("A", "清江公司", "甲方", ("清江",)), tl.Party("B", "汤某", "乙方", ("汤经理",)))
    scope = tl.Scope(case, version, claim, "【订单TX-11】", roles)
    return tl.Task(access.Frame(case, version, pages), claim, "一轮", "本地", scope)


LATE = "【订单TX-11】2026年3月5日，"


class TimelineTests(unittest.TestCase):
    def test_later_amendment_only_freezes_matched_item(self):
        task = fixture(LATE + "更正为汤经理已归还钥匙。")
        check = tl.assess(task)
        self.assertEqual(check.relation, tl.LINKED)
        self.assertEqual(check.affected, (1,))
        self.assertEqual(check.usable, ((0,), ()))
        self.assertEqual(check.counters, (False, True))
        for record in check.records:
            for action in record.actions:
                phrase = record.text[action.start:action.end]
                self.assertTrue(phrase.startswith(action.name))
                self.assertTrue(phrase.endswith(action.obj))
        self.assertEqual(check.records[1].actions[0].party, "B")
        self.assertEqual(check.records[0].day, "2026-03-01")

    def test_record_order_is_not_chronology(self):
        task = fixture(LATE + "甲方没有交付手册。")
        ab = tl.assess(task)
        ba = tl.assess(replace(task, frame=replace(task.frame, pages=task.frame.pages[::-1])))
        self.assertEqual(ab.relation, tl.HISTORY)
        self.assertEqual(ab.affected, (0,))
        self.assertEqual(ab.usable, ((1,), ()))
        self.assertEqual(ba, replace(ab, records=ab.records[::-1], usable=ab.usable[::-1],
                                     counters=ab.counters[::-1]))

    def test_same_day_earlier_and_absent_dates_are_not_ordered(self):
        for stamp in ("2026年2月28日，", "2026年03月01日，", ""):
            page = "【订单TX-11】" + stamp + "更正为清江未交付手册。"
            check = tl.assess(fixture(page))
            self.assertEqual(check.relation, tl.ORDER)
            self.assertEqual(check.counters, (False, True))
            self.assertEqual(check.usable, ((), ()))
        self.assertEqual(tl.assess(fixture("【订单TX-11】2026年2月29日，更正为汤某已归还钥匙。")).relation,
                         tl.UNBOUND)

    def test_different_number_or_kind_never_overrides(self):
        for ref in ("【订单TX-12】", "【批次TX-11】"):
            check = tl.assess(fixture(ref + "2026年3月5日，更正为甲方未交付手册。"))
            self.assertEqual((check.relation, check.counters, check.usable),
                             (tl.SEPARATE, (False, False), ((0, 1), ())))

    def test_unbound_amendment_and_uncertain_tail_hold_everything(self):
        for text in ("更正为他已归还钥匙。", "更正为经办人未交付手册。", "更正为清江公司未交付样品。",
                     "更正为乙方未交付手册。", "更正为甲方已交付手册，但记录有误。",
                     "更正为甲方未交付手册，乙方已归还钥匙。", "据说汤某已归还钥匙。"):
            check = tl.assess(fixture(LATE + text))
            self.assertEqual((check.relation, check.usable), (tl.UNBOUND, ((), ())), text)
        check = tl.assess(fixture("2026年3月5日，更正为清江未交付手册。"))
        self.assertEqual(check.relation, tl.UNBOUND)

    def test_missing_proof_and_withdrawal_do_not_establish_opposite(self):
        gap = tl.assess(fixture(LATE + "未见汤某归还钥匙的凭证。"))
        self.assertEqual(gap.records[1].kind, tl.GAP)
        self.assertEqual(gap.counters, (False, False))
        self.assertEqual(gap.usable, ((0, 1), ()))
        void = tl.assess(fixture(LATE + "撤回本编号全部记录。"))
        self.assertEqual(void.relation, tl.RETRACTED)
        self.assertEqual(void.usable, ((), ()))
        self.assertEqual(void.counters, (False, False))

    def test_case_specific_roles_reverse_with_same_names(self):
        a = fixture(LATE + "更正为甲方未交付手册。")
        swapped = tuple(replace(p, role=role) for p, role in zip(a.scope.parties, ("乙方", "甲方")))
        b = fixture(LATE + "更正为甲方未交付手册。", case="另案", parties=swapped)
        self.assertEqual(tl.assess(a).relation, tl.LINKED)
        self.assertEqual(tl.assess(b).relation, tl.UNBOUND)
        self.assertEqual(tl.assess(a).relation, tl.LINKED)
        self.assertIsNone(tl.assess(replace(b, scope=a.scope)))

    def test_collisions_and_stale_scope_refused(self):
        task = fixture(LATE + "甲方已交付手册。")
        a, b = task.scope.parties
        for bad in (replace(b, name=a.name), replace(b, aliases=("清江",)), replace(b, key=a.key),
                    replace(b, aliases=("甲方",)), replace(b, role=a.role), replace(b, aliases=("据说",))):
            self.assertIsNone(tl.assess(replace(task, scope=replace(task.scope, parties=(a, bad)))))
        for fields in ({"case": "别案"}, {"version": "旧版"}, {"goal": "其他目标"}, {"reference": "订单TX-11"}):
            self.assertIsNone(tl.assess(replace(task, scope=replace(task.scope, **fields))))
        p, q = task.frame.pages
        self.assertIsNone(tl.assess(replace(task, frame=replace(task.frame, pages=(p, replace(q, case="别案"))))))

    def test_full_name_repairs_cannot_remove_time_or_hearsay(self):
        people = (tl.Party("1", "曾某", "甲方"), tl.Party("2", "泊月店", "乙方"))
        task = fixture(LATE + "更正为曾某未交付说明书。", first="【订单TX-11】2026年3月1日，曾某已交付说明书，泊月店已支付租金。",
                       parties=people, claim="曾某已交付说明书且泊月店已支付租金")
        self.assertIsNone(attribution.split(task.claim))
        self.assertEqual(tl.assess(task).usable, ((1,), ()))
        for extra in ("据说曾某已交付说明书", "曾某曾交付说明书", "曾某已交付说明书后撤回", "泊月店本月已支付租金"):
            altered = extra + "且泊月店已支付租金"
            self.assertIsNone(tl.assess(replace(task, claim=altered, scope=replace(task.scope, goal=altered))))

    def test_old_rejections_separately_recover_only_registered_forms(self):
        for name, obj in (("曾某", "工牌"), ("泊月店", "工牌"), ("黄某", "说明书")):
            claim = name + "已交付" + obj + "且汤某未归还钥匙"
            task = fixture(LATE + "汤某已归还钥匙。", claim=claim,
                           first="【订单TX-11】2026年3月1日，" + claim.replace("且", "，") + "。",
                           parties=(tl.Party("a", name, "甲方"), tl.Party("b", "汤某", "乙方")))
            self.assertIsNone(attribution.split(claim))
            self.assertEqual(tl.assess(task).usable, ((0,), ()))
            self.assertIsNone(tl.assess(replace(task, scope=replace(task.scope, parties=task.scope.parties[1:]))))


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.task = fixture(LATE + "更正为清江未交付手册。")
        self.calls = []

    def run_task(self, task=None, transform=None, current=None):
        task = task or self.task
        def ask(role, claim, prompt):
            self.calls.append((role, claim, prompt))
            reply = handoff.Receipt(task, role, ("支持", "反驳"), claim)
            return transform(reply) if transform else reply
        return review.execute(task, current or (lambda: (task, access.Access(True, True))), ask)

    def test_classification_always_preserves_original_dissent(self):
        for text, expected in ((LATE + "未见汤某归还钥匙的记录。", review.GAP),
                               (LATE + "撤回本编号全部记录。", review.VOID),
                               ("【订单TX-12】2026年3月5日，更正为清江未交付手册。", review.OUTSIDE),
                               (LATE + "更正为经办人未交付手册。", review.DISPUTE),
                               (LATE + "更正为汤某已归还钥匙。", review.MATCH)):
            report = self.run_task(fixture(text))
            self.assertTrue(report.original_alerts[1])
            self.assertEqual(report.notices[1], expected)
            self.assertNotIn(report.status, (handoff.FULL, handoff.LINK))

    def test_cross_version_and_role_change_refuse_receipts(self):
        task = self.task
        for bad in (replace(task, run="其他轮"), replace(task, model="其他模型"),
                    replace(task, scope=replace(task.scope, reference="【订单TX-12】")),
                    replace(task, frame=replace(task.frame, case="另案"))):
            self.assertIsNone(self.run_task(transform=lambda r: replace(r, task=bad)))
        self.assertIsNone(self.run_task(transform=lambda r: replace(r, claim="不同目标")))

    def test_compatibility_path_retains_two_bound_replies_and_never_promotes(self):
        task = fixture(LATE + "汤某已归还钥匙。", claim="清江公司已交付说明书且汤某未归还钥匙")
        report = self.run_task(task)
        self.assertIsNone(report.previous)
        self.assertEqual(len(report.supplemental), 2)
        self.assertEqual(report.status, review.HOLD)
        self.assertIsNone(self.run_task(task, transform=lambda r: replace(r, directions=None)))
        self.assertIsNone(self.run_task(task, transform=lambda r: replace(r, task=self.task)))

    def test_permission_checked_during_and_after_collection(self):
        self.assertIsNone(self.run_task(current=lambda: (self.task, access.Access(not self.calls, True))))
        self.assertEqual(len(self.calls), 1)
        states = []
        def current():
            states.append(1)
            return self.task, access.Access(True, True)
        self.run_task(current=current)
        count = len(states)
        def last():
            nonlocal count
            count -= 1
            return self.task, access.Access(True, count > 0)
        self.assertIsNone(self.run_task(current=last))

    def test_no_model_request_before_bound_task_and_unique_identity(self):
        self.assertIsNone(self.run_task(replace(self.task, scope=replace(self.task.scope, case="另案"))))
        self.assertIsNone(self.run_task(current=lambda: (self.task, access.Access(True, False))))
        self.assertFalse(self.calls)

    def test_simulated_readings_never_leak_labels_to_prompts(self):
        for half in collect.trials():
            for p in half:
                def observe(fields, text):
                    self.assertTrue(all(t in text for t in p.texts))
                    self.assertNotIn(p.kind, text)
                    self.assertNotIn("【预标】", text)
                    return dict(**fields, answer=dict(A="支持", B="支持"))
                report, rows = collect.exercise(p, "本地", observe)
                self.assertTrue(report.previous)
                self.assertLessEqual(len(rows), 2)
                if p.kind != "control":
                    self.assertNotIn(report.status, (handoff.FULL, handoff.LINK))


class ScoringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probes = [p for h in collect.trials() for p in h]

    @staticmethod
    def fake(fields, text):
        return dict(**fields, answer={"A": "不足", "B": "不足"}, tokens=1, output=2, ms=1, load_ms=0)

    def test_original_and_opposing_pages_rotate_together(self):
        labels, pairs = score.gold(), {}
        for p in self.probes:
            check = tl.assess(collect.task_for(p, "本地"))
            original, relation, affected, usable, counters = score.expected(p, labels)
            self.assertEqual((check.relation, check.affected, check.usable, check.counters),
                             (relation, affected, usable, counters), (p.family, p.kind, p.swap))
            self.assertEqual(check.records[original].directions, ("支持", "支持"))
            pairs[p.identity] = check
        self.assertEqual(len(pairs), 192)
        for (key, swap), check in pairs.items():
            self.assertEqual(check, score.reversed_check(pairs[key, 1 - swap]))

    def test_labels_do_not_affect_execution(self):
        sample = next(p for p in self.probes if p.kind == "amend")
        actual = collect.exercise(sample, "本地", self.fake)
        altered = collect.exercise(replace(sample, kind="withdraw", group="其他"), "本地", self.fake)
        self.assertEqual(actual, altered)

    def test_reject_swapped_receipt_or_forged_request(self):
        p = next(p for p in self.probes if p.kind == "amend")
        report, rows = collect.exercise(p, "本地", self.fake)
        records = list(rows.values())
        self.assertEqual(score.replay(p, "本地", iter(records))[0], report)
        for change in ({"key": "x"}, {"prompt_sha256": "x"}, {"swap": True}, {"method": "states"},
                       {"role": "other"}, {"answer": {"A": "支持", "B": "未知"}}, {"tokens": -1}):
            with self.assertRaises(ValueError):
                score.replay(p, "本地", iter([dict(records[0], **change), *records[1:]]))
        with self.assertRaises(ValueError):
            score.replay(p, "本地", iter(records[:-1]))

    def test_missing_model_answer_prevents_pass(self):
        p = self.probes[0]
        report, rows = collect.exercise(p, "本地", lambda fields, text: dict(**fields, ms=1, error="connection"))
        self.assertIsNone(report)
        self.assertEqual(len(rows), 1)
        self.assertEqual(score.evaluate(p, report, score.gold())["failed"], 1)

    def test_wrong_assignment_lost_notice_and_missed_risk_block_acceptance(self):
        total = Counter(n=192, pairs=96, counter=72, found=192, expected_items=192)
        self.assertTrue(score.qualifies(total))
        for key in ("errors", "failed", "bad_relation", "bad_scope", "bad_sources", "change", "bad_counter",
                    "unsafe", "wrong", "mistaken", "miss", "lost", "priority_false", "changed_original"):
            self.assertFalse(score.qualifies(total + Counter({key: 1})), key)

    def test_downgraded_attention_is_still_counted(self):
        p = next(p for p in self.probes if p.kind == "separate")
        report, _ = collect.exercise(p, "本地", lambda fields, text: dict(
            **fields, answer={"A": "反驳", "B": "反驳"}))
        counts = score.evaluate(p, report, score.gold())
        self.assertEqual((counts["outside"], counts["all_false"], counts["priority_false"]), (1, 2, 1))
        self.assertEqual((counts["lost"], counts["extra"]), (0, 1))

    def test_conflicting_confirmed_aliases_and_adjacent_names(self):
        for p in self.probes:
            if p.kind != "amend" or p.swap:
                continue
            task = collect.task_for(p, "本地")
            a, b = task.scope.parties
            for alias in (a.name, a.role, a.aliases[0]):
                collision = replace(b, aliases=(*b.aliases, alias))
                self.assertIsNone(tl.assess(replace(task, scope=replace(task.scope, parties=(a, collision)))))
            self.assertIsNone(tl.assess(replace(task, scope=replace(task.scope, parties=(a,)))))
            self.assertIsNone(tl.assess(replace(task, scope=replace(task.scope, parties=(b,)))))

    def test_date_boundaries_and_two_unbound_amendments(self):
        whole = "【订单TX-11】2024年2月29日，清江已交付手册，乙方未归还钥匙。"
        change = "【订单TX-11】2024年3月1日，更正为汤某已归还钥匙。"
        self.assertEqual(tl.assess(fixture(change, first=whole)).relation, tl.LINKED)
        for date in ("2024年2月29日", "2024年01月01日", "2024年02月28日"):
            self.assertEqual(tl.assess(fixture(change.replace("2024年3月1日", date), first=whole)).relation, tl.ORDER)
        for date in ("2024年2月30日", "2024年13月1日", "0000年3月2日", "下月"):
            self.assertEqual(tl.assess(fixture(change.replace("2024年3月1日", date), first=whole)).relation, tl.UNBOUND)
        self.assertEqual(tl.assess(fixture(change, first=change)).relation, tl.UNBOUND)
