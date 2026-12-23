"""V04、V09。只用虚构材料，覆盖实际工作队列、人工关口和同轮分歧。"""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import Device
from apps.practice import analysis as jobs, skills, team_analysis as team
from apps.practice.models import (
    AnalysisRun as Run, AnalysisStep as Step, EvidenceLink, FactStatement, Issue, MaterialPage, SkillSuggestion,
)
from tests.integration.test_ai2_analysis import Scenario


@override_settings(MODEL_BACKEND="fixture")
class TeamTests(Scenario, TestCase):
    def setUp(self):
        super().setUp()
        self.start["mode"] = "team"
        self.other = MaterialPage.objects.exclude(material_id=self.key).get()

    def review(self):
        state = self.begin()
        for _ in state["steps"][:-1]:
            self.assertTrue(jobs.execute(jobs.claim()))
        state = self.latest()
        self.assertEqual(state["status"], Run.REVIEW)
        return dict(action="review", revision=state["revision"], run_id=state["id"])

    def test_independent_reader_finds_omission_and_keeps_dissent_after_approval(self):
        issue = Issue.objects.create(matter_id=self.mid, title="虚构交付争议")
        for material, supports in [(self.key, True), (self.other.material_id, False)]:
            EvidenceLink.objects.create(issue=issue, material_id=material, page_number=1,
                                        supports=supports, support_scope="delivery", limitation="仅限第二批")
        state = self.begin()
        self.post(dict(self.start, mode="basic"), 409)
        self.assertEqual(state, self.post(self.start))
        fact, timeline, original, evidence = [jobs.claim() for _ in range(4)]
        self.assertEqual(evidence.name, team.EVIDENCE)
        self.assertTrue(jobs.execute(evidence))
        self.assertTrue(jobs.execute(original))
        self.assertTrue(jobs.execute(fact))
        self.assertIsNone(jobs.claim())
        self.assertNotIn("report", self.latest())
        # 主分析两路都未引用第二份，程序须独立找到否定原文。
        model = skills._fixture_drafts
        with patch.object(skills, "_fixture_drafts", side_effect=lambda name, pages, *_: model(name, pages[:1], "", "")):
            self.assertTrue(jobs.execute(timeline))
        self.assertFalse(jobs.execute(original))
        self.assertNotIn("branches", self.latest())
        compare = jobs.claim()
        self.assertEqual(compare.name, team.COMPARE)
        self.assertTrue(jobs.execute(compare))
        pending = self.latest()
        self.assertIsNone(jobs.claim())
        report = pending["report"]
        self.assertIn("不能按数量决定", report["assessments"][str(issue.pk)])
        self.assertEqual([r["supports"] for r in report["issues"][0]["evidence"]], [True, False])
        objection = next(r for r in report["objections"] if r["kind"] == "否定或限制措辞")
        self.assertEqual(objection["level"], "反对直接采信")
        self.assertEqual(objection["cited"], [])
        self.assertEqual(report["uncovered"], [[self.other.material_id, 1]])
        self.assertEqual(objection["material"], self.other.material_id)
        self.assertIn("尚未交付", objection["quote"])
        self.assertIn("履行", objection["impact"])
        action = dict(action="review", revision=pending["revision"], run_id=state["id"])
        self.post(action)
        self.assertTrue(jobs.execute(jobs.claim()))
        result = self.post(action)
        self.assertEqual(result["report"], report)
        self.assertEqual(result["summary"]["pages"], 2)
        self.assertFalse(FactStatement.objects.exists() or SkillSuggestion.objects.exists())

    def split_pages(self):
        for p in MaterialPage.objects.all():
            p.text += "\n" + "附注内容。" * 85
            p.save(update_fields=["text"])

    def test_budget_split_waits_for_every_batch_and_reclaims_only_expired_one(self):
        self.split_pages()
        self.begin()
        fact, first, last, check = [jobs.claim() for _ in range(4)]
        self.assertEqual((first.name, last.name), ("timeline_1", "timeline_2"))
        for ticket in (check, last, fact):
            self.assertTrue(jobs.execute(ticket))
        self.assertIsNone(jobs.claim())
        self.assertNotIn("branches", self.latest())
        Step.objects.filter(name=first.name).update(lease_until=timezone.now() - timedelta(seconds=1))
        new = jobs.claim()
        self.assertFalse(jobs.execute(first))
        self.assertTrue(jobs.execute(new))
        self.assertTrue(jobs.execute(jobs.claim()))
        data = self.latest()
        self.assertEqual(len(data["branches"]["timeline"]), 2)
        self.assertEqual(data["report"]["issues"], [])
        self.assertIn("保留异议", [r["level"] for r in data["report"]["objections"]])
        self.assertEqual(Step.objects.get(name=last.name).attempts, 1)

    def test_wrong_batch_receipt_fails_closed(self):
        self.split_pages()
        self.begin()
        jobs.claim()
        first, second = jobs.claim(), jobs.claim()
        self.assertTrue(jobs.execute(second))
        self.assertFalse(jobs.settle(first, Step.objects.get(name=second.name).result))
        self.assertEqual(self.latest()["status"], Run.FAILED)
        self.assertFalse(Step.objects.exclude(result=None).exists())

    def test_oversize_page_and_batch_limit_never_start(self):
        self.split_pages()
        with patch.object(team, "MAX_BATCHES", 1):
            self.post(self.start, 400)
        MaterialPage.objects.filter(pk=self.other.pk).update(text="过长" * 600)
        self.post(self.start, 400)
        self.assertFalse(Run.objects.exists())

    def test_independent_failure_identifies_role_erases_results(self):
        self.begin()
        for _ in range(2):
            self.assertTrue(jobs.execute(jobs.claim()))
        with patch.object(team, "MAX_ALERTS", 0):
            self.assertFalse(jobs.execute(jobs.claim()))
        data = self.latest()
        self.assertEqual([s["name"] for s in data["steps"] if s["status"] == Step.FAILED], [team.CHECK])
        self.assertNotIn("report", data)
        self.assertFalse(Step.objects.exclude(result=None).exists())

    def test_issue_revision_invalidates_review_before_summary(self):
        issue = Issue.objects.create(matter_id=self.mid, title="争点甲")
        self.post(self.review())
        ticket = jobs.claim()
        Issue.objects.filter(pk=issue.pk).update(record_version=2)
        self.assertFalse(jobs.execute(ticket))
        self.assertEqual(self.latest()["status"], Run.STALE)
        self.assertFalse(Step.objects.exclude(result=None).exists())

    def test_distinct_evidence_scopes_cannot_cancel_each_other(self):
        issue = Issue.objects.create(matter_id=self.mid, title="虚构交付和质量争议")
        for scope, supports in [("quality", False), ("delivery", True)]:
            EvidenceLink.objects.create(issue=issue, material_id=self.key, page_number=1,
                                        supports=supports, support_scope=scope)
        self.review()
        self.assertIn("不同范围", self.latest()["report"]["assessments"][str(issue.pk)])
        EvidenceLink.objects.filter(issue=issue, supports=False).update(limitation="补充限制")
        self.assertEqual(self.latest()["status"], Run.STALE)

    def test_review_seal_rejects_changed_candidate(self):
        self.post(self.review())
        Step.objects.filter(name=team.COMPARE).update(result={"objections": []})
        self.assertIsNone(jobs.claim())
        self.assertEqual(self.latest()["status"], Run.STALE)

    def test_missing_branch_during_reconciliation(self):
        self.begin()
        for _ in range(3):
            self.assertTrue(jobs.execute(jobs.claim()))
        ticket = jobs.claim()
        Step.objects.filter(name=team.CHECK).update(result=None)
        self.assertFalse(jobs.execute(ticket))
        self.assertEqual(self.latest()["status"], Run.FAILED)

    def test_changed_page_discards_complete_report(self):
        self.post(self.review())
        self.assertTrue(jobs.execute(jobs.claim()))
        MaterialPage.objects.filter(pk=self.other.pk).update(text="新版")
        data = self.latest()
        self.assertEqual(data["status"], Run.STALE)
        self.assertNotIn("report", data)

    def test_cross_batch_date_conflict_survives_ordering(self):
        for page, day in zip(MaterialPage.objects.order_by("pk"), ["05", "02"]):
            page.text = f"2026-03-{day} 第二批货物发出。\n已收到货物。"
            page.save(update_fields=["text"])
        self.split_pages()
        self.begin()
        for _ in range(5):
            self.assertTrue(jobs.execute(jobs.claim()))
        data = self.latest()
        self.assertEqual([row["occurred_on"] for row in data["branches"]["timeline"]],
                         ["2026-03-02", "2026-03-05"])
        self.assertEqual([r["kind"] for r in data["report"]["objections"]], ["同批次动作日期不一"] * 2)

    def test_unreviewed_restore_cannot_publish_team_report(self):
        self.review()
        with patch.object(team, "check_restore", side_effect=jobs.gateway.AccessChanged(503, "待复核")):
            data = self.latest()
        self.assertEqual(data["status"], Run.STALE)
        self.assertNotIn("report", data)

    def test_revocation_during_check_stops_receipt(self):
        self.begin()
        jobs.claim()
        jobs.claim()
        check = jobs.claim()
        Device.objects.filter(user__username="demo-assistant").update(enabled=False)
        self.assertFalse(jobs.execute(check))
        self.assertEqual(Run.objects.get().status, Run.STALE)
