"""R2 通过模型边界、持久化和旧建议采纳入口检查。"""
import json
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.practice.models import FactStatement, SkillSuggestion
from tests.integration import test_m2_materials


@override_settings(MODEL_BACKEND="ollama")
class EvidenceGuardTests(TestCase):
    def setUp(self):
        self.host = test_m2_materials.M2MaterialTests(methodName="test_import_receipt_preview_and_page_links")
        self.host.client = self.client
        self.host.setUp()
        self.matter, self.headers = self.host.filed_matter()
        text = "如果完成复核，甲方将支付尾款。\n第二批已签收。\n存档记录未签字。"
        receipt = self.host.upload(self.headers, self.matter, "scope.txt", text.encode(), "r2-scope")
        call_command("run_worker", "--once")
        self.material = receipt.json()["id"]
        detail = self.client.get(f"/api/v1/materials/{self.material}/", **self.headers)
        self.page = detail.json()["pages"][0]["page_number"]

    def propose(self, skill, candidate, quote, claim=""):
        item = dict(candidate=candidate, quote=quote, unknown="", next_step="核对原件")
        if skill == "fact_extract":
            item.update(amount="", currency="", direction="")
        else:
            item.update(supports=True)
        raw = json.dumps({"suggestions": [item]}, ensure_ascii=False)
        with patch("apps.practice.model_gateway.LocalModel.generate", return_value=raw):
            response = self.client.post(
                f"/api/v1/matters/{self.matter}/skills/",
                data=dict(skill=skill, source_material_id=self.material, source_page=self.page, claim=claim),
                content_type="application/json", **self.headers,
            )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["suggestions"][0]

    def accept(self, row):
        return self.client.post(f"/api/v1/suggestions/{row['id']}/accept/", **self.headers)

    def test_truncated_conditions_and_evidence(self):
        row = self.propose("fact_extract", "甲方已支付尾款", "支付尾款")
        self.assertEqual(row["status"], "refused")
        self.assertIn("前置条件", row["refusal"])
        self.assertEqual(self.accept(row).status_code, 400)
        evidence = self.propose("evidence", "支付尾款", "支付尾款", "支付尾款")
        self.assertEqual(evidence["status"], "refused")
        self.assertIsNot(evidence["supports"], True)
        self.assertFalse(FactStatement.objects.filter(matter_id=self.matter).exists())

    def test_old_proposal_rechecked_on_accept(self):
        row = self.propose("fact_extract", "第二批已签收", "第二批已签收")
        self.assertEqual(row["status"], "proposed")
        SkillSuggestion.objects.filter(pk=row["id"]).update(
            candidate="甲方已支付尾款", support_quote="支付尾款", supports=None, relation="")
        result = self.accept(row)
        self.assertEqual(result.status_code, 400)
        self.assertIn("前置条件", result.json()["detail"])
        self.assertFalse(FactStatement.objects.filter(matter_id=self.matter).exists())

    def test_direct_source_still_requires_user_acceptance(self):
        row = self.propose("fact_extract", "第二批已签收", "第二批已签收")
        self.assertFalse(FactStatement.objects.filter(matter_id=self.matter).exists())
        self.assertEqual(self.accept(row).status_code, 200)
        self.assertEqual(FactStatement.objects.get(matter_id=self.matter).status, FactStatement.OPEN)
