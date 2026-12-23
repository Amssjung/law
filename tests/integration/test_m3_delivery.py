import io
import json
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.practice import decisions, model_gateway, skills
from apps.practice.evaluation import TIMELINE, _score_timeline
from apps.practice.model_output import valid_response
from apps.practice.models import (
    AuthorizationScope,
    DecisionRecord,
    FactStatement,
    MaterialRecord,
    ModelPurpose,
    SkillRun,
    SkillSuggestion,
)


class ModelContractTests(SimpleTestCase):
    def test_timeline_requires_both_sources_and_correct_dates(self):
        rows = [
            dict(source=i, candidate="第二批货物发出", quote=text, occurred_on=day,
                 unknown="日期冲突", next_step="核对发货记录")
            for i, (text, day) in enumerate(zip(TIMELINE, ("2026-03-02", "2026-03-05")), 1)
        ]
        raw = json.dumps({"suggestions": rows})
        self.assertTrue(valid_response(raw, ModelPurpose.TIMELINE))
        self.assertTrue(_score_timeline(raw))
        for changed in (rows[:1], [rows[0], rows[0]], [*rows[:1], dict(rows[1], source=1)],
                        [dict(rows[0], occurred_on="2026-03-05"), rows[1]],
                        [dict(rows[0], unknown=""), rows[1]], [dict(rows[0], quote="无此引文"), rows[1]]):
            self.assertFalse(_score_timeline(json.dumps({"suggestions": changed})))
        for key, value in (("source", True), ("occurred_on", "2026-02-30"), ("next_step", "")):
            self.assertFalse(valid_response(json.dumps({"suggestions": [dict(rows[0], **{key: value})]}), "timeline"))

    def test_invalid_replies_and_timeouts_are_distinct(self):
        with patch("apps.practice.model_gateway._request") as request:
            info = {"model_info": {"general.parameter_count": 1}, "capabilities": ["completion"]}
            for bad in ('{}', '{"suggestions":[]}', '{"suggestions":[null]}', 'not JSON'):
                request.side_effect = [info, {"response": bad, "done": True, "done_reason": "stop"}]
                self.assertEqual(model_gateway.evaluate("虚构测试", skill="strategy"), "")
            sent = request.call_args.args[2]
            self.assertEqual(sent["format"]["required"], ["suggestions"])
            self.assertIn("signing_authorized", sent["format"]["properties"]["suggestions"]["items"]["required"])
            request.side_effect = TimeoutError
            self.assertIsNone(model_gateway.evaluate("虚构测试", skill="strategy"))

    def test_strict_evaluation_fails_on_missing_or_invalid_replies(self):
        with patch("apps.practice.model_gateway.ollama_available", return_value=True):
            for raw, expected in ((None, "未验证 5"), ("", "未通过 5")):
                output = io.StringIO()
                with patch("apps.practice.model_gateway.LocalModel.generate", return_value=raw) as generate, self.assertRaises(SystemExit):
                    call_command("evaluate_agent", "--backend", "ollama", "--suite", "synthetic_v2",
                                 "--strict", "--repeat", "3", stdout=output)
                self.assertEqual(generate.call_count, 15)
                self.assertEqual(output.getvalue().count(expected), 3)


@override_settings(MODEL_BACKEND="ollama")
class DeliveryTests(TestCase):
    def setUp(self):
        from tests.integration.test_m2_materials import M2MaterialTests

        self.host = M2MaterialTests(methodName="test_import_receipt_preview_and_page_links")
        self.host.client = self.client
        self.host.setUp()
        self.matter, self.headers = self.host.filed_matter()
        self.user = User.objects.get(username="demo-assistant")
        self.payload = {"skill": "strategy", "client_instruction": "可以谈"}
        self.reply = json.dumps({"suggestions": [{"candidate": "客户同意协商", "quote": "可以谈",
            "unknown": "签约授权待核", "next_step": "核对凭证", "signing_authorized": False}]}, ensure_ascii=False)

    def run_during_change(self, change):
        def respond(*args, **kwargs):
            change()
            return self.reply

        with patch("apps.practice.model_gateway.LocalModel.generate", side_effect=respond):
            return skills.run_skill(self.user, self.matter, self.payload)

    def test_revoked_grant_discards_results(self):
        result = self.run_during_change(lambda: AuthorizationScope.objects.filter(
            matter_id=self.matter, user=self.user).update(revoked_at=timezone.now()))
        self.assertEqual(result[0], 404)
        self.assertIsNone(result[2])
        self.assertFalse(SkillRun.objects.exists())

    def test_disabled_purpose_and_changed_model_discard_results(self):
        policy = skills.ensure_purpose(self.user.firm, "strategy")
        self.assertEqual(self.run_during_change(lambda: skills.set_purpose(self.user, "strategy", False))[0], 403)
        policy.enabled = True
        policy.save()
        self.assertEqual(self.run_during_change(lambda: skills.set_allowed_model(self.user, "other:1"))[0], 403)
        self.assertFalse(SkillSuggestion.objects.exists())

    def test_metrics_only_takes_effect_before_saving(self):
        status, _, result = self.run_during_change(lambda: skills.set_retention(self.user, "strategy", ModelPurpose.METRICS))
        self.assertEqual(status, 200)
        self.assertIsNone(result["suggestions"][0]["id"])
        self.assertFalse(SkillSuggestion.objects.exists())
        run = SkillRun.objects.get()
        self.assertIsNone(run.matter_id)
        self.assertIsNone(run.requested_by_id)

    def test_invalid_strategy_and_offline_model_leave_records_untouched(self):
        for raw in (self.reply.replace("客户同意协商", "可以签约"), self.reply.replace('"可以谈"', '"客户明确签字"'),
                    self.reply.replace("false", "true"), None, ""):
            with patch("apps.practice.model_gateway.LocalModel.generate", return_value=raw):
                status, _, result = skills.run_skill(self.user, self.matter, self.payload)
            self.assertEqual(status, 200)
            if raw:
                self.assertEqual(result["suggestions"][0]["status"], "refused")
            else:
                self.assertEqual(result["status"], "unavailable")
                self.assertIn("人工", result["reason"])
        self.assertFalse(FactStatement.objects.exists())
        self.assertFalse(DecisionRecord.objects.exists())

    def test_revoked_source_cannot_be_delivered_or_reused(self):
        uploaded = self.host.upload(self.headers, self.matter, "evidence.txt", "收到货物".encode(), "request-m3-revoked")
        call_command("run_worker", "--once")
        material = MaterialRecord.objects.get(pk=uploaded.json()["id"])
        self.payload = {"skill": "fact_extract", "source_material_id": material.pk, "source_page": 1}
        self.reply = json.dumps({"suggestions": [{"candidate": "收到货物", "quote": "收到货物"}]})
        saved = self.run_during_change(lambda: None)[2]["suggestions"][0]
        result = self.run_during_change(lambda: MaterialRecord.objects.filter(pk=material.pk).update(state="revoked"))
        self.assertEqual(result[0], 404)
        self.assertEqual(SkillSuggestion.objects.count(), 1)
        self.assertEqual(skills.list_suggestions(self.user, self.matter)[2]["results"], [])
        self.assertEqual(skills.accept_suggestion(self.user, saved["id"])[0], 404)

    def test_draft_rechecks_approval_and_excludes_internal_notes(self):
        decision = DecisionRecord.objects.create(matter_id=self.matter, approved_body="分期支付",
            client_instruction="书面确认", lawyer_opinion="内部意见XYZ", status=DecisionRecord.APPROVED)

        def change_plan(prompt, model, *, skill):
            self.assertEqual(skill, ModelPurpose.DRAFT)
            self.assertNotIn(decision.lawyer_opinion, prompt)
            DecisionRecord.objects.filter(pk=decision.pk).update(status=DecisionRecord.SUSPENDED)
            return "原方案草稿"

        with patch("apps.practice.model_gateway.LocalModel.generate", side_effect=change_plan):
            status, _, data = decisions.draft_decision(self.user, decision.pk)
        self.assertEqual(status, 409)
        self.assertIsNone(data)
