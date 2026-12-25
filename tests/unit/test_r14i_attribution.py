import unittest
from collections import Counter
from dataclasses import replace

from scripts.r14c import review
from scripts.r14d import panel
from scripts.r14g import handoff
from scripts.r14h import routing
from scripts.r14i import attribution, collect, policy, score


class AttributionTests(unittest.TestCase):
    same = "孙某已领取公章且未退回钥匙"
    joint = "孙某已领取公章且田某未退回钥匙"

    def test_same_source_changes_with_case_goal(self):
        quote = "孙某已领取公章，田某尚未退回钥匙。"
        for claim, expected in ((self.same, ("支持", "不足")), (self.joint, ("支持", "支持"))):
            page = attribution.check(attribution.split(claim), quote)
            self.assertEqual(page.directions, expected)
            self.assertEqual([a.actor for a in page.actions], ["孙某", "田某"])
            self.assertEqual(page.actions[1].source, "田某尚未退回钥匙")
            self.assertFalse(page.actions[1].done)

    def test_reversed_passive_and_wrong_actor_cannot_refute(self):
        quote = "钥匙已由田某退回，孙某领取了公章。"
        for claim, expected in ((self.same, "不足"), (self.joint, "反驳")):
            page = attribution.check(attribution.split(claim), quote)
            self.assertEqual(page.directions, ("支持", expected))
            self.assertEqual(page.actions[0].actor, "田某")

    def test_negative_first_or_different_actors_never_imply_shared_negation(self):
        self.assertIsNone(attribution.split("孙某未签收图册并退回钥匙"))
        self.assertIsNone(attribution.split("孙某已签收图册并田某退回钥匙"))
        self.assertEqual(attribution.check(attribution.split(self.joint),
                                          "孙某已领取公章，但未退回钥匙。").directions, ("支持", "不足"))
        self.assertEqual(attribution.check(attribution.split(self.same),
                                          "公章已由孙某领取，但未退回钥匙。").directions, (None, None))

    def test_same_action_can_have_two_different_actors(self):
        parts = attribution.split("张某已签署协议且李某未签署协议")
        self.assertEqual(attribution.check(parts, "李某尚未签署协议，张某已签署协议。").directions, ("支持", "支持"))
        self.assertEqual(attribution.check(parts, "张某已签署协议。").directions, ("支持", "不足"))
        self.assertIsNone(attribution.split("张某已签署协议且张某未签署协议"))

    def test_condition_and_missing_proof_do_not_establish_either_polarity(self):
        for claim in (self.same, "孙某已领取公章并退回钥匙"):
            for tail in ("未见退回钥匙的记录", "尚未查到退回钥匙的凭证", "如果验收通过才退回钥匙",
                         "准备退回钥匙", "钥匙退回情况待核实"):
                page = attribution.check(attribution.split(claim), "孙某已领取公章，" + tail + "。")
                self.assertEqual(page.directions, ("支持", "不足"), tail)
                self.assertIsNone(page.actions[1].done)

    def test_alias_agent_compound_condition_or_uncertain_time_go_to_human(self):
        for text in ("孙某已领取公章，其尚未退回钥匙。", "孙某已领取公章，代理人林某已退回钥匙。",
                     "孙某已领取公章，若获批准才退回钥匙但已退回。",
                     "孙某已领取公章，孙某称田某未退回钥匙。", "孙某已领取公章，次日退回了钥匙。",
                     "孙某已领取公章，尚未查到未退回钥匙的记录。", "孙某已领取公章，钥匙由孙某退回。"):
            self.assertIn(None, attribution.check(attribution.split(self.same), text).directions, text)
        for claim in ("春明公司已交付主机且明公司未签收主机", "甲方已交付主机且孙某已签收主机",
                      "张某代理孙某已领取公章且田某未退回钥匙", "该厂已签收木板且星某未交付收据"):
            self.assertIsNone(attribution.split(claim), claim)

    def test_existing_complex_examples_keep_covered_items(self):
        before, after = set(), set()
        for line in collect.previous.DATA.read_text(encoding="utf-8").splitlines()[1:]:
            fields = line.split("|")
            claim, text, labels = fields[1], fields[-2], fields[-1]
            for choose, known in ((routing.choose, before), (attribution.choose, after)):
                page = choose(claim, (text, text)).pages[0]
                if None not in page.directions:
                    known.add(text)
                    self.assertEqual(page.directions, tuple({"支": "支持", "反": "反驳", "缺": "不足"}[v]
                                                           for v in labels[1:]))
        self.assertTrue(before < after)
        self.assertGreaterEqual(len(after), 6)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.yes = "孙某已领取公章，田某未退回钥匙。"
        self.no = "孙某已领取公章，田某已退回钥匙。"
        self.other = "孙某已签收样品。"
        self.access = review.Access(True, True)

    def task(self, a, b):
        frame = review.Frame("甲案", "版一", tuple(review.Page("甲案", "版一", t) for t in (a, b)))
        return panel.Task(frame, AttributionTests.joint, "轮一", "模型甲")

    def run_case(self, task, answers, mode="selective", current=None, alter=None, reverse=False):
        def ask(role, claim, text):
            receipt = handoff.Receipt(task, role, answers[role], claim)
            return alter(receipt) if alter else receipt

        return policy.execute(task, current or (lambda: (task, self.access)), ask, mode, reverse_parts=reverse)

    def test_factual_conflict_still_alerts_even_when_reread_skipped(self):
        task = self.task(self.yes, self.no)
        answers = {"single": ("支持", "反驳"), "review": ("反驳", "反驳")}
        old, new = (self.run_case(task, answers, m) for m in ("bound", "selective"))
        self.assertEqual((len(old.replies), len(new.replies)), (2, 1))
        self.assertEqual(old.prediction, new.prediction)
        self.assertEqual((new.status, new.alerts), (handoff.COUNTER, (False, True)))
        self.assertEqual(new.plan.pages[1].quote, self.no)

    def test_disagreement_even_in_conflict_rechecks_only_unsupported_position(self):
        task = self.task(self.yes, self.no)
        result = self.run_case(task, {"single": ("支持", "支持"), "review": ("不足", "反驳")})
        self.assertEqual(result.changed, (1,))
        self.assertEqual(result.prediction, ("支持", "反驳"))
        self.assertEqual(result.status, handoff.COUNTER)
        self.assertEqual(result.replies[0].directions, ("支持", "支持"))
        rejected = self.run_case(task, {"single": ("支持", "支持"), "review": ("支持", "支持")})
        self.assertEqual((rejected.changed, rejected.alerts), ((), (False, True)))

    def test_corrected_error_never_becomes_uncontested_support(self):
        result = self.run_case(self.task(self.yes, self.other),
                               {"single": ("不足", "不足"), "review": ("支持", "不足")})
        self.assertEqual(result.prediction, ("支持", "不足"))
        self.assertIn("分歧", result.status)

    def test_cross_page_ids_and_reverse_order(self):
        for ref, expected in (("【批次F-01】", handoff.LINK), ("【批次F-02】", handoff.BLOCK), ("", handoff.MISSING)):
            task = self.task("【批次F-01】孙某已领取公章。", ref + "田某尚未退回钥匙。")
            answers = {"focus_left": ("支持", "不足"), "focus_right": ("不足", "支持")}
            result = self.run_case(task, answers, "focused", reverse=True)
            self.assertEqual(result.prediction, ("不足", "不足"))
            self.assertEqual(result.status, expected)
            self.assertEqual(result.items[1].claim, "田某未退回钥匙")

    def test_bad_task_receipt_failed_response_or_revocation_hides_draft(self):
        task = self.task(self.yes, self.no)
        answers = {"single": ("不足", "不足"), "review": ("支持", "反驳")}
        for change in (dict(role="right"), dict(claim="另一命题"), dict(task=replace(task, run="轮二")),
                       dict(directions=("不足", "待核")), dict(directions=None)):
            self.assertIsNone(self.run_case(task, answers, alter=lambda r: replace(r, **change) if r.role == "review" else r))
        for denial in (review.Access(False, True), review.Access(True, False)):
            checks = iter([self.access] * 5 + [denial])
            self.assertIsNone(self.run_case(task, answers, current=lambda: (task, next(checks))))
        for change in (dict(case="乙案"), dict(version="版二")):
            page = replace(task.frame.pages[1], **change)
            self.assertIsNone(self.run_case(replace(task, frame=replace(task.frame, pages=(task.frame.pages[0], page))), {}))

    def test_no_request_for_unsafe_claim_and_no_partial_or_wrong_scope_draft(self):
        task = self.task("孙某已领取公章。", "田某未退回钥匙。")
        self.assertEqual(self.run_case(replace(task, claim="孙某已领取公章且其未退回钥匙"), {}).status, routing.HOLD)
        self.assertIsNone(self.run_case(task, {"left": ("支持", "不足"), "right": None}))
        self.assertIsNone(self.run_case(task, {"left": ("支持", "不足")}, alter=lambda r: replace(r, role="focus_left")))

    def test_new_corpus_uses_two_distinct_cases_per_family(self):
        trials = sum(collect.trials(), [])
        self.assertEqual(len(trials), 216)
        self.assertEqual(set(Counter(p.kind for p in trials).values()), {24})
        tasks = [collect.task_for(p, "甲") for p in trials]
        self.assertEqual(len({t.frame.case for t in tasks}), 24)
        self.assertEqual(len({t.run for t in tasks}), 216)
        for p in trials:
            self.assertEqual(attribution.choose(p.claim, p.texts).pages,
                             attribution.choose(p.claim, p.texts[::-1]).pages[::-1])


class EvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trials = sum(collect.trials(), [])
        cls.marks = score.gold()

    def exercise(self, p, perfect=True):
        truth = [self.marks[p.claim][t] for t in p.texts]

        def answer(fields, text):
            role = fields["role"].removeprefix("focus_")
            column = {"left": 1, "right": 2}.get(role, 0)
            directions = [t[column] if perfect else "不足" for t in truth]
            return dict(**fields, answer=dict(zip("AB", directions, strict=True)),
                        tokens=10, ms=3, output=4, load_ms=0)

        return collect.exercise(p, "测试", answer)

    def test_perfect_replay_counts_only_distinct_requests_and_keeps_both_cohorts(self):
        group = {p.identity: (p, *self.exercise(p)) for p in self.trials}
        result = score.summarize(group, self.marks)
        totals = result["totals"]
        self.assertEqual([totals[m]["calls"] for m in policy.MODES], [240, 360, 312, 312])
        self.assertEqual([totals[m]["exact"] for m in policy.MODES], [144, 216, 216, 216])
        self.assertEqual((result["requests"], result["changes"]["skipped"]), (552, 48))
        self.assertEqual(result["gates"], dict(coverage=True, selective=True, focused=False))
        self.assertEqual(totals["selective"]["rule_wrong"], 0)
        self.assertEqual(totals["selective"]["counter"], 96)
        self.assertNotIn("baseline", result["cohorts"]["joint"])
        self.assertEqual(result["cohorts"]["single"]["bound"]["covered"], 288)

    def test_constant_insufficient_cannot_pass_or_inflate_joint_accuracy(self):
        group = {p.identity: (p, *self.exercise(p, False)) for p in self.trials}
        result = score.summarize(group, self.marks)
        self.assertFalse(result["gates"]["selective"])
        self.assertEqual(result["totals"]["selective"]["exact"], 72)
        self.assertEqual(result["totals"]["selective"]["miss"], 96)
        self.assertEqual(result["totals"]["selective"]["alert_miss"], 0)
        self.assertEqual(result["cohorts"]["joint"]["selective"]["exact"], 0)

    def test_equal_totals_do_not_permit_loss_at_a_different_position(self):
        before = dict(alerts=(True, False), prediction=None, roles=["single", "review"])
        after = dict(alerts=(False, True), prediction=None, roles=["single"])
        changes = score.transitions(before, after, (("反驳",), ("反驳",)))
        self.assertEqual(changes["lost_true"], 1)
        totals = {"bound": Counter(calls=2, tokens_sum=20), "selective": Counter(calls=1, tokens_sum=10),
                  "focused": Counter()}
        sample = {"single": {"baseline": Counter(), "bound": Counter(covered=1)}}
        self.assertTrue(score.decisions(totals, sample, Counter())["selective"])
        self.assertFalse(score.decisions(totals, sample, changes)["selective"])

    def test_malformed_or_misplaced_review_never_replays(self):
        p = next(p for p in self.trials if p.kind == "joint_conflict")
        result, calls, rows = self.exercise(p)
        raw = list(rows.values())
        self.assertEqual(score.replay(p, "测试", iter(raw)), (result, calls, rows))
        for altered in (raw[:-1], raw[::-1], [dict(raw[0], key="another"), raw[-1]],
                        [raw[0], dict(raw[1], prompt_sha256="altered")]):
            with self.assertRaises(ValueError):
                score.replay(p, "测试", iter(altered))

    def test_old_cases_retain_existing_coverage(self):
        replay = score.old_cases()
        self.assertEqual((replay["lost"], replay["wrong"]), (0, 0))
        self.assertGreater(replay["covered"], replay["previous"])
