"""V06。用真实业务入口串起候选、核算、决策、履行和归属撤回。"""
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.practice.models import (
    DecisionRecord, EvidenceLink, FactHistory, FactStatement, Issue, MaterialRecord, ModelPurpose,
)
from tests.integration.test_m7_ops import material_host


class Scenario:
    def prepare(self):
        self.host = material_host(self)
        self.mid, self.headers = self.host.filed_matter()
        self.base = f"matters/{self.mid}"
        self.claim = self.post(f"{self.base}/facts", 201, fact_type="client_claim", body="客户称尚欠八十万",
                               amount="800000.00", currency="CNY")
        self.receipt = self.income("V06-A", "100,000")
        self.amounts = dict(claim_fact_id=self.claim["id"], receipt_fact_id=self.receipt["id"])

    def post(self, path, status=200, **data):
        result = self.client.post(f"/api/v1/{path}/", data, content_type="application/json", **self.headers)
        self.assertEqual(result.status_code, status, result.content)
        return result.json()

    def income(self, serial, amount):
        data = f"方向：收入\n金额：{amount} 元\n银行流水号：{serial}\n附言：货款\n"
        response = self.host.upload(self.headers, self.mid, "test.txt", data.encode(), "ai4-bank-" + serial)
        self.assertEqual(response.status_code, 201)
        call_command("run_worker", "--once")
        row = self.post(f"{self.base}/skills", skill="fact_extract",
                        source_material_id=response.json()["id"], source_page=1)["suggestions"][0]
        fact = self.post(f"suggestions/{row['id']}/accept")["fact"]
        return self.post(f"facts/{fact['id']}/confirm", record_version=fact["record_version"])

    def attribute(self, row, value):
        return self.post(f"facts/{row['id']}/attribute", record_version=row["record_version"], attribution=value)

    def reconcile(self):
        self.receipt = self.attribute(self.receipt, "this_matter")
        return self.post(f"{self.base}/reconcile", 201, **self.amounts)["balance"]

    def decision(self, balance=None, approve=True):
        body = "依据核算方案协商" if balance else "独立和解方案"
        row = self.post(f"{self.base}/decisions", 201, basis_balance_id=balance, approved_body=body,
                        client_instruction="客户书面同意本方案")
        if not approve:
            return row
        return self.post(f"decisions/{row['id']}/approve", record_version=row["record_version"])

    def get(self, path="provenance"):
        response = self.client.get(f"/api/v1/{self.base}/{path}/", **self.headers)
        self.assertEqual(response.status_code, 200)
        return response.json()


@override_settings(MODEL_BACKEND="fixture")
class TraceTests(Scenario, TestCase):
    def setUp(self):
        self.prepare()

    def test_v06_withdraw_keeps_terms_and_original(self):
        self.post(f"{self.base}/reconcile", 400, **self.amounts)
        self.assertFalse(self.get()["balances"])
        balance = self.reconcile()
        self.assertEqual(balance["amount"], "700000.00")
        plan, independent = self.decision(balance["id"]), self.decision()
        self.assertEqual(self.post(f"decisions/{plan['id']}/draft")["status"], "completed")
        from tests.integration.test_m5_fulfillment import M5FulfillmentTests

        host = M5FulfillmentTests(methodName="test_first_installment_leaves_second_pending")
        host.host, host.matter_id, host.client = self.host, self.mid, self.client
        host.assistant, host.lawyer = self.headers, self.host.auth("demo-lawyer")
        standing = self.get("standing")
        self.post(f"{self.base}/standing", record_version=standing["record_version"], settlement_amount="600000.00")
        first = host.add_obligation("首期")
        host.add_obligation("次期")
        host.attach_and_writeoff(first["created_id"], host.upload_voucher("ai4-voucher-01"))
        self.assertEqual(self.get("standing")["amounts"]["reconciled_balance"], "700000.00")
        self.attribute(self.receipt, "unverified")
        report = self.get()
        self.assertEqual(self.get("standing")["amounts"], {
            "client_statement": "800000.00", "reconciled_balance": None,
            "settlement_amount": "600000.00", "remaining_unverified": "300000.00",
        })
        self.assertEqual(report["settlement"]["remaining"], "300000.00")
        self.assertTrue(report["settlement"]["fixed"])
        self.assertEqual(report["facts"][0]["body"], "客户称尚欠八十万")
        old = report["balances"][0]
        self.assertFalse(old["current"])
        self.assertEqual(old["sources"]["receipts"][0]["attribution"], "this_matter")
        self.assertEqual(old["sources"]["claim"]["id"], self.claim["id"])
        self.assertEqual([d["id"] for d in old["decisions"]], [plan["id"]])
        self.assertEqual(len(old["decisions"][0]["draft_events"]), 1)
        self.assertEqual(report["unlinked"], [independent["id"]])
        self.assertEqual(self.post(f"decisions/{independent['id']}/draft")["status"], "completed")
        self.post(f"decisions/{plan['id']}/draft", 409)
        self.post(f"decisions/{plan['id']}/execution", 409, execution_note="测试", record_version=plan["record_version"])
        self.assertEqual(DecisionRecord.objects.get(pk=plan["id"]).status, "approved")
        self.assertTrue(self.get("decisions")["results"][0]["needs_review"])

    def test_pending_approval_old_version_and_reconfirmation(self):
        original = self.reconcile()
        plan = self.decision(original["id"], approve=False)
        pending = self.attribute(self.receipt, "unverified")
        self.post(f"facts/{self.receipt['id']}/attribute", 409, record_version=self.receipt["record_version"],
                  attribution="this_matter")
        self.attribute(pending, "this_matter")
        rows = self.get()["balances"]
        self.assertEqual([row["current"] for row in rows], [False, True])
        self.assertEqual(rows[0]["amount"], rows[1]["amount"])
        self.post(f"decisions/{plan['id']}/approve", 409, record_version=plan["record_version"])
        self.post(f"{self.base}/decisions", 409, basis_balance_id=original["id"])

    def test_multi_transaction_history_keeps_every_support(self):
        first = self.reconcile()
        second = self.attribute(self.income("V06-B", "50,000"), "this_matter")
        self.post(f"{self.base}/reconcile", 201, claim_fact_id=self.claim["id"], receipt_fact_id=second["id"])
        self.attribute(second, "unrelated")
        rows = self.get()["balances"]
        self.assertEqual([len(b["sources"]["receipts"]) for b in rows], [1, 2, 1])
        self.assertEqual([b["amount"] for b in rows], ["700000.00", "650000.00", "700000.00"])
        self.assertEqual(rows[0]["id"], first["id"])
        self.assertEqual(self.get("standing")["amounts"]["reconciled_balance"], "700000.00")

    def test_change_during_draft_cannot_deliver(self):
        plan = self.decision(self.reconcile()["id"])
        def change(_source):
            self.attribute(self.receipt, "unrelated")
            return "旧草稿"

        with patch("apps.practice.decisions.fixture_draft", side_effect=change):
            self.post(f"decisions/{plan['id']}/draft", 409)
        self.assertEqual(self.get()["balances"][0]["decisions"][0]["draft_events"], [])

    def test_metrics_only_draft_has_no_linked_receipt(self):
        plan = self.decision(self.reconcile()["id"])
        from apps.practice.skills import ensure_purpose

        policy = ensure_purpose(DecisionRecord.objects.get(pk=plan["id"]).matter.firm, ModelPurpose.DRAFT)
        policy.retention = ModelPurpose.METRICS
        policy.save()
        self.post(f"decisions/{plan['id']}/draft")
        self.assertFalse(self.get()["balances"][0]["decisions"][0]["draft_events"])

    def test_candidate_and_evidence_remain_distinct(self):
        fact = FactStatement.objects.get(pk=self.receipt["id"])
        issue = Issue.objects.create(matter_id=self.mid, title="付款归属")
        EvidenceLink.objects.create(issue=issue, material=fact.source_material, page_number=1,
                                    supports=False, support_scope="payment", limitation="仅有入账，不证明归属")
        result = self.get()
        self.assertEqual(result["facts"][1]["suggestion"], result["candidates"][0]["id"])
        self.assertIn("100,000", result["candidates"][0]["support_quote"])
        self.assertFalse(result["evidence"][0]["supports"])
        self.assertEqual(result["facts"][1]["attribution"], "unverified")
        MaterialRecord.objects.filter(pk=fact.source_material_id).update(state=MaterialRecord.REVOKED)
        hidden = self.get()
        self.assertFalse(hidden["candidates"] or hidden["evidence"])
        self.assertEqual(hidden["facts"][1]["body"], "")

    def test_original_statement_and_version_survive_edit(self):
        self.reconcile()
        self.post(f"facts/{self.claim['id']}", body="客户补充了陈述", record_version=self.claim["record_version"])
        report = self.get()
        self.assertEqual(report["facts"][0]["history"][0]["body"], self.claim["body"])
        self.assertFalse(any(b["current"] for b in report["balances"]))
        self.assertIsNone(self.get("standing")["amounts"]["reconciled_balance"])
        self.assertFalse(report["balances"][0]["current"])

    def test_unknown_or_other_matter_basis_rejected(self):
        balance = self.reconcile()
        self.post(f"{self.base}/decisions", 404, basis_balance_id=self.receipt["id"])
        self.post(f"{self.base}/decisions", 400, basis_balance_id=True)
        mid, other = self.host.filed_matter()
        self.headers = other
        self.post(f"matters/{mid}/decisions", 404, basis_balance_id=balance["id"])
        denied = self.client.get(f"/api/v1/{self.base}/provenance/", **self.host.auth("demo-reviewer"))
        self.assertEqual(denied.status_code, 404)

    def test_failed_restatement_rolls_back_with_history(self):
        self.reconcile()
        with patch("apps.practice.decisions._apply_balance", return_value="currency"):
            self.post(f"facts/{self.receipt['id']}/attribute", 400, record_version=self.receipt["record_version"],
                      attribution="unverified")
        self.assertEqual(FactHistory.objects.count(), 1)
        self.assertTrue(self.get()["balances"][0]["current"])
        self.assertEqual(FactStatement.objects.get(pk=self.receipt["id"]).attribution, "this_matter")

    def test_archived_matter_refuses_changes(self):
        self.reconcile()
        from apps.practice.fulfillment import ensure_standing
        state = ensure_standing(FactStatement.objects.get(pk=self.receipt["id"]).matter)
        state.archive_locked = True
        state.save()
        self.post(f"facts/{self.receipt['id']}/attribute", 403, record_version=self.receipt["record_version"],
                  attribution="unverified")
        self.assertTrue(self.get()["balances"][0]["current"])

    def test_same_attribution_no_restatement_or_duplicate_history(self):
        balance = self.reconcile()
        same = self.attribute(self.receipt, "this_matter")
        self.assertEqual(same["record_version"], self.receipt["record_version"])
        self.assertEqual(len(self.get()["balances"]), 1)
        self.assertEqual(FactHistory.objects.count(), 1)
        self.post(f"facts/{balance['id']}/attribute", 400, record_version=balance["record_version"],
                  attribution="unverified")

    def test_authorization_and_revision_cannot_drop_stale_basis(self):
        balance = self.reconcile()
        plan = self.decision(balance["id"])
        row = self.attribute(self.receipt, "unverified")
        self.headers = self.host.auth("demo-lawyer")
        self.post(f"decisions/{plan['id']}/authorize", 409, review_status="granted",
                  record_version=plan["record_version"])
        common = dict(record_version=plan["record_version"], approved_body="按新核算版本协商")
        self.post(f"decisions/{plan['id']}/revise", 409, **common)
        self.post(f"decisions/{plan['id']}/revise", 400, basis_balance_id=None, **common)
        self.attribute(row, "this_matter")
        latest = self.get()["balances"][-1]
        replacement = self.post(f"decisions/{plan['id']}/revise", basis_balance_id=latest["id"], **common)
        self.assertEqual(replacement["basis_balance_id"], latest["id"])
        self.assertEqual(replacement["status"], "pending")
