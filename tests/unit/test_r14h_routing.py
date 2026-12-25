import unittest
from collections import Counter
from dataclasses import replace

from scripts.r14c import review
from scripts.r14d import panel
from scripts.r14g import handoff
from scripts.r14h import collect, routing, score


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.claim = "许某已交付账本且未退回钥匙"
        self.full = "许某已交付账本，但尚未退回钥匙。"
        self.no = "许某已交付账本，也已退回钥匙。"
        self.other = "许某已交付门卡。"
        self.left = "许某交付了账本。"
        self.right = "许某仍未退回钥匙。"
        self.good = review.Access(True, True)
        self.seen = []

    def task(self, a, b):
        frame = review.Frame("甲案", "版一", tuple(review.Page("甲案", "版一", t) for t in (a, b)))
        return panel.Task(frame, self.claim, "轮一", "模型甲")

    def run_trial(self, task, answers, current=None, alter=None, mode=routing.ADAPTIVE):
        def ask(role, claim, text):
            self.seen.append((role, claim, text))
            reply = handoff.Receipt(task, role, answers[role], claim)
            return alter(reply) if alter else reply

        return routing.execute(task, current or (lambda: (task, self.good)), ask, mode)

    def test_simple_agreement_stops_at_one(self):
        task = self.task(self.full, self.other)
        result = self.run_trial(task, {"single": ("支持", "不足")})
        self.assertEqual(result.status, handoff.FULL)
        self.assertEqual([r[0] for r in self.seen], ["single"])
        self.assertEqual(result.plan.pages[0].quote, self.full)

    def test_partial_and_unknown_always_split_even_if_model_prefers_support(self):
        for text, reason in ((self.left, routing.PART), ("许某若收到货款才交付账本。", routing.UNCOVERED)):
            task = self.task(text, self.other)
            result = self.run_trial(task, {"left": ("支持", "不足"), "right": ("支持", "不足")})
            self.assertEqual(result.plan.reason, reason)
            self.assertNotEqual(result.status, handoff.FULL)
            self.assertEqual([r.role for r in result.replies], ["left", "right"])
            self.assertEqual(result.items[0].evidence[0].quote, text)

    def test_separate_pages_stay_separate(self):
        for ref, expected in (("【批次P-44】", handoff.LINK), ("【订单P-44】", handoff.BLOCK), ("", handoff.MISSING)):
            task = self.task("【批次P-44】" + self.left, ref + self.right)
            result = self.run_trial(task, {"left": ("支持", "不足"), "right": ("不足", "支持")})
            self.assertEqual((result.status, result.prediction), (expected, ("不足", "不足")))

    def test_counter_check_without_disagreement_preserves_initial_signal(self):
        task = self.task(self.full, self.no)
        result = self.run_trial(task, {"single": ("支持", "反驳"), "review": ("不足", "支持")})
        self.assertEqual((result.changed, result.prediction), ((), ("支持", "反驳")))
        self.assertEqual(result.alerts, (False, True))
        self.assertIn("冲突", result.review_reason)

    def test_only_confirmed_disputed_positions_change_and_dissent_survives(self):
        task = self.task(self.full, self.other)
        result = self.run_trial(task, {"single": ("反驳", "支持"), "review": ("支持", "反驳")})
        self.assertEqual((result.prediction, result.changed), (("支持", "支持"), (0,)))
        self.assertEqual(result.alerts, (True, True))
        self.assertEqual(result.status, handoff.COUNTER)
        self.assertEqual(result.replies[0].directions, ("反驳", "支持"))
        first_prompt = self.seen[1][2]
        self.run_trial(task, {"single": ("不足", "不足"), "review": ("支持", "不足")})
        self.assertEqual(first_prompt, self.seen[-1][2])

    def test_model_rejection_leaves_dispute_for_human(self):
        result = self.run_trial(self.task(self.full, self.other),
                                {"single": ("不足", "不足"), "review": ("不足", "不足")})
        self.assertFalse(result.changed)
        self.assertEqual(len(result.replies), 2)
        self.assertIn("分歧", result.status)

    def test_unsafe_claim_is_held_without_model_call(self):
        for claim in ("许某未交付账本并退回钥匙", "许某已交付账本且李某已退回钥匙", "许某已交付账本且拟退回钥匙"):
            task = replace(self.task(self.full, self.other), claim=claim)
            result = self.run_trial(task, {})
            self.assertEqual((result.status, result.prediction, self.seen), (routing.HOLD, None, []))

    def test_failure_on_second_call_hides_first_reply(self):
        for task, answers in ((self.task(self.full, self.no), {"single": ("支持", "反驳"), "review": None}),
                              (self.task(self.left, self.right), {"left": ("支持", "不足"), "right": None})):
            self.assertIsNone(self.run_trial(task, answers))

    def test_wrong_task_role_claim_or_invalid_pair_cannot_be_used(self):
        task = self.task(self.full, self.other)
        for changes in (dict(role="right"), dict(claim="另一命题"), dict(task=replace(task, model="模型乙")),
                        dict(task=replace(task, run="轮二")), dict(directions=["支持", "不足"]),
                        dict(directions=("支持", "待定"))):
            self.assertIsNone(self.run_trial(task, {"single": ("支持", "不足")}, alter=lambda r: replace(r, **changes)))

    def test_mixed_case_stale_version_or_revocation_denies_output(self):
        task = self.task(self.full, self.other)
        for attr in (dict(case="乙案"), dict(version="版二")):
            wrong = replace(task.frame.pages[1], **attr)
            self.assertIsNone(self.run_trial(replace(task, frame=replace(task.frame, pages=(task.frame.pages[0], wrong))), {}))
        self.assertEqual(self.seen, [])
        for access in (review.Access(False, True), review.Access(True, False)):
            checks = iter([self.good, self.good, self.good, access])
            self.assertIsNone(self.run_trial(task, {"single": ("支持", "不足")}, lambda: (task, next(checks))))

    def test_frozen_trials_and_swap_symmetry(self):
        trials = sum(collect.trials(), [])
        self.assertEqual(len(trials), 144)
        counts = Counter(t.kind for t in trials)
        self.assertEqual([counts[k] for k in ("same", "different", "missing")], [8, 8, 8])
        for p in trials:
            a = routing.choose(p.claim, p.texts)
            b = routing.choose(p.claim, p.texts[::-1])
            self.assertEqual((a.reason, a.pages), (b.reason, b.pages[::-1]))

    def test_control_predictions_are_not_visible_to_route(self):
        trial = next(p for p in collect.trials()[0] if p.kind == "partial")

        def run(whole):
            def observe(fields, text):
                value = whole if fields["role"] == "single" else "不足"
                return dict(**fields, answer={"A": value, "B": value})

            results, calls, rows = collect.exercise(trial, "模型甲", observe)
            self.assertEqual(set(calls["adaptive"]), {"left", "right"})
            self.assertEqual(len(rows), 3)
            return results["adaptive"]

        self.assertEqual(run("支持"), run("反驳"))


class ReplayTests(unittest.TestCase):
    def fake(self, p, correct):
        labels = score.gold()[p.claim]

        def observe(fields, text):
            index = {"left": 1, "right": 2}.get(fields["role"], 0)
            pair = tuple(labels[t][index] for t in p.texts) if correct else ("不足", "不足")
            return dict(**fields, answer=dict(zip("AB", pair, strict=True)), ms=2, tokens=10, output=4, load_ms=0)

        return collect.exercise(p, "模型甲", observe)

    def summary(self, correct):
        group = {p.identity: (p, *self.fake(p, correct)) for half in collect.trials() for p in half}
        return score.summarize(group, score.gold())

    def test_always_insufficient_is_exact_for_sixty_pairs_and_misses_all_counters(self):
        result = self.summary(False)
        for counts in result["totals"].values():
            self.assertEqual((counts["n"], counts["exact"], counts["miss"]), (144, 60, 54))
            self.assertEqual((counts["uncovered"], counts["alert_miss"]), (20, 6))
        self.assertFalse(result["qualifies"])

    def test_perfect_answers_only_recheck_the_twenty_four_conflicts(self):
        result = self.summary(True)
        totals = result["totals"]
        self.assertEqual([totals[m]["calls"] for m in collect.MODES], [144, 288, 240])
        self.assertEqual(result["requests"], 456)
        self.assertTrue(result["qualifies"])
        counts = totals["adaptive"]
        self.assertEqual((counts["exact"], counts["review"], counts["changed"]), (144, 24, 0))
        self.assertEqual((counts["full"], counts["extra"], counts["link"]), (24, 120, 8))
        self.assertEqual((counts["ms_sum"], counts["tokens_sum"]), (480, 2400))

    def test_gate_requires_all_conditions_even_when_accuracy_improves(self):
        split = Counter(exact=100, false_support=2, miss=1, extra=110, calls=200)
        adaptive = Counter(dict(split, calls=180, exact=110))
        self.assertTrue(score.qualifies(split, adaptive))
        for key in ("miss", "extra", "wrong_full", "wrong_link", "calls", "false_support"):
            self.assertFalse(score.qualifies(split, adaptive + Counter({key: 1})), key)

    def test_replay_checks_review_presence_order_and_prompt_digest(self):
        p = next(p for p in collect.trials()[0] if p.kind == "conflict")
        results, calls, rows = self.fake(p, True)
        raw = list(rows.values())
        self.assertEqual(raw[-1]["role"], "review")
        self.assertEqual(score.replay(p, "模型甲", iter(raw)), (results, calls, rows))
        for stream in (raw[:-1], raw[::-1], raw[:-1] + [dict(raw[-1], prompt_sha256="changed")]):
            with self.assertRaises(ValueError):
                score.replay(p, "模型甲", iter(stream))

    def test_failed_recheck_counts_as_error_and_never_uses_base_answer(self):
        p = next(p for p in collect.trials()[0] if p.kind == "conflict")
        _, _, rows = self.fake(p, True)
        fail = dict(rows["review"], error="connection")
        for key in ("tokens", "output", "answer", "load_ms"):
            fail.pop(key)
        results, calls, records = score.replay(p, "模型甲", iter([*list(rows.values())[:-1], fail]))
        truth = tuple(score.gold()[p.claim][t] for t in p.texts)
        item = score.evaluate(p, results["adaptive"], calls["adaptive"], records, truth)
        self.assertIsNone(item["report"])
        self.assertEqual((item["counts"]["failed"], item["counts"]["exact"], item["counts"]["miss"]), (1, 0, 1))
