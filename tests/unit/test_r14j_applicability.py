import unittest
from collections import Counter
from dataclasses import replace
from unittest.mock import patch

from scripts.r14c import review
from scripts.r14d import panel
from scripts.r14g import handoff
from scripts.r14h import routing
from scripts.r14i import attribution
from scripts.r14j import anchors, applicability as app, collect, score


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.keys = app.keys_for(attribution.split("陶某已领取票据且尹某未归还钥匙"))

    def test_polarity_is_not_an_input_to_either_extractor(self):
        opposite = app.keys_for(attribution.split("陶某未领取票据且尹某已归还钥匙"))
        text = "陶某已领取票据，尹某仍未归还钥匙。"
        self.assertEqual(self.keys, opposite)
        self.assertEqual(app.prompt(self.keys, text), app.prompt(opposite, text))
        self.assertEqual(app.check(self.keys, text), app.check(opposite, text))
        for state, yes, no in ((app.DONE, "支持", "反驳"), (app.NOT_DONE, "反驳", "支持"),
                               (app.ABSENT, "不足", "不足"), (None, None, None)):
            self.assertEqual((app.direction(state, True), app.direction(state, False)), (yes, no))

    def test_candidate_must_match_all_fields_of_one_action(self):
        for text in ("陶某已归还钥匙，尹某已领取票据。", "钥匙尚未由陶某归还，尹某已归还钱包。",
                     "尹某已收回钥匙。", "陶某已领取票据，田某没有归还钥匙。"):
            page = app.check(self.keys, text)
            self.assertEqual(page.findings[1].state, app.ABSENT, text)
        page = app.check(self.keys, "钥匙尚未由尹某归还，陶某已领取票据。")
        self.assertEqual([x.state for x in page.findings], [app.DONE, app.NOT_DONE])
        self.assertEqual(page.findings[1].action.source, "钥匙尚未由尹某归还")

    def test_no_inference_from_condition_absent_record_or_plan(self):
        for text in ("陶某已领取票据，若获批准尹某才归还钥匙。", "陶某已领取票据，未见尹某归还钥匙的记录。",
                     "尹某已领取票据，准备归还钥匙。", "尹某已领取票据，未查到归还钥匙的凭证。"):
            finding = app.check(self.keys, text).findings[1]
            self.assertEqual((finding.scope, finding.state), (app.GAP, app.ABSENT), text)
            self.assertEqual(finding.action.actor, "尹某")

    def test_unclear_material_is_unknown_instead_of_explicit_absence(self):
        for text in ("钥匙由尹某归还。", "尹某没有归还钥匙，尹某已归还钥匙。", "尹某已归还钥匙原件。",
                     "该公司已归还钥匙。", "尹某昨日归还了钥匙。", "陶某称尹某已经归还钥匙。"):
            finding = app.check(self.keys, text).findings[1]
            self.assertEqual((finding.scope, finding.state), (app.UNKNOWN, None), text)

    def test_literal_anchor_rejects_cross_actor_condition_and_fragment_assembly(self):
        parts = attribution.split("陶某已领取票据且尹某未归还钥匙")
        self.assertTrue(anchors.anchored("钥匙尚未由尹某归还，陶某领取了票据。", parts))
        for quote in ("陶某已领取票据，傅某未归还钥匙。", "陶某已领取票据，未见尹某归还钥匙的凭证。",
                      "陶某已领取收据，尹某未归还钥匙。", "陶某已领取票据，尹某已归还钥匙。",
                      "陶某已领取票据，未归还钥匙。", "陶某已领取票据，尹某未归还钥匙，后已归还。"):
            self.assertFalse(anchors.anchored(quote, parts), quote)

    def test_routing_is_symmetric_and_independent_of_answer(self):
        a, b = app.check(self.keys, "陶某尚未领取票据。"), app.check(self.keys, "尹某已签收名片。")
        self.assertTrue(app.needs_reading((a, b)))
        self.assertTrue(app.needs_reading((b, a)))
        self.assertFalse(app.needs_reading((app.check(self.keys, "陶某已领取票据，尹某已归还钥匙。"), b)))


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.a = "陶某已领取票据，尹某未归还钥匙。"
        self.b = "尹某已签收旧信。"
        self.access = review.Access(True, True)
        pages = tuple(review.Page("甲案", "一版", t) for t in (self.a, self.b))
        self.task = panel.Task(review.Frame("甲案", "一版", pages), "陶某已领取票据且尹某未归还钥匙", "本轮", "本机")
        self.asked = []

    def run_task(self, task=None, alter=None, current=None, reverse=False):
        task = task or self.task

        def ask(i, keys, text):
            self.asked.append((i, text))
            states = (app.DONE, app.NOT_DONE) if i == 0 else (app.ABSENT, app.ABSENT)
            receipt = app.Reading(task, i, keys, states)
            return alter(receipt) if alter else receipt

        return app.execute(task, current or (lambda: (task, self.access)), ask, reverse=reverse)

    def test_one_page_only_and_order_restored_after_reading(self):
        result = self.run_task(reverse=True)
        self.assertEqual([i for i, _ in self.asked], [1, 0])
        self.assertNotIn(self.a, self.asked[0][1])
        self.assertNotIn(self.b, self.asked[1][1])
        self.assertEqual((result.prediction, result.status), (("支持", "不足"), handoff.FULL))

    def test_source_recheck_never_promotes_dissent_and_honors_revocation(self):
        result = self.run_task()
        self.assertEqual(anchors.checked_status(self.task, result.items, lambda: (self.task, self.access)), handoff.FULL)
        decision = iter([self.access, review.Access(True, False)])
        self.assertIsNone(anchors.checked_status(self.task, result.items, lambda: (self.task, next(decision))))
        self.assertIsNone(anchors.checked_status(self.task, result.items[::-1], lambda: (self.task, self.access)))
        task = replace(self.task, frame=replace(self.task.frame, pages=self.task.frame.pages[::-1]))
        self.assertIsNone(anchors.checked_status(task, result.items, lambda: (task, self.access)))
        disputed = self.run_task(alter=lambda r: replace(r, states=(app.DONE, app.DONE)) if not r.position else r)
        self.assertEqual(anchors.checked_status(self.task, disputed.items, lambda: (self.task, self.access)), handoff.COUNTER)

    def test_counter_dissent_is_retained_even_when_program_says_supported(self):
        result = self.run_task(alter=lambda r: replace(r, states=(app.DONE, app.DONE)) if not r.position else r)
        self.assertEqual((result.prediction[0], result.alerts[0], result.status), ("反驳", True, handoff.COUNTER))
        self.assertEqual(result.items[1].evidence[0].checked, "支持")
        self.assertEqual(result.items[1].evidence[0].reported, "反驳")

    def test_receipt_and_task_fail_closed(self):
        for changes in (dict(position=False), dict(position=1), dict(task=replace(self.task, run="上轮")),
                        dict(keys=()), dict(states=("未做",)), dict(states=["未做", "未做"]),
                        dict(states=("不足", "支持"))):
            self.assertIsNone(self.run_task(alter=lambda r: replace(r, **changes)))
        self.assertIsNone(self.run_task(alter=lambda r: None if r.position == 1 else r))
        for change in (dict(case="另案"), dict(version="旧版")):
            a, b = self.task.frame.pages
            frame = replace(self.task.frame, pages=(a, replace(b, **change)))
            self.assertIsNone(self.run_task(task=replace(self.task, frame=frame)))

    def test_revocation_at_final_display_and_unsupported_claim(self):
        for access in (review.Access(False, True), review.Access(True, False)):
            checks = iter([self.access] * 5 + [access])
            self.assertIsNone(self.run_task(current=lambda: (self.task, next(checks))))
        self.asked.clear()
        result = self.run_task(task=replace(self.task, claim="乐某没有签署说明书且尹某已退回名牌"))
        self.assertEqual((result.status, self.asked), (routing.HOLD, []))

    def test_different_references_cannot_be_combined(self):
        for ref, status in (("【批次M-10】", handoff.LINK), ("【批次M-11】", handoff.BLOCK), ("", handoff.MISSING)):
            a, b = self.task.frame.pages
            pages = replace(a, text="【批次M-10】陶某已领取票据。"), replace(b, text=ref + "尹某未归还钥匙。")
            task = replace(self.task, frame=replace(self.task.frame, pages=pages))
            result = self.run_task(task, lambda r: replace(r, states=(app.ABSENT, app.NOT_DONE) if r.position
                                                         else (app.DONE, app.ABSENT)))
            self.assertEqual((result.status, result.prediction), (status, ("不足", "不足")))

    def test_invalid_json_duplicate_state_and_untrusted_response(self):
        reply = dict(model="test", done=True, done_reason="stop", prompt_eval_count=2, eval_count=2, load_duration=0)
        for raw in ('{"A":"未做","A":"已做","B":"未说明"}', '{"A":"反驳","B":"未做"}', '{}'):
            with patch.object(collect.exp.local, "api", return_value=dict(reply, response=raw)):
                self.assertEqual(collect.observe("test", "虚构", "states")["error"], "invalid")
        with patch.object(collect.exp.local, "api", return_value=dict(reply, remote_model="remote")):
            with self.assertRaises(RuntimeError):
                collect.observe("test", "虚构", "states")

    def test_trials_are_independent_and_balanced(self):
        halves = collect.trials()
        self.assertEqual(list(map(len, halves)), [84, 84])
        self.assertEqual(set(Counter(p.kind for half in halves for p in half).values()), {24})
        tasks = [collect.task_for(p, "本机") for half in halves for p in half]
        self.assertEqual(len({t.frame.case for t in tasks}), 12)
        self.assertEqual(len({t.run for t in tasks}), 168)


class ReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trials = sum(collect.trials(), [])
        cls.marks = score.gold()

    def simulate(self, p, perfect=True):
        truth = [self.marks[p.claim][t] for t in p.texts]
        parts = attribution.split(p.claim)

        def request(fields, text):
            role = fields["role"]
            if fields["method"] == "states":
                labels = truth["AB".index(role[-1])][1:]
                values = [app.ABSENT if v == "不足" or not perfect else
                          app.DONE if (v == "支持") == part.done else app.NOT_DONE
                          for part, v in zip(parts, labels, strict=True)]
            else:
                j = {"left": 1, "right": 2}.get(role, 0)
                values = [t[j] if perfect else "不足" for t in truth]
            return dict(**fields, answer=dict(zip("AB", values, strict=True)), tokens=10, output=3, load_ms=0, ms=1)

        return collect.exercise(p, "本机", request)

    def test_perfect_does_not_pass_strict_improvement_gate(self):
        group = {p.identity: (p, *self.simulate(p)) for p in self.trials}
        result = score.summarize(group, self.marks)
        self.assertEqual(result["selected"], {"separate": 96, "previous": 72})
        for counts in result["totals"].values():
            self.assertEqual((counts["exact"], counts["counter"], counts["missing"]), (168, 54, 72))
        self.assertFalse(result["qualifies"])
        self.assertEqual(result["faults"]["escaped"], 0)
        self.assertEqual(result["faults"]["wrong_agreement"], 0)
        self.assertGreater(result["faults"]["disputed"], 0)

    def test_unknown_everywhere_is_not_an_automatic_success(self):
        group = {p.identity: (p, *self.simulate(p, False)) for p in self.trials}
        result = score.summarize(group, self.marks)
        for counts in result["totals"].values():
            self.assertEqual((counts["exact"], counts["miss"]), (82, 54))
        self.assertGreater(result["faults"]["wrong_agreement"], 0)
        self.assertFalse(result["qualifies"])

    def test_fault_injection_exposes_concordant_error_without_mutating_report(self):
        p = next(p for p in self.trials if p.kind == "actor" and p.family == 1)
        _, results, _, _ = self.simulate(p)
        original = results["separate"]
        i = next(i for i, t in enumerate(p.texts) if self.marks[p.claim][t][1:] == ("支持", "不足"))
        replies = list(original.replies)
        replies[i] = replace(replies[i], states=(app.DONE, app.DONE))
        items = app.compare(attribution.split(p.claim), original.pages, replies)
        self.assertEqual(handoff.status(items), handoff.DISAGREE)
        wrong = replace(original, replies=tuple(replies), items=items)
        counts = score.errors_with_bad_rules(wrong, tuple(self.marks[p.claim][t] for t in p.texts))
        self.assertEqual(counts["wrong_proposal"], 1)
        protected = anchors.probe(wrong, tuple(self.marks[p.claim][t] for t in p.texts))
        self.assertEqual((protected["wrong"], protected["blocked"], protected["remaining"]), (1, 1, 0))
        self.assertEqual((counts["escaped"], counts["lost_model_counter"], counts["altered_reading"]), (0, 0, 0))
        self.assertEqual(original.replies[i].states[1], app.ABSENT)

    def test_replay_rejects_wrong_schema_prompt_and_extra_mislabeled_values(self):
        p = next(p for p in self.trials if p.kind == "object")
        trial = self.simulate(p)
        rows = list(trial[-1].values())
        self.assertEqual(score.replay(p, "本机", iter(rows)), trial)
        for changes in (dict(method="pages"), dict(prompt_sha256="wrong"), dict(answer={"A": "支持", "B": "不足"}),
                        dict(answer={"A": "未做", "B": "未说明", "C": "已做"})):
            altered = [dict(row, **changes) if row["method"] == "states" else row for row in rows]
            with self.assertRaises(ValueError):
                score.replay(p, "本机", iter(altered))

    def test_no_fallback_when_selected_branch_fails(self):
        p = next(p for p in self.trials if p.kind == "gap" and p.swap == 0)
        rows = list(self.simulate(p)[-1].values())
        bad = next(r for r in rows if r["role"] == "page_B")
        for key in ("answer", "tokens", "output", "load_ms"):
            bad.pop(key)
        bad["error"] = "connection"
        selected, results, calls, _ = score.replay(p, "本机", iter(rows))
        self.assertEqual(selected, "separate")
        self.assertIsNotNone(results["previous"])
        self.assertIsNone(results["adaptive"])
        self.assertEqual(calls["adaptive"], ["page_A", "page_B"])

    def test_gate_blocks_lost_alert_or_regression_despite_net_improvement(self):
        old = Counter(exact=100, missing=72, missing_counter=9)
        new = Counter(exact=110, missing=72, missing_counter=5)
        self.assertTrue(score.qualifies(old, new, Counter(), Counter()))
        self.assertFalse(score.qualifies(old, new, Counter(lost_true=1), Counter()))
        for key in ("miss", "alert_false", "unsafe", "wrong_full", "wrong_link", "changed", "extra", "false_support"):
            self.assertFalse(score.qualifies(old, new + Counter({key: 1}), Counter(), Counter()), key)
