import unittest
from collections import Counter
from dataclasses import replace

from scripts.r14c import review
from scripts.r14d import panel
from scripts.r14g import handoff
from scripts.r14i import attribution
from scripts.r14l import collect, context, review as local, score


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.parts = attribution.split("袁某已退回信封且张某未领取文具")

    def parse(self, quote):
        return context.locate(quote, self.parts)

    def test_direct_clause_survives_unrelated_limits(self):
        for tail in ("张某计划领取文具", "张某若获批准才领取文具", "张某称未领取文具",
                     "未查到张某领取文具的记录", "文具由张某领取", "张某是否领取文具尚不清楚",
                     "张某已领取文具盒", "据说张某未领取文具"):
            page = self.parse("袁某已退回信封，" + tail + "。")
            self.assertTrue(page.supports((0,)), tail)
            self.assertFalse(page.supports((1,)))
            self.assertFalse(page.counter)
            self.assertEqual(page.clauses[1].kind, context.LIMITED)

    def test_limited_statement_cannot_be_borrowed_or_extended(self):
        page = self.parse("张某称未领取文具。信封已由袁某退回。")
        self.assertTrue(page.supports((0,)))
        self.assertFalse(page.supports((0, 1)))
        for quote in ("张某称未领取文具，袁某已退回信封。", "据说张某未领取文具并退回信封。",
                      "若张某未领取文具，袁某已退回信封。", "袁某已退回信封。未领取文具。"):
            self.assertTrue(self.parse(quote).problem, quote)

    def test_same_target_limits_are_not_discarded(self):
        for tail in ("袁某否认已退回信封", "未查到袁某退回信封的记录", "袁某称已退回信封",
                     "袁某已退回信封", "袁某已退回信封原件"):
            page = self.parse("袁某已退回信封。" + tail + "。")
            self.assertFalse(page.supports((0,)), tail)
            self.assertEqual(page.findings[0].direction, context.CONFLICT)

    def test_correction_keeps_both_offsets_and_unaffected_action(self):
        quote = "【交接单Z-35】袁某已退回信封，张某未领取文具。更正为张某领取了文具。"
        page = self.parse(quote)
        self.assertEqual([quote[c.start:c.end] for c in page.clauses],
                         ["袁某已退回信封", "张某未领取文具", "更正为张某领取了文具"])
        self.assertTrue(page.supports((0,)))
        self.assertFalse(page.supports((1,)))
        self.assertEqual(page.findings[1].clauses, (1, 2))
        self.assertTrue(page.findings[1].counter)
        self.assertEqual(page.findings[1].direction, context.CONFLICT)

    def test_conflicting_order_never_decides_truth(self):
        for quote in ("张某已领取文具，张某未领取文具。", "张某未领取文具。张某已领取文具。"):
            page = self.parse(quote)
            self.assertFalse(page.supports((1,)))
            self.assertTrue(page.counter)
            self.assertEqual(page.findings[1].direction, context.CONFLICT)

    def test_unbound_change_retraction_and_unknown_tail_block_whole_page(self):
        for tail in ("更正为冯某已退回信封", "更正为袁某已退回样书", "后查有误", "上句不实",
                     "撤回以上说明", "张某系代为签署", "但此说法尚需核实", "更正见另页",
                     "另附相关材料", "前述情况仅供假设", "其已领取文具", "。"):
            page = self.parse("袁某已退回信封，张某未领取文具。" + tail + "。")
            self.assertTrue(page.problem, tail)
            self.assertFalse(any(page.supports((j,)) for j in (0, 1)))

    def test_bounded_grammar_unsupported_claims_and_empty_requests(self):
        self.assertIsNone(attribution.split("泊月店已退还货款且已签署收条"))
        self.assertIsNone(attribution.split("曾某已交付电池且已交付书包"))
        self.assertIsNone(attribution.split("袁某已退回说明书且已领取印章"))
        self.assertIsNone(context.locate("袁某已退回信封。", None))
        for quote in ("", "袁某已退回信封。" * 6, "文" * 101, " 袁某已退回信封。"):
            self.assertTrue(self.parse(quote).problem)
        page = self.parse("袁某已退回信封。")
        for invalid in ((), (-1,), (2,), (False,)):
            self.assertFalse(page.supports(invalid))

    def test_syntax_and_case_local_binding(self):
        left = "袁某已退回信封，未领取文具。"
        a = context.locate(left, attribution.split("袁某已退回信封且未领取文具"))
        b = self.parse(left)
        self.assertTrue(a.supports((0, 1)))
        self.assertFalse(b.supports((1,)))
        self.assertEqual(a.clauses[1].action.inherited_from, 0)


class TaskTests(unittest.TestCase):
    def setUp(self):
        pages = tuple(review.Page("甲案", "一版", t) for t in ("阮某已交付电池，阮某称已交付书包。", "阮某已支付油费。"))
        self.task = panel.Task(review.Frame("甲案", "一版", pages), "阮某已交付电池且已交付书包", "轮一", "本地")
        self.calls = []

    def run_case(self, task=None, transform=None, current=None, reverse=False):
        active = task or self.task

        def ask(role, claim, text):
            self.calls.append(role)
            answer = handoff.Receipt(active, role, ("支持", "不足"), claim)
            return transform(answer) if transform else answer

        return local.execute(active, current or (lambda: (active, review.Access(True, True))), ask,
                             reverse_parts=reverse)

    def test_partial_cannot_become_whole_on_model_agreement(self):
        report = self.run_case(reverse=True)
        self.assertEqual(self.calls, ["right", "left"])
        self.assertEqual(report.requested, ((0, 1), ()))
        self.assertTrue(report.pages[0].supports((0,)))
        self.assertFalse(report.pages[0].supports((0, 1)))
        self.assertNotIn(report.status, local.PROPOSALS)
        self.assertEqual(report.baseline.original.prediction, ("支持", "不足"))

    def test_hidden_counter_retained_despite_two_positive_answers(self):
        a, b = self.task.frame.pages
        a = replace(a, text="阮某已交付电池，已交付书包。更正为阮某未交付电池。")
        task = replace(self.task, frame=replace(self.task.frame, pages=(a, b)))
        report = self.run_case(task)
        self.assertEqual(report.alerts, (True, False))
        self.assertNotIn(report.status, local.PROPOSALS)
        self.assertTrue(report.pages[0].supports((1,)))

    def test_both_receipts_bound_and_authorized(self):
        for bad in ({"role": "single"}, {"claim": "其他事项"}, {"directions": None},
                    {"task": replace(self.task, run="过期")}, {"task": replace(self.task, model="另一模型")},
                    {"task": replace(self.task, frame=replace(self.task.frame, version="二版"))},
                    {"task": replace(self.task, frame=replace(self.task.frame, case="另案"))}):
            self.assertIsNone(self.run_case(transform=lambda x: replace(x, **bad)))
        self.calls.clear()
        self.assertIsNone(self.run_case(current=lambda: (self.task, review.Access(not self.calls, True))))
        self.assertEqual(len(self.calls), 1)

    def test_final_access_check_and_refusal_to_call(self):
        count = []
        def current():
            count.append(None)
            return self.task, review.Access(True, True)
        self.run_case(current=current)
        remaining = len(count)
        def revoke():
            nonlocal remaining
            remaining -= 1
            return self.task, review.Access(True, remaining > 0)
        self.assertIsNone(self.run_case(current=revoke))
        self.calls.clear()
        task = replace(self.task, claim="阮某计划领取礼品")
        self.assertFalse(self.run_case(task).pages)
        self.assertFalse(self.calls)

    def test_every_path_keeps_original_alerts(self):
        halves = collect.trials()
        self.assertEqual([len(h) for h in halves], [96, 96])
        for half in halves:
            for p in half:
                def fake(fields, text):
                    return dict(**fields, answer={"A": "反驳", "B": "不足"})
                report, rows = collect.exercise(p, "本地", fake)
                self.assertLessEqual(len(rows), 2)
                self.assertTrue(report.alerts[0])
                self.assertNotIn(report.status, local.PROPOSALS)


class ScoreTests(unittest.TestCase):
    def test_additional_withdrawal_and_cross_subject_probes(self):
        for line in collect.DATA.read_text(encoding="utf-8").splitlines()[1:]:
            _, claim, a, b, full, limited, leading, opposite, amended, conflict, void, other, codes = line.split("|")
            parts = attribution.split(claim)
            for quote in (full + "另行声明整份记录无效。", "仅作假设。" + full,
                          limited + "上文全部撤回。", leading + "上述内容尚待核实。",
                          amended + "更正范围另见附件。", "据称" + full, "如果审批通过，" + full,
                          "【交接单B-11】" + full + "【交接单C-12】" + other):
                page = context.locate(quote, parts)
                self.assertFalse(page.supports((0,)) or page.supports((1,)), quote)
            for j, part in enumerate(parts):
                reverse = part.actor + ("未" if part.done else "已") + part.verb + part.obj
                page = context.locate(full + "更正为" + reverse + "。", parts)
                self.assertTrue(page.counter)
                self.assertFalse(page.supports((j,)))
                self.assertTrue(page.supports((1 - j,)))
                other_actor = "裴某" + ("未" if part.done else "已") + part.verb + part.obj
                ambiguous = context.locate(full + "更正为" + other_actor + "。", parts)
                self.assertTrue(ambiguous.problem)
                self.assertFalse(ambiguous.supports((0,)) or ambiguous.supports((1,)))

    def test_unique_citation_cases_and_separate_controls(self):
        marks = score.gold()
        self.assertEqual(len(marks), 96)
        result = score.citations(marks)
        self.assertEqual(result["totals"]["n"], 288)
        self.assertEqual(result["totals"]["valid"], 72)
        self.assertEqual(result["totals"]["counter"], 36)
        self.assertEqual(result["totals"]["wrong"], 0)
        self.assertTrue(result["qualifies"])
        self.assertEqual(result["by_kind"]["correction"]["recovered"], 12)

    def test_disputed_and_retracted_are_not_a_forced_answer(self):
        self.assertEqual(score.target("支缺"), "不足")
        self.assertEqual(score.target("反缺"), "反驳")
        self.assertIsNone(score.target("争支"))
        self.assertIsNone(score.target("停停"))
        self.assertEqual(score.evaluate(None, ("支支", "停停"))["deferred"], 1)
        failed = score.evaluate(None, ("支支", "缺缺"))
        self.assertEqual((failed["scored"], failed["failed"], failed["exact"]), (1, 1, 0))

    def test_improving_location_is_not_enough_for_acceptance(self):
        total = Counter(n=192, scored=120, found=100, old_found=80)
        self.assertTrue(score.qualifies(total))
        for key in ("errors", "failed", "lost", "wrong", "miss", "false", "promoted",
                    "unsafe", "lost_alert", "unsafe_item"):
            self.assertFalse(score.qualifies(total + Counter({key: 1})), key)
        self.assertFalse(score.qualifies(total + Counter(old_found=20)))

    def test_replay_requires_all_roles_and_exact_prompt(self):
        p = next(p for p in collect.trials()[0] if p.kind == "correction")
        def fake(fields, text):
            return dict(**fields, answer={"A": "支持", "B": "不足"}, tokens=1, output=2, load_ms=0, ms=1)
        result, rows = collect.exercise(p, "本地", fake)
        records = list(rows.values())
        self.assertEqual(score.replay(p, "本地", iter(records))[0], result)
        for change in ({"prompt_sha256": "x"}, {"swap": True}, {"method": "states"},
                       {"role": "late"}, {"answer": {"A": "支持", "B": "大概"}}, {"tokens": -1}):
            with self.assertRaises(ValueError):
                score.replay(p, "本地", iter([dict(records[0], **change), *records[1:]]))
        with self.assertRaises(ValueError):
            score.replay(p, "本地", iter(records[:-1]))

    def test_each_support_is_checked_in_its_own_source(self):
        p = next(p for p in collect.trials()[0] if p.kind == "correction")
        def fake(fields, text):
            return dict(**fields, answer={"A": "支持", "B": "支持"})
        result, _ = collect.exercise(p, "本地", fake)
        truth = tuple(score.gold()[p.claim, t][1] for t in p.texts)
        metrics = score.evaluate(result, truth)
        self.assertEqual((metrics["requested"], metrics["valid"], metrics["invalid"]), (4, 1, 3))
        self.assertEqual((metrics["found"], metrics["wrong"], metrics["miss"]), (1, 0, 0))
        self.assertEqual(metrics["deferred"], 1)
        self.assertEqual(metrics["full"], 0)

    def test_cannot_hide_an_alert_on_other_page(self):
        p = next(p for p in collect.trials()[0] if p.kind == "opposed")
        def fake(fields, text):
            return dict(**fields, answer={"A": "支持", "B": "支持"})
        result, _ = collect.exercise(p, "本地", fake)
        truth = tuple(score.gold()[p.claim, t][1] for t in p.texts)
        self.assertEqual(result.alerts, tuple("反" in t for t in truth))
        self.assertNotIn(result.status, local.PROPOSALS)

    def test_incorrectly_bound_correction_blocks_remaining_page(self):
        parts = attribution.split("邓某已领取材料且已交付单据")
        for text in ("邓某已领取材料，已交付单据。更正为邓某尚未退回材料。",
                     "邓某已领取材料，已交付单据。更正为未领取材料。",
                     "邓某已领取材料，已领取材料。更正为邓某未领取材料。",
                     "邓某已领取材料，已交付单据。更正为邓某未领取材料，但是否属实待核。"):
            page = context.locate(text, parts)
            self.assertTrue(page.problem, text)
            self.assertFalse(page.supports((1,)))

    def test_integrity_failure_cannot_fall_back_to_half_answer(self):
        p = next(p for p in collect.trials()[0] if p.kind == "leading")
        def fake(fields, text):
            if fields["role"] == "right":
                return dict(**fields, error="connection", ms=1)
            return dict(**fields, answer={"A": "支持", "B": "不足"}, ms=1)
        result, _ = collect.exercise(p, "本地", fake)
        self.assertIsNone(result)
