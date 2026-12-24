"""V10。仅用明确选择的标签，不采集文书改写或原文。"""
import tempfile
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.models import AuditEvent, TeamMembership, User
from apps.accounts.roles import REVIEWER
from apps.core.backup import create_backup
from apps.practice import analysis, review_memory
from apps.practice.models import (
    AnalysisRun, AuthorizationScope, CaseMember, FactStatement, Issue, MatterStanding, PotentialMatter,
    ReviewMemory, ReviewMemoryUse,
)
from tests.integration.test_ai2_analysis import Scenario
from tests.integration.test_m7_ops import isolated_restore


@override_settings(MODEL_BACKEND="fixture")
class MemoryTests(Scenario, TestCase):
    def setUp(self):
        super().setUp()
        self.global_path = "/api/v1/memory/"
        self.local_path = f"/api/v1/matters/{self.mid}/memory/"
        self.team = PotentialMatter.objects.get(pk=self.mid).team_id
        self.pref = dict(action="create", scope="personal", code="quote_first", days=30)
        self.share = dict(self.pref, scope="team", code="acceptance", team=self.team)

    def request(self, body=None, *, local=False, headers=None, status=200):
        path = self.local_path if local else self.global_path
        auth = headers or self.headers
        if body is None:
            response = self.client.get(path, **auth)
        else:
            response = self.client.post(path, data=body, content_type="application/json", **auth)
        self.assertEqual(response.status_code, status, response.content[:150])
        self.assertEqual(response["Cache-Control"], "no-store")
        if status != 200:
            self.assertEqual(set(response.json()), {"detail"})
            return
        return response.json()["records"]

    def action(self, row, action, code=None, **kwargs):
        body = dict(id=row["id"], revision=row["revision"], action=action)
        if code:
            body["code"] = code
        return self.request(body, **kwargs)

    def complete(self):
        self.start["request_id"] = str(uuid4())
        self.post(self.ready())
        self.assertTrue(analysis.execute(analysis.claim()))
        return self.latest()

    def test_private_preference_applies_only_on_delivery_and_clears(self):
        before = self.complete()
        self.assertNotIn("reading", before)
        row = self.request(self.pref)[0]
        other = self.host.auth("demo-lawyer")
        self.assertFalse(self.request(headers=other))
        self.action(row, "withdraw", headers=other, status=404)
        self.assertEqual(self.latest()["reading"]["preference"], "quote_first")
        self.assertEqual(self.latest()["branches"], before["branches"])
        self.assertEqual(ReviewMemoryUse.objects.count(), 1)
        self.assertEqual(self.request()[0]["uses"], [[1, before["id"]]])
        paused = self.action(row, "pause")[0]
        self.assertNotIn("reading", self.latest())
        resumed = self.action(paused, "resume")[0]
        self.action(row, "correct", "candidate_first", status=409)
        corrected = self.action(resumed, "correct", "candidate_first")[0]
        self.assertEqual(self.latest()["reading"]["preference"], "candidate_first")
        withdrawn = self.action(corrected, "withdraw")[0]
        self.assertNotIn("reading", self.latest())
        self.action(withdrawn, "resume", status=409)
        self.assertFalse(self.action(withdrawn, "delete"))
        self.assertFalse(ReviewMemoryUse.objects.exists())
        self.assertFalse(AuditEvent.objects.filter(action__startswith="memory.", actor__isnull=False).exists())
        self.assertFalse(FactStatement.objects.exists())

    def test_correcting_paused_does_not_reactivate_it(self):
        self.complete()
        paused = self.action(self.request(self.pref)[0], "pause")[0]
        corrected = self.action(paused, "correct", "candidate_first")[0]
        self.assertEqual(corrected["status"], "paused")
        self.assertNotIn("reading", self.latest())

    def test_pending_author_no_longer_on_team_cannot_be_approved(self):
        row = self.request(self.share)[0]
        TeamMembership.objects.filter(user__username="demo-assistant", team_id=self.team).delete()
        self.action(row, "approve", headers=self.host.auth("demo-reviewer"), status=409)

    def test_shared_requires_distinct_reviewer_and_reapproval(self):
        self.complete()
        reviewer = self.host.auth("demo-reviewer")
        row = self.request(self.share)[0]
        self.assertNotIn("reading", self.latest())
        self.assertFalse(self.request(headers=self.host.auth("demo-lawyer")))
        self.action(row, "approve", status=409)
        approved = self.action(row, "approve", headers=reviewer)[0]
        self.assertEqual(self.latest()["reading"]["reminders"][0]["scope"], "team")
        self.action(row, "approve", headers=reviewer, status=409)
        next_row = self.action(approved, "correct", "payer")[0]
        self.assertEqual(next_row["status"], "pending")
        self.assertNotIn("reading", self.latest())
        active = self.action(next_row, "approve", headers=reviewer)[0]
        paused = self.action(active, "pause", headers=reviewer)[0]
        resumed = self.action(paused, "resume")[0]
        self.assertEqual(resumed["status"], "pending")
        self.assertNotIn("reading", self.latest())

    def test_reviewer_cannot_approve_own_team_request(self):
        reviewer = self.host.auth("demo-reviewer")
        row = self.request(self.share, headers=reviewer)[0]
        self.action(row, "approve", headers=reviewer, status=409)

    def test_team_and_firm_isolation_and_reviewer_revocation(self):
        self.complete()
        reviewer = self.host.auth("demo-reviewer")
        other = self.host.auth("demo-other-lawyer")
        foreign = self.host.auth("demo-isolated-lawyer")
        row = self.action(self.request(self.share)[0], "approve", headers=reviewer)[0]
        self.assertFalse(self.request(headers=other))
        self.assertFalse(self.request(headers=foreign))
        self.action(row, "withdraw", headers=foreign, status=404)
        self.request(self.share, headers=other, status=404)
        self.assertIn("reading", self.latest())
        User.objects.get(username="demo-reviewer").groups.remove(
            User.objects.get(username="demo-reviewer").groups.get(name=REVIEWER))
        self.assertNotIn("reading", self.latest())

    def test_firm_publication_needs_admin_and_reviewer_not_case_grant(self):
        body = dict(self.pref, scope="firm", code="date")
        self.request(body, status=404)
        admin = self.host.auth("demo-admin")
        reviewer = self.host.auth("demo-reviewer")
        row = self.request(body, headers=admin)[0]
        self.assertFalse(self.request())
        active = self.action(row, "approve", headers=reviewer)[0]
        self.assertEqual(self.request(headers=self.host.auth("demo-other-lawyer"))[0]["id"], active["id"])
        self.assertFalse(self.request(headers=self.host.auth("demo-isolated-lawyer")))
        self.request(local=True, headers=admin, status=404)
        self.assertEqual(self.complete()["reading"]["reminders"][0]["scope"], "firm")
        self.action(active, "withdraw", headers=admin)
        self.assertNotIn("reading", self.latest())

    def test_case_reminder_binds_current_issue_and_grant(self):
        issue = Issue.objects.create(matter_id=self.mid, title="虚构签收争点")
        body = dict(self.pref, scope="case", code="acceptance", issue=issue.pk, issue_version=1)
        self.request(body, local=True, status=404)
        lawyer = self.host.auth("demo-lawyer")
        self.request(dict(body, issue_version=2), local=True, headers=lawyer, status=409)
        self.request(body, local=True, headers=lawyer)
        self.assertFalse(self.request())
        self.assertEqual(self.complete()["reading"]["reminders"][0]["issue"], issue.pk)
        Issue.objects.filter(pk=issue.pk).update(record_version=2)
        self.assertFalse(self.request(local=True)[0]["valid"])
        self.assertNotIn("reading", self.latest())
        AuthorizationScope.objects.filter(matter_id=self.mid, user__username="demo-assistant").update(
            revoked_at=timezone.now())
        self.request(local=True, status=404)

    def test_feedback_counts_distinct_personal_rounds_not_retries(self):
        first = self.complete()
        body = dict(self.pref, scope="feedback", code="acceptance", run=first["id"], revision=first["revision"])
        self.request(body, local=True, headers=self.host.auth("demo-lawyer"), status=409)
        self.request(dict(body, revision=1), local=True, status=409)
        self.request(body, local=True)
        self.request(body, local=True, status=409)
        second = self.complete()
        self.assertEqual(second["reading"]["reminders"][0]["count"], 1)
        row = self.request(dict(body, run=second["id"], revision=second["revision"]), local=True)[0]
        self.assertEqual(self.latest()["reading"]["reminders"][0]["count"], 2)
        self.assertFalse(self.request(local=True, headers=self.host.auth("demo-lawyer")))
        self.action(row, "withdraw", local=True)
        self.assertEqual(self.latest()["reading"]["reminders"][0]["count"], 1)
        self.assertEqual(AnalysisRun.objects.filter(status="complete").count(), 2)

    def test_invalid_input_never_retains_free_text_or_upgrades_scope(self):
        for bad in [dict(self.pref, original="私人改稿"), dict(self.pref, code="私人改稿"),
                    dict(self.share, code="quote_first"), dict(self.pref, scope="case"), dict(self.pref, days=True),
                    dict(self.pref, days=366), dict(self.pref, code=[]), dict(self.pref, team=self.team)]:
            self.request(bad, status=400)
        self.assertFalse(ReviewMemory.objects.exists())
        row = self.request(self.pref)[0]
        self.request(dict(action="correct", id=row["id"], revision=1, scope="team", code="date"), status=400)
        self.assertFalse(AuditEvent.objects.filter(summary__contains="私人改稿").exists())

    def test_expired_or_restored_preferences_are_not_delivered(self):
        self.request(self.pref)
        self.assertIn("reading", self.complete())
        with patch.object(review_memory, "check_restore", side_effect=review_memory.AccessChanged(503, "待复核")):
            self.request(status=503)
            self.assertNotIn("reading", self.latest())
        ReviewMemory.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertNotIn("reading", self.latest())
        self.assertFalse(self.request()[0]["valid"])
        self.request(self.pref)
        self.assertEqual(ReviewMemory.objects.filter(status="active").count(), 1)

    def test_other_authorized_case_cannot_read_or_rebind_feedback(self):
        first = self.complete()
        body = dict(self.pref, scope="feedback", run=first["id"], revision=first["revision"], code="date")
        row = self.request(body, local=True)[0]
        other = PotentialMatter.objects.get(pk=self.mid)
        other.pk = None
        other.save()
        user = User.objects.get(username="demo-assistant")
        CaseMember.objects.create(matter=other, user=user, role_name="律师助理")
        AuthorizationScope.objects.create(matter=other, user=user, purpose="办案")
        self.local_path = f"/api/v1/matters/{other.pk}/memory/"
        self.assertFalse(self.request(local=True))
        self.request(body, local=True, status=409)
        self.action(row, "withdraw", local=True, status=404)

    def test_archived_case_still_allows_private_removal(self):
        first = self.complete()
        body = dict(self.pref, scope="feedback", run=first["id"], revision=first["revision"], code="date")
        row = self.request(body, local=True)[0]
        MatterStanding.objects.update_or_create(matter_id=self.mid, defaults={"archive_locked": True})
        self.request(body, local=True, status=403)
        self.assertEqual(set(self.request(local=True)[0]["actions"]), {"delete", "withdraw"})
        retired = self.action(row, "withdraw", local=True)[0]
        self.assertFalse(self.action(retired, "delete", local=True))

    def test_lost_membership_hides_previously_approved_team_tip(self):
        self.action(self.request(self.share)[0], "approve", headers=self.host.auth("demo-reviewer"))
        self.assertIn("reading", self.complete())
        TeamMembership.objects.filter(user__username="demo-assistant", team_id=self.team).delete()
        self.assertNotIn("reading", self.latest())
        self.assertFalse(self.request())


@override_settings(MODEL_BACKEND="fixture")
class RestoreMemoryTests(Scenario, TransactionTestCase):
    def test_confirmed_restore_never_resumes_old_preference(self):
        path = "/api/v1/memory/"
        body = dict(action="create", scope="personal", code="quote_first", days=30)
        response = self.client.post(path, data=body, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 200)
        self.ready()
        self.assertIn("reading", self.latest())
        with tempfile.TemporaryDirectory() as root, override_settings(BACKUP_ROOT=root):
            backup = create_backup("ai9")
            ReviewMemory.objects.update(status="withdrawn")
            with isolated_restore(backup) as (db, _):
                self.headers = self.host.auth("demo-assistant")
                self.assertEqual(self.client.get(path, **self.headers).status_code, 503)
                self.assertNotIn("reading", self.latest())
                call_command("confirm_retrieval_review", reviewed_database=db.settings_dict["NAME"])
                restored = self.client.get(path, **self.headers).json()["records"][0]
                self.assertEqual(restored["status"], "paused")
                self.assertEqual(restored["revision"], 2)
                self.assertNotIn("reading", self.latest())
        self.assertEqual(ReviewMemory.objects.get().status, "withdrawn")
