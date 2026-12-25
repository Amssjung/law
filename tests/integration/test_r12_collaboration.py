"""R12。仅用虚构材料，验证整轮失效、重新分析和本人的跨轮复验。"""
import io
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.accounts.models import AuditEvent
from apps.practice import analysis, skills, team_analysis as team
from apps.practice.models import (
    AnalysisRun as Run, AnalysisStep as Step, FactStatement, Issue, ReviewMemoryUse, SkillSuggestion,
)
from tests.integration import test_ai8_team, test_ai9_memory
from tests.integration.test_ai2_analysis import Scenario


@override_settings(MODEL_BACKEND="fixture")
class Recalculation(Scenario, TestCase):
    review = test_ai8_team.TeamTests.review

    def setUp(self):
        super().setUp()
        self.start["mode"] = "team"

    def test_material_replaced_after_review_blocks_late_summary_and_forces_fresh_read(self):
        action = self.review()
        old = self.latest()
        positions = ["retain"] * len(old["report"]["objections"]) + ["supplement"]
        self.post(dict(action, positions=positions))
        late = analysis.claim()
        self.assertEqual(late.name, analysis.SUMMARY)
        new_id = self.upload("甲新版", "2026-03-04 已收到第二批货物。", previous=self.key)
        self.assertFalse(analysis.settle(late))
        stale = self.latest()
        self.assertEqual(stale["status"], Run.STALE)
        self.assertFalse({"report", "branches", "summary", "reading"} & stale.keys())
        self.assertFalse(Step.objects.filter(run_id=old["id"], result__isnull=False).exists())
        self.post(dict(action, positions=positions), 409)
        self.assertEqual(self.post(self.start)["status"], Run.STALE)
        call_command("run_worker", "--once", stdout=io.StringIO())
        self.start.update(request_id=str(uuid4()), material_id=new_id)
        start = self.begin()
        self.assertNotEqual(start["id"], old["id"])
        self.assertFalse(analysis.execute(late))
        for _ in start["steps"][:-1]:
            self.assertTrue(analysis.execute(analysis.claim()))
        state = self.latest()
        self.assertEqual(state["status"], Run.REVIEW)
        self.assertIsNone(analysis.claim())
        self.assertNotIn("summary", state)
        self.assertNotIn(str(self.key), state["report"]["versions"])
        self.assertEqual(state["report"]["versions"][str(new_id)], 2)
        self.assertIn("2026-03-04", state["branches"]["fact_extract"][0]["support_quote"])
        self.post(dict(action, positions=positions), 409)
        self.post(dict(action="review", run_id=start["id"], revision=state["revision"]))
        self.assertTrue(analysis.execute(analysis.claim()))
        self.assertEqual(set(self.latest()["summary"]["positions"]), {"pending"})
        self.assertEqual(AuditEvent.objects.filter(action="analysis.complete").count(), 1)
        self.assertFalse(FactStatement.objects.exists() or SkillSuggestion.objects.exists())

    def test_issue_change_mid_comparison_rejects_old_job_even_after_new_round(self):
        issue = Issue.objects.create(matter_id=self.mid, title="原争点")
        start = self.begin()
        tickets = [analysis.claim() for _ in start["steps"][:-2]]
        for ticket in reversed(tickets):
            self.assertTrue(analysis.execute(ticket))
            self.assertNotIn("report", self.latest())
        compare = analysis.claim()
        self.assertEqual(compare.name, team.COMPARE)
        self.assertTrue(analysis.inputs(compare))
        Issue.objects.filter(pk=issue.pk).update(record_version=2, title="修正后争点")
        self.start["request_id"] = str(uuid4())
        action = self.review()
        self.assertFalse(analysis.settle(compare))
        self.assertEqual(Run.objects.get(pk=start["id"]).status, Run.STALE)
        self.assertEqual(self.latest()["report"]["issues"][0]["title"], "修正后争点")
        self.post(action)
        self.assertTrue(analysis.execute(analysis.claim()))
        self.assertEqual(self.latest()["status"], Run.COMPLETE)

    def test_index_keeps_uncited_opposition_separate_from_human_choices(self):
        draft = skills._fixture_drafts
        with patch.object(skills, "_fixture_drafts", side_effect=lambda name, pages, *_: draft(name, pages[:1], "", "")):
            action = self.review()
        report = self.latest()["report"]
        n = len(report["objections"])
        self.assertTrue(n and report["counterpoints"])
        positions = ["pending"] * (n - 1) + ["retain"] + ["supplement"] * len(report["counterpoints"])
        self.post(dict(action, positions=positions))
        self.assertTrue(analysis.execute(analysis.claim()))
        result = self.latest()
        index = result["summary"]["review"]
        self.assertEqual(result["report"], report)
        self.assertEqual(index["opposed"], [i for i, r in enumerate(report["objections"], 1) if not r["cited"]])
        self.assertTrue(index["opposed"])
        self.assertEqual(index["retain"], [n])
        self.assertEqual(index["supplement"], list(range(n + 1, len(positions) + 1)))
        self.assertEqual(index["pending"], list(range(1, n)))
        self.assertEqual(self.post(dict(action, positions=positions))["summary"], result["summary"])

    def test_omitting_positions_keeps_every_item_pending(self):
        self.post(self.review())
        self.assertTrue(analysis.execute(analysis.claim()))
        state = self.latest()
        count = sum(len(state["report"][k]) for k in ("objections", "counterpoints"))
        self.assertEqual(state["summary"]["review"]["pending"], list(range(1, count + 1)))


@override_settings(MODEL_BACKEND="fixture")
class PersonalReview(TestCase):
    def setUp(self):
        self.case = test_ai9_memory.MemoryTests()
        self.case.client = self.client
        self.case.setUp()
        source = self.case.complete()
        self.body = dict(self.case.pref, scope="feedback", code="acceptance",
                         run=source["id"], revision=source["revision"])
        self.row = self.case.request(self.body, local=True)[0]

    def evaluate(self, run, outcome, version=0, status=200):
        body = dict(action="assess", id=self.row["id"], revision=self.row["revision"],
                    run=run["id"], run_revision=run["revision"], outcome=outcome, outcome_revision=version)
        result = self.case.request(body, local=True, status=status)
        if result:
            return next(r for r in result if r["id"] == self.row["id"])

    def test_unopened_later_round_must_be_rechecked_before_showing_assessment(self):
        case = self.case
        issue = Issue.objects.create(matter_id=case.mid, title="待核争点")
        case.start.update(mode="team", request_id=str(uuid4()))
        case.post(test_ai8_team.TeamTests.review(case))
        self.assertTrue(analysis.execute(analysis.claim()))
        later = case.latest()
        self.evaluate(later, "repeated")
        Issue.objects.filter(pk=issue.pk).update(record_version=2)
        visible = case.request(local=True)[0]
        self.assertTrue(visible["valid"])  # 基础来源轮次不依赖争点，后续多角色轮次依赖。
        self.assertEqual(visible["assessments"], [])
        self.assertEqual(Run.objects.get(pk=later["id"]).status, Run.COMPLETE)
        self.assertEqual(visible["recurrence"]["answered"], 0)
        self.evaluate(later, "helped", 1, 409)

    def test_explicit_denominator_edit_clear_and_withdrawal(self):
        case = self.case
        runs = [case.complete() for _ in range(5)]
        for run, value in zip(runs, ("repeated", "not_repeated", "helped", "irrelevant")):
            row = self.evaluate(run, value)
        self.assertEqual(row["recurrence"], dict(repeated=1, not_repeated=1, answered=2,
                                                helped=1, irrelevant=1, unrated=1))
        self.assertEqual([r["run"] for r in row["assessments"]], [r["id"] for r in runs])
        self.assertFalse(case.request(local=True, headers=case.host.auth("demo-lawyer")))
        corrected = self.evaluate(runs[0], "not_repeated", 1)
        self.assertEqual(corrected["recurrence"]["repeated"], 0)
        self.evaluate(runs[0], "repeated", 1, 409)
        cleared = self.evaluate(runs[0], "", 2)
        self.assertEqual(cleared["recurrence"]["answered"], 1)
        cleared = self.evaluate(runs[1], "", 1)
        self.assertEqual(cleared["recurrence"]["answered"], 0)
        self.assertEqual(cleared["recurrence"]["unrated"], 3)
        self.assertNotIn("recurrence", case.latest()["reading"])
        removed = case.action(self.row, "withdraw", local=True)[0]
        self.assertNotIn("recurrence", removed)
        self.assertFalse(removed["assessments"])
        self.assertNotIn("reading", case.latest())
        self.evaluate(runs[2], "repeated", 1, 404)
        case.action(removed, "delete", local=True)
        self.assertFalse(ReviewMemoryUse.objects.exists())

    def test_shared_pages_do_not_share_focus_seal_or_permission_checks(self):
        case = self.case
        materials = Run.objects.get(pk=self.row["source"]).snapshot["materials"]
        other = next(pk for pk, *_ in materials if pk != case.key)
        ids = []
        for key, choice in ((case.key, "retain"), (case.key, "supplement"), (other, "retain")):
            case.start.update(mode="team", material_id=key, request_id=str(uuid4()))
            action = test_ai8_team.TeamTests.review(case)
            report = case.latest()["report"]
            size = len(report["objections"]) + len(report["counterpoints"])
            case.post(dict(action, positions=[choice] * size))
            self.assertTrue(analysis.execute(analysis.claim()))
            ids.append(case.latest()["id"])
        with (patch.object(analysis, "_snapshot", wraps=analysis._snapshot) as snapshots,
              patch.object(analysis, "active_actor", wraps=analysis.active_actor) as actor):
            row = case.request(local=True)[0]
        self.assertEqual([item["run"] for item in row["assessments"]], ids)
        self.assertEqual(snapshots.call_count, 3)  # 基础来源、相同焦点的两轮、另一焦点。
        self.assertEqual(actor.call_count, 4)
        Step.objects.filter(run_id=ids[1], name=team.COMPARE).update(result={})
        row = case.request(local=True)[0]
        self.assertEqual([item["run"] for item in row["assessments"]], [ids[0], ids[2]])

    def test_multiple_prompts_share_validation_but_not_answers(self):
        case = self.case
        second = case.request(dict(self.body, code="date"), local=True)[0]
        run = case.complete()
        self.evaluate(run, "repeated")
        with patch.object(analysis, "_validate", wraps=analysis._validate) as check:
            rows = {r["id"]: r for r in case.request(local=True)}
        self.assertEqual(check.call_count, 2)
        self.assertEqual(rows[second["id"]]["recurrence"]["answered"], 0)
        self.assertEqual(rows[self.row["id"]]["recurrence"]["answered"], 1)
        paused = next(r for r in case.action(self.row, "pause", local=True) if r["id"] == self.row["id"])
        self.assertNotIn("recurrence", paused)
        resumed = next(r for r in case.action(paused, "resume", local=True) if r["id"] == self.row["id"])
        self.assertEqual(resumed["recurrence"]["answered"], 0)
        self.assertFalse(resumed["assessments"])
        self.assertNotIn("recurrence", case.request(case.pref)[0])
