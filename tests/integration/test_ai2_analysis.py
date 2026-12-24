"""V04 联合分析，所有材料均为虚构，测试真实 PostgreSQL 事务与工作进程重启。"""
import io
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.models import AuditEvent, Device
from apps.core.backup import create_backup
from apps.practice import analysis as jobs, model_gateway as gateway
from apps.practice.models import (
    AnalysisRun as Run, AnalysisStep as Step, AuthorizationScope, FactStatement,
    MaterialPage, ModelPurpose, SkillSuggestion,
)
from tests.integration.test_m7_ops import isolated_restore, material_host


class Scenario:
    def setUp(self):
        self.host = material_host(self)
        self.mid, self.headers = self.host.filed_matter()
        self.path = f"/api/v1/matters/{self.mid}/analysis/"
        self.key = self.upload("甲", "2026-03-02 已收到第二批货物。")
        self.upload("乙", "2026-03-05 第二批货物尚未交付。")
        call_command("run_worker", "--once", stdout=io.StringIO())
        self.start = dict(action="start", request_id=str(uuid4()), material_id=self.key, page=1)

    def upload(self, name, text, previous=None):
        response = self.host.upload(self.headers, self.mid, name + ".txt", text.encode(),
                                    str(uuid4()), supersedes_id=previous)
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["id"]

    def post(self, data, status=200):
        response = self.client.post(self.path, data=data, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, status, response.content)
        return response.json().get("run")

    def latest(self):
        return self.client.get(self.path, **self.headers).json()["run"]

    def begin(self):
        return self.post(self.start, 201)

    def ready(self):
        self.begin()
        self.assertTrue(jobs.execute(jobs.claim()))
        self.assertTrue(jobs.execute(jobs.claim()))
        state = self.latest()
        self.assertEqual(state["status"], "review")
        return dict(action="review", revision=state["revision"], run_id=state["id"])


@override_settings(MODEL_BACKEND="fixture")
class LifecycleTests(Scenario, TestCase):
    def test_branches_cannot_consume_partial_state_or_bypass_review(self):
        state = self.begin()
        self.assertEqual(state, self.post(self.start))
        self.post(dict(self.start, page=2), 409)
        self.post(dict(self.start, request_id=str(uuid4())), 409)
        first, second = jobs.claim(), jobs.claim()
        self.assertNotEqual(first.name, second.name)
        self.assertIsNone(jobs.claim())
        # 即使一项已经写入，另一项只有在途草稿，仍不能读取任何候选。
        self.assertTrue(jobs.execute(second))
        self.assertNotIn("branches", self.latest())
        self.assertIsNone(jobs.claim())
        self.post(dict(action="review", revision=self.latest()["revision"], run_id=state["id"]), 409)
        self.assertFalse(jobs.execute(second))
        self.assertTrue(jobs.execute(first))
        pending = self.latest()
        self.assertIsNone(jobs.claim())
        self.assertEqual(pending["status"], Run.REVIEW)
        self.assertEqual(len(pending["branches"]["timeline"]), 2)
        self.assertEqual({r["page_number"] for r in pending["branches"]["timeline"]}, {1})
        self.assertEqual(len({r["material_id"] for r in pending["branches"]["timeline"]}), 2)
        self.assertTrue(all("日期不一致" in r["unknown"] for r in pending["branches"]["timeline"]))
        action = dict(action="review", revision=pending["revision"], run_id=state["id"])
        self.post(dict(action, revision=1), 409)
        self.post(action)
        self.post(action)
        last = jobs.claim()
        self.assertEqual(last.name, jobs.SUMMARY)
        self.assertTrue(jobs.execute(last))
        self.assertFalse(jobs.settle(last))
        result = self.post(action)
        self.post(dict(action, revision=1), 409)
        self.assertEqual(result["status"], Run.COMPLETE)
        self.assertEqual(result["summary"]["counts"], {"fact_extract": 1, "timeline": 2})
        self.assertEqual(result["summary"]["unresolved"], 3)
        self.assertEqual(result["branches"], pending["branches"])
        self.assertEqual(AuditEvent.objects.filter(action="analysis.complete").count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action="analysis.review").count(), 1)
        self.assertFalse(FactStatement.objects.exists())
        self.assertFalse(SkillSuggestion.objects.exists())

    def test_same_worker_cannot_commit_after_expiry_or_reclaim(self):
        self.begin()
        old = jobs.claim()
        step = Step.objects.filter(name=old.name)
        step.update(lease_until=timezone.now() - timedelta(seconds=1))
        self.assertFalse(jobs.settle(old, retry=True))
        new = jobs.claim()
        self.assertEqual(new.name, old.name)
        self.assertEqual(new.attempt, old.attempt + 1)
        self.assertFalse(jobs.settle(old, retry=True))
        self.assertTrue(jobs.execute(new))
        self.assertFalse(jobs.execute(old))
        self.assertEqual(step.get().status, Step.DONE)

    def test_retry_backoff_and_budget(self):
        self.begin()
        for n in range(1, jobs.MAX_ATTEMPTS + 1):
            ticket = jobs.claim()
            self.assertEqual(ticket.attempt, n)
            jobs.settle(ticket, retry=True)
            if n == 1:
                other = jobs.claim()
                self.assertNotEqual(other.name, ticket.name)
                self.assertTrue(jobs.execute(other))
            self.assertIsNone(jobs.claim())
            Step.objects.filter(name=ticket.name).update(retry_at=timezone.now())
        self.assertEqual(self.latest()["status"], Run.FAILED)
        self.assertFalse(Step.objects.exclude(result=None).exists())
        self.assertIsNone(jobs.claim())

    def test_cancellation_and_new_round_reject_old_worker(self):
        state = self.begin()
        old = jobs.claim()
        cancel = dict(action="cancel", run_id=state["id"], revision=state["revision"])
        self.assertEqual(self.post(cancel), self.post(cancel))
        new = self.post(dict(self.start, request_id=str(uuid4())), 201)
        self.assertFalse(jobs.execute(old))
        self.assertNotEqual(new["id"], state["id"])
        self.assertEqual(self.latest(), new)
        self.assertEqual(AuditEvent.objects.filter(action="analysis.cancel").count(), 1)

    def test_replacement_before_approval_discards_all_candidates(self):
        action = self.ready()
        self.upload("更正", "新版已收到第二批货物。", self.key)
        self.post(action, 409)
        self.assertEqual(self.latest()["status"], Run.STALE)
        self.assertIsNone(jobs.claim())
        self.assertFalse(Step.objects.filter(result__isnull=False).exists())

    def test_added_page_after_review_blocks_final_delivery(self):
        self.post(self.ready())
        final = jobs.claim()
        self.upload("丙", "另一份材料。")
        self.assertFalse(jobs.settle(final))
        self.assertNotIn("branches", self.latest())
        self.assertFalse(AuditEvent.objects.filter(action="analysis.complete").exists())

    def test_cannot_keep_metrics_only_or_disabled_model(self):
        with override_settings(MODEL_BACKEND="off"):
            self.post(self.start, 400)
        ModelPurpose.objects.update_or_create(firm_id=MaterialPage.objects.first().material.firm_id,
                                              purpose=ModelPurpose.FACT, defaults={"retention": ModelPurpose.METRICS})
        self.post(self.start, 400)
        self.assertFalse(Run.objects.exists())

    def test_restricted_retention_before_resume_clears_results(self):
        action = self.ready()
        ModelPurpose.objects.filter(purpose=ModelPurpose.TIMELINE).update(retention=ModelPurpose.METRICS)
        self.post(action, 409)
        self.assertFalse(Step.objects.filter(result__isnull=False).exists())
        self.assertIsNone(jobs.claim())

    def test_wait_timeout_never_auto_approves(self):
        action = self.ready()
        Run.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(jobs.process_analysis(), 0)
        self.assertEqual(self.latest()["status"], Run.CANCELLED)
        self.post(action, 409)
        self.assertFalse(Step.objects.filter(result__isnull=False).exists())

    def test_expired_claims_stop_at_attempt_limit(self):
        self.begin()
        for attempt in range(1, jobs.MAX_ATTEMPTS + 1):
            ticket = jobs.claim()
            self.assertEqual(ticket.attempt, attempt)
            Step.objects.filter(name=ticket.name).update(lease_until=timezone.now())
        self.assertIsNone(jobs.claim())
        self.assertEqual(self.latest()["status"], Run.FAILED)
        self.assertFalse(jobs.settle(ticket, retry=True))

    def test_model_returns_no_candidates_is_not_a_complete_analysis(self):
        with override_settings(MODEL_BACKEND="ollama"), patch.object(
            gateway.LocalModel, "generate", return_value="",
        ) as generate:
            self.begin()
            jobs.process_analysis()
            self.assertIn("发货", generate.call_args.args[0])
            state = self.latest()
            self.assertEqual(state["status"], Run.FAILED)
            self.assertNotIn("branches", state)
            self.assertIsNone(jobs.claim())

    def test_same_page_edited_during_inference_and_after_delivery(self):
        self.begin()
        ticket = jobs.claim()
        MaterialPage.objects.filter(material_id=self.key).update(text="新的内容")
        self.assertFalse(jobs.execute(ticket))
        self.assertEqual(self.latest()["status"], Run.STALE)
        self.start["request_id"] = str(uuid4())
        MaterialPage.objects.filter(material_id=self.key).update(text="2026-03-02 已收到第二批货物。")
        self.post(self.ready())
        jobs.process_analysis()
        self.assertIn("summary", self.latest())
        MaterialPage.objects.filter(material_id=self.key).update(text="再次修改")
        self.assertNotIn("branches", self.latest())
        self.assertFalse(Step.objects.filter(result__isnull=False).exists())

    def test_unauthorized_reader_and_revoked_worker(self):
        state = self.begin()
        other = self.host.auth("demo-lawyer")
        self.assertIsNone(self.client.get(self.path, **other).json()["run"])
        response = self.client.post(self.path, data=dict(action="cancel", run_id=state["id"], revision=1),
                                    content_type="application/json", **other)
        self.assertEqual(response.status_code, 404)
        old = jobs.claim()
        AuthorizationScope.objects.filter(matter_id=self.mid, user__username="demo-assistant").update(
            revoked_at=timezone.now())
        self.assertFalse(jobs.execute(old))
        self.assertEqual(self.client.get(self.path, **self.headers).status_code, 404)
        self.assertEqual(Run.objects.get().status, Run.STALE)

    def test_forged_wrong_source_never_wakes_join(self):
        self.begin()
        self.assertFalse(jobs.settle(jobs.claim(), [{"kind": "fact", "status": "proposed",
            "candidate": "已付清", "material_id": self.key, "page_number": 1, "material_version": 1,
            "support_quote": "不存在的原句"}]))
        self.assertEqual(self.latest()["status"], Run.FAILED)
        self.assertIsNone(jobs.claim())

    @override_settings(MODEL_BACKEND="ollama")
    def test_inference_rechecks_device_outside_write_transaction(self):
        self.begin()
        ticket = jobs.claim()

        def reply(*args, **kwargs):
            Device.objects.filter(user__username="demo-assistant").update(enabled=False)
            return None

        with patch.object(gateway.LocalModel, "generate", side_effect=reply) as model:
            self.assertFalse(jobs.execute(ticket))
            model.assert_called_once()
        self.assertEqual(Run.objects.get().status, Run.STALE)
        self.assertFalse(Step.objects.filter(result__isnull=False).exists())


@override_settings(MODEL_BACKEND="fixture")
class RecoveryTests(Scenario, TransactionTestCase):
    def test_backup_restores_wait_without_publishing(self):
        action = self.ready()
        with tempfile.TemporaryDirectory() as root, override_settings(BACKUP_ROOT=root):
            backup = create_backup("ai2-waiting")
            original = self.headers
            with isolated_restore(backup):
                self.assertEqual(self.client.get(self.path, **original).status_code, 401)
                self.headers = self.host.auth("demo-assistant")
                self.assertEqual(self.latest()["status"], Run.STALE)
                self.assertEqual(jobs.process_analysis(), 0)
                self.post(action, 409)
                self.start["request_id"] = str(uuid4())
                self.post(self.ready())
                self.assertEqual(jobs.process_analysis(), 1)
                self.assertEqual(self.latest()["status"], Run.COMPLETE)
                self.assertEqual(AuditEvent.objects.filter(action="analysis.complete").count(), 1)
        self.headers = original
        self.assertEqual(self.latest()["status"], Run.REVIEW)

    def test_failed_receipt_transaction_rolls_back_summary(self):
        self.post(self.ready())
        ticket = jobs.claim()
        with patch.object(jobs, "record_audit", side_effect=RuntimeError("test rollback")):
            with self.assertRaises(RuntimeError):
                jobs.settle(ticket)
        self.assertEqual(self.latest()["status"], Run.ACTIVE)
        self.assertTrue(jobs.settle(ticket))
        self.assertEqual(AuditEvent.objects.filter(action="analysis.complete").count(), 1)

    def race(self, fn):
        barrier = Barrier(2, timeout=10)

        def run(_):
            try:
                barrier.wait()
                return fn()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, range(2)))

    def test_simultaneous_requests_claims_and_receipts(self):
        results = self.race(lambda: Client().post(self.path, data=self.start,
            content_type="application/json", **self.headers).status_code)
        self.assertEqual(sorted(results), [200, 201])
        self.assertEqual(Run.objects.count(), 1)
        jobs.execute(jobs.claim())
        tickets = [ticket for ticket in self.race(jobs.claim) if ticket]
        self.assertEqual(len(tickets), 1)
        self.assertTrue(jobs.execute(tickets[0]))
        run = self.latest()
        self.post(dict(action="review", revision=run["revision"], run_id=run["id"]))
        receipt = jobs.claim()
        self.assertEqual(sorted(self.race(lambda: jobs.settle(receipt))), [False, True])
        self.assertEqual(AuditEvent.objects.filter(action="analysis.complete").count(), 1)

    def test_new_process_resumes_from_committed_review(self):
        action = self.ready()
        self.assertEqual(connections["default"].settings_dict["NAME"], "test_law_eval")
        code = """
import os
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings_test'
from django.conf import settings
assert settings.APP_ENV == 'test' and settings.DATABASES['default']['NAME'] == 'law_eval'
settings.DATABASES['default']['NAME'] = 'test_law_eval'
settings.MODEL_BACKEND = 'fixture'
import django
django.setup()
from apps.practice.analysis import process_analysis
print(process_analysis())
"""
        def restart():
            return subprocess.check_output([sys.executable, "-B", "-c", code], timeout=30, text=True).strip()

        self.assertEqual(restart(), "0")
        self.post(action)
        self.assertEqual(restart(), "1")
        self.assertEqual(restart(), "0")
        self.assertEqual(self.latest()["status"], Run.COMPLETE)
        self.assertEqual(AuditEvent.objects.filter(action="analysis.complete").count(), 1)
