"""R5。仅用虚构案卷和真实事务检查协同交接、异议及个人复验。"""
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import AuditEvent, TeamMembership
from apps.practice import analysis, review_cards, team_analysis as team
from apps.practice.models import (
    AnalysisRun as Run, AnalysisStep as Step, FactStatement, Issue, MaterialPage,
    ReviewMemory, ReviewMemoryUse, SkillSuggestion,
)
from tests.integration import test_ai8_team, test_ai9_memory
from tests.integration.test_ai2_analysis import Scenario


@override_settings(MODEL_BACKEND="fixture")
class HandoffTests(Scenario, TestCase):
    review = test_ai8_team.TeamTests.review

    def setUp(self):
        super().setUp()
        self.start["mode"] = "team"

    def test_tampered_original_during_compare(self):
        self.begin()
        for _ in range(3):
            self.assertTrue(analysis.execute(analysis.claim()))
        ticket = analysis.claim()
        self.assertEqual(ticket.name, team.COMPARE)
        original = Step.objects.get(name=team.CHECK)
        original.result["alerts"] = []
        original.save()
        self.assertFalse(analysis.execute(ticket))
        self.assertEqual(self.latest()["status"], Run.STALE)
        self.assertFalse(Step.objects.filter(result__isnull=False).exists())

    def test_changed_evidence_attempt_stops_queued_comparison(self):
        Issue.objects.create(matter_id=self.mid, title="虚构验收争议")
        self.begin()
        for _ in range(4):
            self.assertTrue(analysis.execute(analysis.claim()))
        Step.objects.filter(name=team.EVIDENCE).update(attempts=2)
        self.assertIsNone(analysis.claim())
        self.assertEqual(self.latest()["status"], Run.STALE)

    def test_basic_candidate_cannot_be_replaced_after_review(self):
        self.start["mode"] = "basic"
        self.post(self.ready())
        ticket = analysis.claim()
        Step.objects.filter(name="timeline").update(result=[])
        self.assertFalse(analysis.execute(ticket))
        self.assertEqual(self.latest()["status"], Run.STALE)

    def test_retargeting_focus_to_another_authorized_page_invalidates_old_result(self):
        self.start["mode"] = "basic"
        self.ready()
        run = Run.objects.get()
        run.snapshot["focus"] = [MaterialPage.objects.exclude(material_id=self.key).get().material_id, 1]
        run.save(update_fields=["snapshot"])
        self.assertEqual(self.latest()["status"], Run.STALE)

    def test_summary_must_match_completed_round(self):
        self.post(self.review())
        self.assertTrue(analysis.execute(analysis.claim()))
        Step.objects.filter(name=analysis.SUMMARY).update(result={"pages": 900})
        state = self.latest()
        self.assertEqual(state["status"], Run.STALE)
        self.assertNotIn("summary", state)

    def test_new_card_version_cannot_be_mixed_with_old_check(self):
        self.begin()
        with patch.dict(review_cards.CARDS["payer"], exception="修订条件"):
            self.assertIsNone(analysis.claim())
            self.assertEqual(self.latest()["status"], Run.STALE)

    def test_original_rules_keep_payment_authority_and_omit_template(self):
        page = MaterialPage.objects.get(material_id=self.key)
        page.text = "样表：已签收。甲方已转账。乙方负责谈判。"
        self.assertEqual([p["code"] for p in team.independent([page])["counterpoints"]], ["payer", "authority"])
        with patch.object(team, "MAX_ALERTS", 1), self.assertRaises(team.Halt):
            team.independent([page])

    def test_missing_handoff_cannot_downgrade_to_legacy(self):
        self.review()
        Run.objects.update(handoff={})
        self.assertEqual(self.latest()["status"], Run.STALE)

    def test_counterpoints_and_positions_survive_once_without_acceptance(self):
        action = self.review()
        report = self.latest()["report"]
        self.assertEqual([p["code"] for p in report["counterpoints"]], ["acceptance"])
        point = report["counterpoints"][0]
        text = MaterialPage.objects.get(material_id=point["material"]).text
        self.assertEqual(point["quote"], text[point["offset"]:point["offset"] + point["length"]])
        self.assertTrue(report["objections"])
        for invalid in ([], ["retain"], ["accept", "pending"], "pending", None):
            self.post(dict(action, positions=invalid), 400)
        positions = ["retain"] * len(report["objections"]) + ["supplement"]
        self.post(dict(action, positions=positions))
        self.post(action, 409)
        self.assertTrue(analysis.execute(analysis.claim()))
        state = self.post(dict(action, positions=positions))
        self.assertEqual(state["summary"]["positions"], positions)
        self.assertEqual(state["report"], report)
        self.assertFalse(FactStatement.objects.exists() or SkillSuggestion.objects.exists())
        self.assertEqual(AuditEvent.objects.filter(action="analysis.review").count(), 1)

    def test_changed_human_review_fails_closed(self):
        self.post(self.review())
        run = Run.objects.get()
        run.handoff["positions"] = ["retain"]
        run.save()
        self.assertIsNone(analysis.claim())
        self.assertEqual(self.latest()["status"], Run.STALE)

    def test_legacy_client_cannot_silently_dismiss_a_question(self):
        self.post(self.review())
        self.assertTrue(analysis.execute(analysis.claim()))
        self.assertEqual(set(self.latest()["summary"]["positions"]), {"pending"})


@override_settings(MODEL_BACKEND="fixture")
class LearningTests(TestCase):
    def setUp(self):
        self.case = test_ai9_memory.MemoryTests()
        self.case.client = self.client
        self.case.setUp()

    def feedback(self):
        case = self.case
        source = case.complete()
        return case.request(dict(case.pref, scope="feedback", code="acceptance",
                                 run=source["id"], revision=source["revision"]), local=True)[0]

    def assessment(self, row, run):
        return dict(action="assess", id=row["id"], revision=row["revision"], run=run["id"],
                    run_revision=run["revision"], outcome="repeated", outcome_revision=0)

    def test_old_feedback_rechecked_without_opening_source_or_mutating_history(self):
        case = self.case
        row = self.feedback()
        MaterialPage.objects.filter(material_id=case.key).update(text="2026-03-04 已收到第二批货物。")
        self.assertNotIn("reading", case.complete())
        self.assertEqual(Run.objects.get(pk=row["source"]).status, Run.COMPLETE)
        self.assertFalse(case.request(local=True)[0]["valid"])
        case.action(row, "withdraw", local=True)

    def test_later_display_only_owner_can_report_correct_clear_and_delete(self):
        case = self.case
        row = self.feedback()
        case.request(self.assessment(row, case.latest()), local=True, status=409)
        later = case.complete()
        data = self.assessment(row, later)
        case.request(data, headers=case.host.auth("demo-lawyer"), local=True, status=404)
        case.request(dict(data, note="禁止原文"), local=True, status=400)
        case.request(dict(data, outcome="confirmed"), local=True, status=400)
        case.request(dict(data, run_revision=1), local=True, status=409)
        for revision, value in enumerate(("repeated", "helped", "")):
            result = case.request(dict(data, outcome=value, outcome_revision=revision), local=True)[0]
            self.assertEqual(result["assessments"], [dict(run=later["id"], run_revision=later["revision"],
                                                          outcome=value, revision=revision + 1)])
            case.request(data, local=True, status=409)
        self.assertEqual(case.latest()["branches"], later["branches"])
        self.assertIsNone(ReviewMemoryUse.objects.get(run_id=later["id"]).assessed_at)
        self.assertFalse(AuditEvent.objects.filter(action="memory.assess", actor__isnull=False).exists())
        withdrawn = case.action(row, "withdraw", local=True)[0]
        self.assertNotIn("reading", case.latest())
        case.request(dict(data, outcome_revision=3), local=True, status=404)
        self.assertFalse(case.action(withdrawn, "delete", local=True))
        self.assertFalse(ReviewMemoryUse.objects.exists())

    def test_delivery_after_review_cannot_be_counted(self):
        row = self.feedback()
        later = self.case.complete()
        uses = ReviewMemoryUse.objects.filter(run_id=later["id"])
        uses.update(first_used_at=timezone.now())
        self.assertEqual(self.case.request(local=True)[0]["assessments"], [])
        self.case.request(self.assessment(row, later), local=True, status=409)
        uses.delete()
        self.case.request(self.assessment(row, later), local=True, status=409)

    def test_changed_template_or_missing_fingerprint_cannot_reuse_approval(self):
        case = self.case
        reviewer = case.host.auth("demo-reviewer")
        row = case.request(case.share)[0]
        card = review_cards.CARDS[row["code"]]
        with patch.dict(card, exception="更新复核条件"):
            case.action(row, "approve", headers=reviewer, status=409)
        case.action(row, "approve", headers=reviewer)
        self.assertIn("reading", case.complete())
        with patch.dict(card, challenge="更新反例"):
            self.assertNotIn("reading", case.latest())
            self.assertFalse(case.request()[0]["current_template"])
        ReviewMemory.objects.update(template_digest="")
        self.assertNotIn("reading", case.latest())

    def test_author_losing_membership_stops_approved_tip_for_other_members(self):
        case = self.case
        author = case.host.auth("demo-lawyer")
        row = case.request(case.share, headers=author)[0]
        case.action(row, "approve", headers=case.host.auth("demo-reviewer"))
        self.assertIn("reading", case.complete())
        TeamMembership.objects.filter(user__username="demo-lawyer", team_id=case.team).delete()
        self.assertNotIn("reading", case.latest())
