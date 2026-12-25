import unittest
from collections import Counter
from dataclasses import replace

from scripts.r14c import review
from scripts.r14d import panel
from scripts.r14g import handoff
from scripts.r14h import routing
from scripts.r14i import attribution, policy
from scripts.r14k import collect, score, source, verification as check


class LocationTests(unittest.TestCase):
    def setUp(self):
        self.parts = attribution.split("田某已领取票据且已归还铁盒")

    def test_offsets_include_reference_and_inherited_actor(self):
        quote = "【订单AB-23】田某已领取票据并归还铁盒，另已支付借款。"
        page = source.locate(quote, self.parts)
        self.assertEqual(page.positions, (0, 1))
        self.assertEqual([quote[x.start:x.end] for x in page.spans],
                         ["田某已领取票据", "归还铁盒", "另已支付借款"])
        self.assertEqual(page.spans[1].inherited_from, page.spans[0].start)
        self.assertTrue(page.supports((0, 1)))

    def test_full_stop_and_passive_need_new_actor(self):
        quote = "铁盒已由田某归还。田某领取了票据。"
        self.assertEqual(source.locate(quote, self.parts).positions, (1, 0))
        for quote in ("田某已领取票据。已归还铁盒。", "票据已由田某领取，已归还铁盒。",
                      "田某未领取票据并归还铁盒。", "田某已领取票据，归还铁盒。"):
            self.assertIsNone(source.locate(quote, self.parts), quote)

    def test_mismatched_actor_action_object_and_negative(self):
        for tail in ("黄某已归还铁盒", "田某已签收铁盒", "田某已归还钥匙"):
            page = source.locate("田某已领取票据，" + tail + "。", self.parts)
            self.assertTrue(page.supports((0,)))
            self.assertFalse(page.supports((0, 1)))
            self.assertEqual(page.directions[1], "不足")
        page = source.locate("田某已领取票据，铁盒尚未由田某归还。", self.parts)
        self.assertEqual(page.directions, ("支持", "反驳"))

    def test_object_is_not_hearsay_and_unresolved_name_stays_unresolved(self):
        self.assertTrue(source.locate("田某已领取票据，田某已归还铁盒。", self.parts).supports((0, 1)))
        self.assertTrue(source.locate("田某已开具收据。", self.parts))
        for text in ("据田某已领取票据。", "据说田某已领取票据。", "朱某称田某已领取票据。"):
            self.assertIsNone(source.locate(text, self.parts))
        self.assertIsNone(attribution.split("田某已领取说明书且已归还铁盒"))

    def test_unparsed_material_cannot_be_ignored(self):
        for text in ("田某已领取票据，若获批准才归还铁盒。", "田某已归还铁盒，田某未归还铁盒。",
                     "田某已领取票据原件。", "田某未领取票据了。", "田某已领取票据。该公司已归还铁盒。",
                     "田某已领取票据，未见归还铁盒的记录。", "田某已领取票据，但该说法存疑。",
                     "田某已领取票据。田某已归还铁盒。田某已交付钥匙。田某已寄出样衣。",
                     "田某已领取票据，，已归还铁盒。", "田某已领取票据。。"):
            self.assertIsNone(source.locate(text, self.parts), text)

    def test_scope_requires_both_parses_and_symmetry(self):
        claim = "田某已领取票据且已归还铁盒"
        for a, b, want in (("田某已领取票据。", "胡某已归还铁盒。", True),
                           ("田某已领取票据。", "田某未归还铁盒。", False),
                           ("田某已领取票据。", "田某已归还铁盒。", False),
                           ("田某已领取票据。", "胡某或许已归还铁盒。", False)):
            for texts in ((a, b), (b, a)):
                plan = attribution.choose(claim, texts)
                pages = tuple(source.locate(text, self.parts) for text in texts)
                self.assertEqual(check.eligible(plan, pages), want)
                self.assertFalse(check.eligible(plan, pages[::-1]))


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.task = self.make("罗某已领取手册，周某已退回印章。", "罗某已寄出鞋盒。")
        self.calls = []

    @staticmethod
    def make(a, b):
        pages = tuple(review.Page("本案", "一版", t) for t in (a, b))
        return panel.Task(review.Frame("本案", "一版", pages), "罗某已领取手册且已退回印章", "轮一", "本地")

    def run_case(self, answers, task=None, change=None, current=None):
        task = task or self.task

        def ask(role, claim, text):
            self.calls.append((role, claim, text))
            receipt = handoff.Receipt(task, role, answers[role], claim)
            return change(receipt) if change else receipt

        return check.execute(task, current or (lambda: (task, review.Access(True, True))), ask)

    def test_blind_review_keeps_dissent_and_never_promotes(self):
        result = self.run_case({"single": ("反驳", "不足"), "review": ("不足", "不足")})
        self.assertEqual(result.original.prediction, ("不足", "不足"))
        self.assertEqual(result.original.changed, (0,))
        self.assertEqual(result.original.alerts, (True, False))
        self.assertEqual(result.status, handoff.COUNTER)
        self.assertEqual([x[0] for x in self.calls], ["single", "review"])
        for role, claim, text in self.calls:
            self.assertEqual(claim, self.task.claim)
            for page in self.task.frame.pages:
                self.assertIn(page.text, text)
        result = self.run_case({"single": ("支持", "不足"), "review": ("支持", "不足")})
        self.assertEqual(result.status, handoff.DISAGREE)
        self.assertFalse(result.original.changed)

    def test_agreement_needs_no_second_request(self):
        result = self.run_case({"single": ("不足", "不足")})
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(result.status, handoff.PARTIAL)

    def test_wrong_case_round_role_claim_credential_or_payload_fails(self):
        task = self.task
        for bad in ({"task": replace(task, run="别轮")}, {"task": replace(task, model="别的模型")},
                    {"task": replace(task, frame=replace(task.frame, case="另一案"))},
                    {"role": "left"}, {"claim": "别的命题"}, {"directions": ("好", "不足")},
                    {"directions": None}):
            self.assertIsNone(self.run_case({"single": ("不足", "不足")}, change=lambda r: replace(r, **bad)))
        self.calls.clear()
        self.assertIsNone(self.run_case({}, current=lambda: (task, review.Access(True, False))))
        self.assertFalse(self.calls)

    def test_revoked_during_review(self):
        def current():
            return self.task, review.Access(len(self.calls) < 2, True)
        self.assertIsNone(self.run_case({"single": ("支持", "不足"), "review": ("不足", "不足")},
                                       current=current))

    def test_whole_receipt_and_page_rebinding_refused(self):
        task = self.make("罗某已领取手册并退回印章。", "罗某已寄出鞋盒。")
        result = self.run_case({"single": ("支持", "不足")}, task)
        self.assertEqual(result.status, handoff.FULL)
        self.assertEqual(result.strict, check.HOLD)
        old = result.original
        for bad in (replace(old, replies=()), replace(old, replies=(replace(old.replies[0], task=self.task),)),
                    replace(old, prediction=("不足", "支持")), replace(old, task=self.task)):
            self.assertIsNone(check.verify(bad, lambda: (bad.task, review.Access(True, True))))

    def test_same_reference_only_and_original_quotes_bound(self):
        for ref, expected in (("AB-23", handoff.LINK), ("AB-24", handoff.BLOCK)):
            task = self.make("【订单AB-23】罗某已领取手册。", f"【订单{ref}】罗某已退回印章。")
            checked = self.run_case({"left": ("支持", "不足"), "right": ("不足", "支持")}, task)
            self.assertEqual(checked.status, expected)
            if ref == "AB-23":
                old = checked.original
                a, b = old.items
                bad = replace(a, evidence=(replace(a.evidence[0], quote="其他来源"), a.evidence[1]))
                self.assertIsNone(check.verify(replace(old, items=(bad, b)), lambda: (task, review.Access(True, True))))

    def test_different_claim_unsupported_and_authorization_before_display(self):
        result = self.run_case({}, replace(self.task, claim="罗某拟寄出印章"))
        self.assertFalse(result.original.replies)
        self.assertFalse(self.calls)
        good = self.run_case({"single": ("不足", "不足")})
        self.assertIsNone(check.verify(good.original, lambda: (self.task, review.Access(False, True))))

    def test_frozen_cases_share_only_same_question(self):
        halves = collect.trials()
        self.assertEqual([len(h) for h in halves], [96, 96])
        for half in halves:
            for p in half:
                def observe(fields, text):
                    return dict(**fields, answer={"A": "不足", "B": "不足"})
                results, calls, rows = collect.exercise(p, "本地", observe)
                self.assertTrue(all(results.values()))
                self.assertEqual(len(rows), len(set(sum(calls.values(), []))))
                self.assertTrue(all(len(v) <= 2 for v in calls.values()))
                self.assertEqual(calls["previous"] != calls["candidate"], p.kind in ("left", "right"))


class ScoringTests(unittest.TestCase):
    def test_combinations_are_unique_and_include_partial_and_counterexamples(self):
        checks = score.citations(score.gold())
        keys = {(d["claim"], d["text"], d["indices"]) for d in checks["details"]}
        self.assertEqual(len(keys), 288)
        self.assertEqual(checks["totals"]["valid"], 120)
        self.assertEqual(checks["totals"]["wrong"], 0)
        self.assertEqual(checks["by_kind"]["hard"]["held"], 12)
        self.assertTrue(checks["qualifies"])

    def test_error_in_a_second_source_blocks_full_suggestion(self):
        task = ExchangeTests.make("罗某已领取手册，罗某已退回印章。", "周某已退回印章。")
        access = lambda: (task, review.Access(True, True))
        plan = attribution.choose(task.claim, tuple(p.text for p in task.frame.pages))
        # 模拟上游两方都将周某动作归给罗某，第一段仍足以证明整句。
        other = replace(plan.pages[1], directions=("不足", "支持"))
        plan = replace(plan, pages=(plan.pages[0], other))
        replies = tuple(handoff.Receipt(task, role, ("支持", value), part.text)
                        for role, part, value in zip(("left", "right"), plan.parts, ("不足", "支持"), strict=True))
        items = policy.items_for(plan, replies)
        proposed = routing.Result(task, plan, replies, ("支持", "不足"), (False, False),
                                  handoff.status(items), items=items)
        result = check.verify(proposed, access)
        self.assertEqual(result.original.status, handoff.FULL)
        self.assertEqual(result.status, check.HOLD)
        self.assertEqual(result.original.replies, replies)

    def test_when_model_fails_no_other_strategy_is_substituted(self):
        p = next(p for p in collect.trials()[0] if p.kind == "left")
        def observe(fields, text):
            if fields["role"] == "single":
                return dict(**fields, error="connection", ms=1)
            return dict(**fields, answer={"A": "不足", "B": "不足"})
        results, calls, rows = collect.exercise(p, "本地", observe)
        self.assertIsNotNone(results["previous"])
        self.assertIsNone(results["candidate"])
        self.assertEqual(calls["candidate"], ["single"])
        truth = tuple(score.gold()[p.claim, t] for t in p.texts)
        counts = score.evaluate(p, None, truth, calls["candidate"], rows)["counts"]
        self.assertEqual((counts["exact"], counts["failed"]), (0, 1))

    def test_replay_requires_actual_role_prompt_and_response(self):
        p = next(p for p in collect.trials()[0] if p.kind == "left")
        def observe(fields, text):
            return dict(**fields, answer={"A": "不足", "B": "不足"}, tokens=1, output=1, ms=0, load_ms=0)
        _, _, rows = collect.exercise(p, "本地", observe)
        records = list(rows.values())
        score.replay(p, "本地", iter(records))
        for change in ({"prompt_sha256": "wrong"}, {"swap": True}, {"role": "wrong"},
                       {"answer": {"A": "支持", "B": "未知"}}, {"tokens": -1}):
            with self.assertRaises(ValueError):
                score.replay(p, "本地", iter([dict(records[0], **change), *records[1:]]))
        with self.assertRaises(ValueError):
            score.replay(p, "本地", iter(records[:-1]))

    def test_improvement_cannot_hide_safety_regression(self):
        old = Counter(n=192, exact=100)
        new = Counter(n=192, exact=101)
        self.assertTrue(score.qualifies(old, new, 0))
        self.assertFalse(score.qualifies(old, new, 1))
        self.assertFalse(score.qualifies(old, old, 0))
        for key in (*score.NO_INCREASE, "failed", "alert_miss", "wrong_full", "wrong_link"):
            self.assertFalse(score.qualifies(old, new + Counter({key: 1}), 0), key)

    def test_wrong_whole_suggestion_detected_even_if_other_passage_correct(self):
        p = next(p for p in collect.trials()[0] if p.kind == "full")
        truth = tuple(score.gold()[p.claim, t] for t in p.texts)
        results, calls, rows = collect.exercise(p, "本地", lambda fields, text: dict(
            **fields, answer={"A": "支持", "B": "支持"}, tokens=1, ms=1))
        old = replace(results["previous"], status=handoff.FULL)
        self.assertEqual(score.evaluate(p, old, truth, calls["previous"], rows)["counts"]["wrong_full"], 1)
