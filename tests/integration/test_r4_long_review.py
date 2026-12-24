"""R4 整条接口、工作进程与回执。仅限虚构测试卷。"""
import subprocess
import sys
from datetime import timedelta
from unittest.mock import patch

from django.db import connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.practice import analysis as jobs, model_gateway as gateway, skills
from apps.practice.models import AnalysisRun as Run, AnalysisStep as Step, FactStatement, MaterialPage, ModelPurpose
from tests.integration import test_ai5_retrieval as search
from tests.integration.test_ai2_analysis import Scenario


def long_page():
    return "".join(f"2026-04-{i:02d} 订单号 AX-{i:02d} 已收到第{i}批货物，" + "存档说明" * 20 + "。\n"
                   for i in range(1, 15))


@override_settings(**search.LOCAL)
class HybridTests(search.Scenario, TestCase):
    def setUp(self):
        self.prepare()
        self.enable()

    def test_long_volume_bounded_vectors_and_full_text_tail(self):
        self.m.pages.update(text="".join(f"目录索引第{i}行。" + "空" * 431 for i in range(180)) +
                                 "青溪机械有限公司尾款尚未支付。")

        def embed(texts, check):
            check()
            self.assertEqual(len(texts), 129)
            self.assertEqual(len(set(texts)), len(texts))
            self.assertTrue(any("尚未支付" in text for text in texts[1:]))
            return [[1.0]] * len(texts)

        with patch.object(gateway, "embed", side_effect=embed):
            data = self.search(query="青溪机械有限公司 尾款")
        self.assertTrue(data["vector_used"])
        self.assertIn("128", data["notice"])
        self.assertIn("尚未支付", data["results"][0]["quote"])
        self.assertGreater(data["results"][0]["offset"], 70000)

    def test_revoke_then_enable_during_embedding_invalidates_all(self):
        def changed(texts, check):
            for enabled in (False, True):
                skills.set_purpose(self.m.matter.created_by, ModelPurpose.EMBEDDING, enabled)
            check()
            raise AssertionError("撤权后不应继续")

        with patch.object(gateway, "embed", side_effect=changed):
            self.search(403)


@override_settings(MODEL_BACKEND="fixture")
class LongReviewTests(Scenario, TestCase):
    def setUp(self):
        super().setUp()
        self.start["mode"] = "team"
        self.page = MaterialPage.objects.get(material_id=self.key)
        self.page.text = long_page()
        self.page.save(update_fields=["text"])

    def test_split_exact_coverage_intermediate_privacy_and_stable_summary(self):
        self.begin()
        run = Run.objects.get()
        spans = run.snapshot["spans"]
        self.assertGreater(len(run.snapshot["fact_steps"]), 1)
        for names in (run.snapshot["fact_steps"], run.snapshot["batches"]):
            pieces = [(a, b) for name in names for pk, a, b in spans[name] if pk == self.page.pk]
            self.assertEqual("".join(self.page.text[a:b] for a, b in pieces), self.page.text)
        while ticket := jobs.claim():
            pending = self.latest()
            self.assertNotIn("report", pending)
            self.assertNotIn("branches", pending)
            self.assertTrue(jobs.execute(ticket), ticket)
        review = self.latest()
        self.assertEqual(review["status"], Run.REVIEW)
        batches = review["report"]["batches"]
        self.assertEqual(len(batches), len(run.snapshot["batches"]))
        self.assertEqual(sum(b["count"] for b in batches), len(review["branches"]["timeline"]))
        for row in review["branches"]["fact_extract"]:
            self.assertTrue(self.page.text.startswith(row["support_quote"], row["source_offset"]))
            self.assertTrue(row["observed"]["anchor"].startswith("订单号：AX-"))
        self.post(dict(action="review", run_id=run.pk, revision=review["revision"]))
        self.assertTrue(jobs.execute(jobs.claim()))
        self.assertEqual(self.latest()["report"], review["report"])
        self.assertFalse(FactStatement.objects.exists())

    def test_sealed_legacy_report_survives_upgrade_but_not_page_change(self):
        self.page.text = "2026-03-02 已收到第二批货物。"
        self.page.save(update_fields=["text"])
        self.begin()
        while ticket := jobs.claim():
            self.assertTrue(jobs.execute(ticket))
        run = Run.objects.get()
        self.assertEqual(run.status, Run.REVIEW)
        # 模拟真实的旧版记录，升级前没有 R5 的交接与反方模板信息。
        run.handoff = {}
        for field in ("spans", "fact_steps", "checkpoints", "handoff_version", "counter_version"):
            del run.snapshot[field]
        run.snapshot["recipe"] = "team_v1"
        run.save(update_fields=["snapshot", "handoff"])
        state = self.latest()
        self.assertEqual(state["status"], Run.REVIEW)
        self.post(dict(action="review", run_id=run.pk, revision=state["revision"]))
        self.assertTrue(jobs.execute(jobs.claim()))
        self.assertEqual(self.latest()["status"], Run.COMPLETE)
        MaterialPage.objects.filter(pk=self.page.pk).update(text="换版")
        self.assertEqual(self.latest()["status"], Run.STALE)

    def test_wrong_span_same_page_rejected(self):
        self.begin()
        first, second = jobs.claim(), jobs.claim()
        self.assertTrue(jobs.execute(second))
        rows = Step.objects.get(name=second.name).result
        self.assertFalse(jobs.settle(first, rows))
        self.assertEqual(self.latest()["status"], Run.FAILED)
        self.assertFalse(Step.objects.exclude(result=None).exists())

    def test_changed_checkpoint_before_join_never_reused(self):
        self.begin()
        ticket = jobs.claim()
        self.assertTrue(jobs.execute(ticket))
        step = Step.objects.get(name=ticket.name)
        step.result[0]["observed"]["anchor"] = "被修改的编号"
        step.save(update_fields=["result"])
        self.assertIsNone(jobs.claim())
        self.assertEqual(self.latest()["status"], Run.STALE)
        self.assertFalse(Step.objects.exclude(result=None).exists())

    def test_change_outside_completed_segment_invalidates_progress(self):
        self.begin()
        self.assertTrue(jobs.execute(jobs.claim()))
        old = jobs.claim()
        self.page.text += "新增异议。"
        self.page.save(update_fields=["text"])
        self.assertFalse(jobs.execute(old))
        self.assertEqual(self.latest()["status"], Run.STALE)
        self.assertFalse(Step.objects.exclude(result=None).exists())

    def test_cross_batch_opposite_independent_of_candidate(self):
        for p, word in zip(MaterialPage.objects.order_by("pk"), ("已", "尚未"), strict=True):
            p.text = f"订单号 AX-12 第二批货物{word}签收。\n2026-04-03 已收到货物。\n" + "附注内容。" * 85
            p.save(update_fields=["text"])
        self.begin()
        self.assertEqual(len(Run.objects.get().snapshot["batches"]), 2)
        while ticket := jobs.claim():
            self.assertTrue(jobs.execute(ticket))
        report = self.latest()["report"]
        paired = [r for r in report["objections"] if "表述相反" in r["kind"]]
        self.assertEqual(len(paired), 2)
        self.assertEqual(len({r["material"] for r in paired}), 2)
        self.assertTrue(all(not r["cited"] and r["offset"] == 0 for r in paired))


@override_settings(MODEL_BACKEND="fixture")
class RestartTests(Scenario, TransactionTestCase):
    def test_restart_from_partial_batch_and_reject_late_worker(self):
        self.assertEqual(connections["default"].settings_dict["NAME"], "test_law_eval")
        self.start["mode"] = "team"
        MaterialPage.objects.filter(material_id=self.key).update(text=long_page())
        self.begin()
        first = jobs.claim()
        self.assertTrue(jobs.execute(first))
        lost = jobs.claim()
        Step.objects.filter(name=lost.name).update(lease_until=timezone.now() - timedelta(seconds=1))
        code = """
import os
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings_test'
from django.conf import settings
assert settings.APP_ENV == 'test' and settings.DATABASES['default']['NAME'] == 'law_eval'
settings.DATABASES['default']['NAME'] = 'test_law_eval'
settings.MODEL_BACKEND = 'fixture'
import django
django.setup()
from apps.practice import analysis
ticket = analysis.claim()
assert analysis.execute(ticket)
print(ticket.name)
"""
        resumed = subprocess.check_output([sys.executable, "-B", "-c", code], timeout=45, text=True).strip()
        self.assertEqual(resumed, lost.name)
        self.assertFalse(jobs.execute(lost))
        self.assertEqual(Step.objects.get(name=first.name).attempts, 1)
        self.assertEqual(Step.objects.get(name=lost.name).attempts, 2)
        self.assertNotIn("report", self.latest())
        while ticket := jobs.claim():
            self.assertTrue(jobs.execute(ticket))
        self.assertEqual(self.latest()["status"], Run.REVIEW)
