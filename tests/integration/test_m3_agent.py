import io
import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from pypdf import PdfWriter

from apps.accounts.models import AuditEvent
from apps.practice.models import (
    BalanceReconciliation,
    DecisionRecord,
    EvidenceLink,
    SigningAuthorization,
    SigningReview,
    FactStatement,
    SkillRun,
    SkillSuggestion,
)
from apps.practice.skills import build_fact_prompt

PASSWORD = "local-test-password"
ROOT = Path(__file__).resolve().parents[2]
MARKER = "内部策略标记ZXQ3841"


class M3AgentTests(TestCase):
    def setUp(self):
        from tests.integration.test_m2_materials import M2MaterialTests

        self.host = M2MaterialTests(methodName="test_import_receipt_preview_and_page_links")
        self.host.client = self.client
        self.host.setUp()

    def filed_matter(self):
        return self.host.filed_matter()

    def upload(self, headers, matter_id, name, data, request_id):
        return self.host.upload(headers, matter_id, name, data, request_id)

    def auth(self, username):
        return self.host.auth(username)

    def authorization(self, version, voucher, granted=True):
        payload = {
            "record_version": version,
            "signing_voucher": voucher,
            "authorizer": "示例授权人",
            "scope": "签署当前已确认方案",
            "valid_until": "2027-12-31",
        }
        if granted:
            payload["review_status"] = "granted"
        return payload

    def page_of(self, headers, material_id):
        detail = self.client.get(f"/api/v1/materials/{material_id}/", **headers)
        self.assertEqual(detail.status_code, 200, detail.content)
        return detail.json()["pages"][0]["page_number"]

    def test_amounts_stay_separate_until_attribution_is_confirmed(self):
        matter_id, headers = self.filed_matter()
        statement = self.upload(headers, matter_id, "client-statement.txt", "原话：对方还欠我八十万。\n未附到账凭证。".encode(), "request-m3-claim")
        bank = self.upload(headers, matter_id, "bank.txt", "方向：收入\n金额：100,000 元\n银行流水号：BNK-100\n附言：货款\n".encode(), "request-m3-bank")
        call_command("run_worker", "--once")
        claim_page = self.page_of(headers, statement.json()["id"])
        bank_page = self.page_of(headers, bank.json()["id"])
        extracted = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={"skill": "fact_extract", "source_material_id": statement.json()["id"], "source_page": claim_page},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(extracted.status_code, 200, extracted.content)
        self.assertTrue(extracted.json()["simulated"])
        self.assertEqual(extracted.json()["label"], "模拟结果")
        suggestions = extracted.json()["suggestions"]
        self.assertEqual(suggestions[0]["amount"], "800000.00")
        self.assertEqual(suggestions[0]["currency"], "")
        self.assertEqual(suggestions[0]["status"], "refused")
        self.assertIn("币种不明确", suggestions[0]["refusal"])
        self.assertNotIn("700000.00", [item["amount"] for item in suggestions])
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id).count(), 0)
        blocked_claim = self.client.post(f"/api/v1/suggestions/{suggestions[0]['id']}/accept/", **headers)
        self.assertEqual(blocked_claim.status_code, 400, blocked_claim.content)
        self.assertEqual(blocked_claim.json()["detail"], "这条建议没有通过引文核对，不能采纳")
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id).count(), 0)
        claim = self._cny_claim(headers, matter_id)
        self.assertEqual(claim["status"], "open")
        self.assertEqual(claim["amount"], "800000.00")
        self.assertEqual(claim["currency"], "CNY")
        income = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={"skill": "fact_extract", "source_material_id": bank.json()["id"], "source_page": bank_page},
            content_type="application/json",
            **headers,
        )
        receipt_suggestion = next(item for item in income.json()["suggestions"] if item["direction"] == "income")
        self.assertEqual(receipt_suggestion["amount"], "100000.00")
        self.assertIn("归属待核", receipt_suggestion["unknown"])
        saved = self.client.post(f"/api/v1/suggestions/{receipt_suggestion['id']}/accept/", **headers)
        receipt = saved.json()["fact"]
        blocked = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked.status_code, 400, blocked.content)
        self.assertEqual(blocked.json()["detail"], "到账归属尚未确认，不能改写余额")
        confirmed = self.client.post(
            f"/api/v1/facts/{receipt['id']}/confirm/",
            data={"record_version": receipt["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        attributed = self.client.post(
            f"/api/v1/facts/{receipt['id']}/attribute/",
            data={"record_version": confirmed.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(attributed.status_code, 200, attributed.content)
        balanced = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(balanced.status_code, 201, balanced.content)
        self.assertEqual(balanced.json()["balance"]["amount"], "700000.00")
        self.assertEqual(balanced.json()["claim"]["amount"], "800000.00")
        self.assertEqual(balanced.json()["claim"]["body"], claim["body"])
        self.assertEqual(FactStatement.objects.get(pk=claim["id"]).amount, Decimal("800000.00"))
        again = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(again.status_code, 400, again.content)
        self.assertEqual(again.json()["detail"], "这笔到账已经核对过，不能重复抵扣")
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id, origin="balance").count(), 1)
        reused = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": balanced.json()["balance"]["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(reused.status_code, 400, reused.content)
        self.assertEqual(reused.json()["detail"], "核对后的余额不能再次抵扣")
        self.assertFalse(FactStatement.objects.filter(matter_id=matter_id, origin="balance", amount=Decimal("100000.00")).exists())

    def _cny_claim(self, headers, matter_id):
        created = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "客户陈述对方尚欠八十万", "amount": "800000.00", "currency": "CNY", "fact_type": "client_claim"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(created.status_code, 201, created.content)
        return created.json()

    def _confirmed_income(self, headers, matter_id, name, text, request_id):
        uploaded = self.upload(headers, matter_id, name, text.encode(), request_id)
        call_command("run_worker", "--once")
        extracted = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={
                "skill": "fact_extract",
                "source_material_id": uploaded.json()["id"],
                "source_page": self.page_of(headers, uploaded.json()["id"]),
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(extracted.status_code, 200, extracted.content)
        suggestion = next(item for item in extracted.json()["suggestions"] if item["direction"] == "income")
        saved = self.client.post(f"/api/v1/suggestions/{suggestion['id']}/accept/", **headers)
        self.assertEqual(saved.status_code, 200, saved.content)
        confirmed = self.client.post(
            f"/api/v1/facts/{saved.json()['fact']['id']}/confirm/",
            data={"record_version": saved.json()["fact"]["record_version"]},
            content_type="application/json",
            **headers,
        )
        attributed = self.client.post(
            f"/api/v1/facts/{saved.json()['fact']['id']}/attribute/",
            data={"record_version": confirmed.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(attributed.status_code, 200, attributed.content)
        return suggestion, attributed.json()

    def test_bank_statement_amount_keeps_grouped_digits_and_cents(self):
        matter_id, headers = self.filed_matter()
        fixture = (ROOT / "fixtures" / "synthetic" / "bank-statement.txt").read_text(encoding="utf-8")
        suggestion, _fact = self._confirmed_income(headers, matter_id, "bank-statement.txt", fixture, "request-m3-bank-fixture")
        self.assertEqual(suggestion["amount"], "100000.00")
        self.assertIn("100,000", suggestion["support_quote"])
        cents, _cents_fact = self._confirmed_income(
            headers,
            matter_id,
            "cents.txt",
            "方向：收入\n金额：99,999.99 元\n",
            "request-m3-cents",
        )
        self.assertEqual(cents["amount"], "99999.99")

    def test_successive_receipts_share_one_balance(self):
        matter_id, headers = self.filed_matter()
        claim = self._cny_claim(headers, matter_id)
        _first, receipt_a = self._confirmed_income(headers, matter_id, "ten.txt", "方向：收入\n金额：100,000 元\n银行流水号：BNK-100\n", "request-m3-ten")
        _second, receipt_b = self._confirmed_income(headers, matter_id, "five.txt", "方向：收入\n金额：50,000 元\n银行流水号：BNK-050\n", "request-m3-five")
        first = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt_a["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(first.json()["balance"]["amount"], "700000.00")
        second = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt_b["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(second.status_code, 201, second.content)
        self.assertEqual(second.json()["balance"]["amount"], "650000.00")
        self.assertEqual(second.json()["claim"]["amount"], "800000.00")
        self.assertEqual(FactStatement.objects.get(pk=first.json()["balance"]["id"]).status, FactStatement.SUPERSEDED)
        reconfirm = self.client.post(
            f"/api/v1/facts/{first.json()['balance']['id']}/confirm/",
            data={"record_version": first.json()["balance"]["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(reconfirm.status_code, 400, reconfirm.content)
        self.assertEqual(reconfirm.json()["detail"], "历史余额只能查阅，不能重新确认")
        self.assertEqual(FactStatement.objects.get(pk=first.json()["balance"]["id"]).status, FactStatement.SUPERSEDED)
        confirmed = FactStatement.objects.filter(matter_id=matter_id, origin="balance", status=FactStatement.CONFIRMED)
        self.assertEqual(confirmed.count(), 1)
        self.assertEqual(confirmed.get().amount, Decimal("650000.00"))
        unrelated = self.client.post(
            f"/api/v1/facts/{receipt_a['id']}/attribute/",
            data={"record_version": receipt_a["record_version"], "attribution": "unrelated"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(unrelated.status_code, 200, unrelated.content)
        self.assertEqual(FactStatement.objects.get(pk=second.json()["balance"]["id"]).status, FactStatement.SUPERSEDED)
        remaining = FactStatement.objects.filter(matter_id=matter_id, origin="balance", status=FactStatement.CONFIRMED)
        self.assertEqual(remaining.count(), 1)
        replaced_balance = remaining.get()
        self.assertEqual(replaced_balance.amount, Decimal("750000.00"))
        self.assertEqual(FactStatement.objects.get(pk=claim["id"]).amount, Decimal("800000.00"))
        restored = self.client.post(
            f"/api/v1/facts/{receipt_a['id']}/attribute/",
            data={"record_version": unrelated.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(restored.status_code, 200, restored.content)
        again = FactStatement.objects.filter(matter_id=matter_id, origin="balance", status=FactStatement.CONFIRMED)
        self.assertEqual(again.count(), 1)
        self.assertEqual(again.get().amount, Decimal("650000.00"))
        self.assertEqual(FactStatement.objects.get(pk=replaced_balance.id).status, FactStatement.SUPERSEDED)

    def test_reextracted_receipt_is_deducted_once(self):
        matter_id, headers = self.filed_matter()
        claim = self._cny_claim(headers, matter_id)
        text = "方向：收入\n金额：100,000 元\n账户名：示例供应商\n记账日期：2026-02-11\n交易对方：示例买方\n银行流水号：BNK-100\n附言：货款\n"
        _first, receipt = self._confirmed_income(headers, matter_id, "ten.txt", text, "request-m3-same-ten")
        _second, other = self._confirmed_income(headers, matter_id, "five.txt", "方向：收入\n金额：50,000 元\n银行流水号：BNK-050\n附言：另一笔\n", "request-m3-same-five")
        first = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        second = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": other["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(second.status_code, 201, second.content)
        self.assertEqual(second.json()["balance"]["amount"], "650000.00")
        source = FactStatement.objects.get(pk=receipt["id"])
        repeat = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={"skill": "fact_extract", "source_material_id": source.source_material_id, "source_page": source.source_page},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(repeat.status_code, 200, repeat.content)
        saved = self.client.post(f"/api/v1/suggestions/{repeat.json()['suggestions'][0]['id']}/accept/", **headers)
        confirmed = self.client.post(
            f"/api/v1/facts/{saved.json()['fact']['id']}/confirm/",
            data={"record_version": saved.json()["fact"]["record_version"]},
            content_type="application/json",
            **headers,
        )
        attributed = self.client.post(
            f"/api/v1/facts/{saved.json()['fact']['id']}/attribute/",
            data={"record_version": confirmed.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        duplicate = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": attributed.json()["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(duplicate.status_code, 400, duplicate.content)
        self.assertEqual(duplicate.json()["detail"], "这笔交易已经核对过，不能重复抵扣")
        uploaded = self.upload(headers, matter_id, "ten-again.txt", text.encode(), "request-m3-same-again")
        call_command("run_worker", "--once")
        extracted_again = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={
                "skill": "fact_extract",
                "source_material_id": uploaded.json()["id"],
                "source_page": self.page_of(headers, uploaded.json()["id"]),
            },
            content_type="application/json",
            **headers,
        )
        saved_again = self.client.post(f"/api/v1/suggestions/{extracted_again.json()['suggestions'][0]['id']}/accept/", **headers)
        confirmed_again = self.client.post(
            f"/api/v1/facts/{saved_again.json()['fact']['id']}/confirm/",
            data={"record_version": saved_again.json()["fact"]["record_version"]},
            content_type="application/json",
            **headers,
        )
        attributed_again = self.client.post(
            f"/api/v1/facts/{saved_again.json()['fact']['id']}/attribute/",
            data={"record_version": confirmed_again.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        duplicate_upload = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": attributed_again.json()["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(duplicate_upload.status_code, 400, duplicate_upload.content)
        self.assertEqual(duplicate_upload.json()["detail"], "这笔交易已经核对过，不能重复抵扣")
        confirmed_balances = FactStatement.objects.filter(matter_id=matter_id, origin="balance", status=FactStatement.CONFIRMED)
        self.assertEqual(confirmed_balances.count(), 1)
        self.assertEqual(confirmed_balances.get().amount, Decimal("650000.00"))
        self.assertEqual(FactStatement.objects.get(pk=claim["id"]).amount, Decimal("800000.00"))
        self.assertEqual(first.status_code, 201)

    def test_serial_number_is_the_transaction_identity(self):
        matter_id, headers = self.filed_matter()
        claim = self._cny_claim(headers, matter_id)
        shared = "方向：收入\n金额：100,000 元\n记账日期：2026-02-11\n交易对方：示例买方\n"
        _one, first_receipt = self._confirmed_income(headers, matter_id, "one.txt", shared + "银行流水号：BNK-001\n附言：货款\n", "request-m3-serial-1")
        _two, second_receipt = self._confirmed_income(headers, matter_id, "two.txt", shared + "银行流水号：BNK-002\n附言：货款\n", "request-m3-serial-2")
        first = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": first_receipt["id"]},
            content_type="application/json",
            **headers,
        )
        second = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": second_receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(second.status_code, 201, second.content)
        self.assertEqual(second.json()["balance"]["amount"], "600000.00")
        _three, repeated = self._confirmed_income(headers, matter_id, "one-again.txt", shared + "银行流水号：BNK-001\n", "request-m3-serial-3")
        duplicate = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": repeated["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(duplicate.status_code, 400, duplicate.content)
        self.assertEqual(duplicate.json()["detail"], "这笔交易已经核对过，不能重复抵扣")
        _four, unclear = self._confirmed_income(headers, matter_id, "unclear.txt", shared + "附言：货款\n", "request-m3-serial-4")
        held = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": unclear["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(held.status_code, 400, held.content)
        self.assertEqual(held.json()["detail"], "这笔交易缺少银行流水号，不能直接抵扣，请先人工核对")
        confirmed = FactStatement.objects.filter(matter_id=matter_id, origin="balance", status=FactStatement.CONFIRMED)
        self.assertEqual(confirmed.count(), 1)
        self.assertEqual(confirmed.get().amount, Decimal("600000.00"))
        self.assertEqual(first.status_code, 201)

    def test_balance_is_recalculated_from_valid_transactions(self):
        matter_id, headers = self.filed_matter()
        claim = self._cny_claim(headers, matter_id)
        _suggestion, receipt = self._confirmed_income(
            headers,
            matter_id,
            "ten.txt",
            "方向：收入\n金额：100,000 元\n银行流水号：BNK-100\n",
            "request-m3-balance-ten",
        )
        balanced = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(balanced.status_code, 201, balanced.content)
        balance = balanced.json()["balance"]
        rewritten = self.client.post(
            f"/api/v1/facts/{balance['id']}/",
            data={"body": "改成别的数字", "record_version": balance["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(rewritten.status_code, 400, rewritten.content)
        self.assertEqual(rewritten.json()["detail"], "余额由有效交易计算，不能直接修改")
        kept = FactStatement.objects.get(pk=balance["id"])
        self.assertEqual(kept.status, FactStatement.CONFIRMED)
        self.assertEqual(kept.amount, Decimal("700000.00"))
        opened = self.client.post(
            f"/api/v1/facts/{receipt['id']}/",
            data={"body": "这笔到账重新待核", "record_version": receipt["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(opened.status_code, 200, opened.content)
        self.assertEqual(opened.json()["status"], "open")
        self.assertEqual(FactStatement.objects.get(pk=balance["id"]).status, FactStatement.SUPERSEDED)
        self.assertFalse(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", status=FactStatement.CONFIRMED).exists()
        )

    def test_every_record_of_a_transaction_decides_whether_it_still_counts(self):
        matter_id, headers = self.filed_matter()
        created = self._cny_claim(headers, matter_id)
        claim = FactStatement.objects.get(pk=created["id"])
        self.client.post(
            f"/api/v1/facts/{claim.id}/confirm/",
            data={"record_version": claim.record_version},
            content_type="application/json",
            **headers,
        )
        text = "方向：收入\n金额：100,000 元\n银行流水号：BNK-100\n"
        _first, receipt = self._confirmed_income(headers, matter_id, "shared-a.txt", text, "request-m3-shared-a")
        _second, duplicate = self._confirmed_income(headers, matter_id, "shared-b.txt", text, "request-m3-shared-b")
        kept = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim.id, "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        blocked = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim.id, "receipt_fact_id": duplicate["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(kept.status_code, 201, kept.content)
        self.assertEqual(blocked.status_code, 400, blocked.content)
        self.assertEqual(blocked.json()["detail"], "这笔交易已经核对过，不能重复抵扣")
        for row in (receipt, duplicate):
            changed = self.client.post(
                f"/api/v1/facts/{row['id']}/attribute/",
                data={"record_version": row["record_version"], "attribution": "unrelated"},
                content_type="application/json",
                **headers,
            )
            self.assertEqual(changed.status_code, 200, changed.content)
        confirmed = FactStatement.objects.filter(matter_id=matter_id, origin="balance", status=FactStatement.CONFIRMED)
        self.assertEqual(confirmed.count(), 0)
        claim.refresh_from_db()
        self.assertEqual(claim.amount, Decimal("800000.00"))
        self.assertEqual(claim.status, FactStatement.CONFIRMED)

    def test_pending_grant_is_not_authority_and_a_new_voucher_replaces_the_old_one(self):
        matter_id, headers = self.filed_matter()
        lawyer = self.auth("demo-lawyer")
        created = self.client.post(
            f"/api/v1/matters/{matter_id}/decisions/",
            data={"client_instruction": "书面确认协议定稿", "approved_body": "方案A", "lawyer_opinion": "条款已核对"},
            content_type="application/json",
            **headers,
        )
        decision_id = created.json()["id"]
        approved = self.client.post(
            f"/api/v1/decisions/{decision_id}/approve/",
            data={"record_version": created.json()["record_version"]},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(approved.status_code, 200, approved.content)
        pending = self.client.post(
            f"/api/v1/decisions/{decision_id}/authorize/",
            data=self.authorization(approved.json()["record_version"], "签约授权待确认", granted=False),
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(pending.status_code, 400, pending.content)
        self.assertEqual(pending.json()["detail"], "请选择授权成立、审核不通过或撤销已有授权")
        for phrase in ("客户未授权签署", "客户没有同意签署"):
            rejected = self.client.post(
                f"/api/v1/decisions/{decision_id}/authorize/",
                data=self.authorization(approved.json()["record_version"], phrase, granted=False),
                content_type="application/json",
                **lawyer,
            )
            self.assertEqual(rejected.status_code, 400, rejected.content)
            self.assertEqual(rejected.json()["detail"], "请选择授权成立、审核不通过或撤销已有授权")
        self.assertEqual(SigningAuthorization.objects.filter(decision_id=decision_id).count(), 0)
        first = self.client.post(
            f"/api/v1/decisions/{decision_id}/authorize/",
            data=self.authorization(approved.json()["record_version"], "授权代表出具确认函 DEMO-AUTH-A，确认可以签署"),
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(first.status_code, 200, first.content)
        self.assertNotEqual(first.json()["record_version"], approved.json()["record_version"])
        stale = self.client.post(
            f"/api/v1/decisions/{decision_id}/authorize/",
            data=self.authorization(approved.json()["record_version"], "授权代表出具确认函 DEMO-AUTH-B，确认可以签署"),
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(stale.status_code, 409, stale.content)
        second = self.client.post(
            f"/api/v1/decisions/{decision_id}/authorize/",
            data=self.authorization(first.json()["record_version"], "授权代表出具确认函 DEMO-AUTH-B，确认可以签署"),
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(second.status_code, 200, second.content)
        self.assertTrue(second.json()["signing_authorized"])
        self.assertEqual(second.json()["signing_voucher"], "授权代表出具确认函 DEMO-AUTH-B，确认可以签署")
        self.assertEqual(SigningAuthorization.objects.filter(decision_id=decision_id, status=SigningAuthorization.ACTIVE).count(), 1)
        self.assertEqual(SigningAuthorization.objects.filter(decision_id=decision_id, status=SigningAuthorization.REPLACED).count(), 1)
        reused = self.client.post(
            f"/api/v1/decisions/{decision_id}/authorize/",
            data=self.authorization(second.json()["record_version"], "授权代表出具确认函 DEMO-AUTH-A，确认可以签署"),
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(reused.status_code, 400, reused.content)
        self.assertEqual(reused.json()["detail"], "这份授权凭证已经绑定过方案版本，条款变更后须取得新的授权")
        revoked = self.client.post(
            f"/api/v1/decisions/{decision_id}/authorize/",
            data=self.authorization(second.json()["record_version"], "签约授权已撤销", granted=False),
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(revoked.status_code, 400, revoked.content)
        self.assertEqual(revoked.json()["detail"], "请选择授权成立、审核不通过或撤销已有授权")
        self.assertEqual(SigningAuthorization.objects.filter(decision_id=decision_id, status=SigningAuthorization.ACTIVE).count(), 1)
        self.assertEqual(DecisionRecord.objects.get(pk=decision_id).signing_voucher, "授权代表出具确认函 DEMO-AUTH-B，确认可以签署")

    def test_rejection_and_revocation_are_saved_and_end_an_existing_grant(self):
        matter_id, headers = self.filed_matter()
        lawyer = self.auth("demo-lawyer")
        assistant = self.auth("demo-assistant")
        created = self.client.post(
            f"/api/v1/matters/{matter_id}/decisions/",
            data={"client_instruction": "书面确认协议定稿", "approved_body": "方案A"},
            content_type="application/json",
            **headers,
        )
        approved = self.client.post(
            f"/api/v1/decisions/{created.json()['id']}/approve/",
            data={"record_version": created.json()["record_version"]},
            content_type="application/json",
            **lawyer,
        )
        decision_id = created.json()["id"]
        blocked = self.client.post(
            f"/api/v1/decisions/{decision_id}/authorize/",
            data={**self.authorization(approved.json()["record_version"], "客户不同意签约"), "review_status": "rejected"},
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(blocked.status_code, 403, blocked.content)
        rejected = self.client.post(
            f"/api/v1/decisions/{decision_id}/authorize/",
            data={**self.authorization(approved.json()["record_version"], "客户不同意签约"), "review_status": "rejected"},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(rejected.status_code, 200, rejected.content)
        self.assertFalse(rejected.json()["signing_authorized"])
        self.assertEqual(rejected.json()["signing_reviews"][-1]["conclusion"], "rejected")
        self.assertEqual(SigningAuthorization.objects.filter(decision_id=decision_id, status=SigningAuthorization.ACTIVE).count(), 0)
        granted = self.client.post(
            f"/api/v1/decisions/{decision_id}/authorize/",
            data=self.authorization(rejected.json()["record_version"], "授权代表出具确认函 DEMO-AUTH-R1，确认可以签署"),
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(granted.status_code, 200, granted.content)
        self.assertTrue(granted.json()["signing_authorized"])
        denied = self.client.post(
            f"/api/v1/decisions/{decision_id}/authorize/",
            data={**self.authorization(granted.json()["record_version"], "客户不同意签约"), "review_status": "withheld"},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(denied.status_code, 200, denied.content)
        self.assertFalse(denied.json()["signing_authorized"])
        self.assertEqual(SigningAuthorization.objects.filter(decision_id=decision_id, status=SigningAuthorization.ACTIVE).count(), 0)
        self.assertEqual(SigningAuthorization.objects.filter(decision_id=decision_id, status=SigningAuthorization.REJECTED).count(), 1)
        again = self.client.post(
            f"/api/v1/decisions/{decision_id}/authorize/",
            data=self.authorization(denied.json()["record_version"], "授权代表出具确认函 DEMO-AUTH-R2，确认可以签署"),
            content_type="application/json",
            **lawyer,
        )
        self.assertTrue(again.json()["signing_authorized"])
        revoked = self.client.post(
            f"/api/v1/decisions/{decision_id}/authorize/",
            data={"record_version": again.json()["record_version"], "review_status": "revoked"},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(revoked.status_code, 200, revoked.content)
        self.assertFalse(revoked.json()["signing_authorized"])
        self.assertEqual(revoked.json()["signing_voucher"], "")
        self.assertEqual(
            [row["conclusion"] for row in revoked.json()["signing_reviews"]],
            ["rejected", "granted", "rejected", "granted", "revoked"],
        )
        self.assertEqual(SigningReview.objects.filter(decision_id=decision_id).count(), 5)
        missing = self.client.post(
            f"/api/v1/decisions/{decision_id}/authorize/",
            data={"record_version": revoked.json()["record_version"], "review_status": "revoked"},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(missing.status_code, 400, missing.content)
        self.assertEqual(missing.json()["detail"], "当前没有可撤销的签约授权")

    def test_a_missing_serial_can_be_supplied_after_manual_review(self):
        matter_id, headers = self.filed_matter()
        created = self._cny_claim(headers, matter_id)
        claim = FactStatement.objects.get(pk=created["id"])
        self.client.post(
            f"/api/v1/facts/{claim.id}/confirm/",
            data={"record_version": claim.record_version},
            content_type="application/json",
            **headers,
        )
        fixture = (ROOT / "fixtures" / "synthetic" / "bank-statement.txt").read_text(encoding="utf-8")
        _suggestion, receipt = self._confirmed_income(headers, matter_id, "bank-statement.txt", fixture, "request-m3-manual-bank")
        blocked = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim.id, "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked.status_code, 400, blocked.content)
        self.assertEqual(blocked.json()["detail"], "这笔交易缺少银行流水号，不能直接抵扣，请先人工核对")
        identified = self.client.post(
            f"/api/v1/facts/{receipt['id']}/identify/",
            data={"record_version": receipt["record_version"], "serial": "BNK-SAMPLE-100"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(identified.status_code, 200, identified.content)
        self.assertEqual(identified.json()["serial"], "BNK-SAMPLE-100")
        balanced = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim.id, "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(balanced.status_code, 201, balanced.content)
        self.assertEqual(balanced.json()["balance"]["amount"], "700000.00")
        claim.refresh_from_db()
        self.assertEqual(claim.amount, Decimal("800000.00"))

    def test_manual_serial_restates_a_transaction_that_already_has_a_deduction(self):
        matter_id, headers = self.filed_matter()
        claim = self._cny_claim(headers, matter_id)
        _first, receipt = self._confirmed_income(
            headers,
            matter_id,
            "linked.txt",
            "方向：收入\n金额：100,000 元\n银行流水号：BNK-100\n",
            "request-m3-restate-linked",
        )
        kept = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(kept.status_code, 201, kept.content)
        unrelated = self.client.post(
            f"/api/v1/facts/{receipt['id']}/attribute/",
            data={"record_version": receipt["record_version"], "attribution": "unrelated"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(unrelated.status_code, 200, unrelated.content)
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id, origin="balance", status=FactStatement.CONFIRMED).count(), 0)
        _second, later = self._confirmed_income(
            headers,
            matter_id,
            "later.txt",
            "方向：收入\n金额：100,000 元\n",
            "request-m3-restate-later",
        )
        identified = self.client.post(
            f"/api/v1/facts/{later['id']}/identify/",
            data={"record_version": later["record_version"], "serial": "BNK-100"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(identified.status_code, 200, identified.content)
        confirmed = FactStatement.objects.filter(matter_id=matter_id, origin="balance", status=FactStatement.CONFIRMED)
        self.assertEqual(confirmed.count(), 1)
        balance = confirmed.get()
        later_fact = FactStatement.objects.get(pk=later["id"])
        earlier_fact = FactStatement.objects.get(pk=receipt["id"])
        self.assertEqual(balance.amount, Decimal("700000.00"))
        self.assertEqual(balance.source_material_id, later_fact.source_material_id)
        self.assertNotEqual(balance.source_material_id, earlier_fact.source_material_id)
        self.assertEqual(
            BalanceReconciliation.objects.get(claim_id=claim["id"]).receipt_id,
            later_fact.id,
        )
        self.assertEqual(FactStatement.objects.get(pk=claim["id"]).amount, Decimal("800000.00"))

    def test_a_receipt_cannot_be_reconciled_as_the_client_statement(self):
        matter_id, headers = self.filed_matter()
        claim = self._cny_claim(headers, matter_id)
        _first, receipt_a = self._confirmed_income(headers, matter_id, "income-a.txt", "方向：收入\n金额：100,000 元\n银行流水号：BNK-201\n", "request-m3-role-a")
        _second, receipt_b = self._confirmed_income(headers, matter_id, "income-b.txt", "方向：收入\n金额：50,000 元\n银行流水号：BNK-202\n", "request-m3-role-b")
        crossed = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": receipt_a["id"], "receipt_fact_id": receipt_b["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(crossed.status_code, 400, crossed.content)
        self.assertEqual(crossed.json()["detail"], "客户陈述不能用到账或支出记录代替")
        statement_as_receipt = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": claim["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(statement_as_receipt.status_code, 404, statement_as_receipt.content)
        manual = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "另一份客户陈述", "amount": "1000.00", "fact_type": "client_claim"},
            content_type="application/json",
            **headers,
        )
        self.client.post(
            f"/api/v1/facts/{manual.json()['id']}/confirm/",
            data={"record_version": manual.json()["record_version"]},
            content_type="application/json",
            **headers,
        )
        used_as_receipt = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": manual.json()["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(used_as_receipt.status_code, 400, used_as_receipt.content)
        self.assertEqual(used_as_receipt.json()["detail"], "只有到账记录可以抵扣")
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id, origin="balance").count(), 0)

    def test_manual_income_stays_a_receipt_and_cannot_be_the_claim(self):
        matter_id, headers = self.filed_matter()
        missing = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "银行到账 10 万元", "amount": "100000.00"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(missing.status_code, 400, missing.content)
        self.assertEqual(missing.json()["detail"], "请选择事实类型：客户陈述、收入、支出或其他事实")
        income = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "银行到账 10 万元", "amount": "100000.00", "currency": "CNY", "fact_type": "income"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(income.status_code, 201, income.content)
        self.assertEqual(income.json()["kind"], "observed")
        self.assertEqual(income.json()["direction"], "income")
        confirmed = self.client.post(
            f"/api/v1/facts/{income.json()['id']}/confirm/",
            data={"record_version": income.json()["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.client.post(
            f"/api/v1/facts/{income.json()['id']}/attribute/",
            data={"record_version": confirmed.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        claim = self._cny_claim(headers, matter_id)
        _five, receipt = self._confirmed_income(
            headers,
            matter_id,
            "five.txt",
            "方向：收入\n金额：50,000 元\n银行流水号：BNK-050\n",
            "request-m3-manual-type-five",
        )
        crossed = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": income.json()["id"], "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(crossed.status_code, 400, crossed.content)
        self.assertEqual(crossed.json()["detail"], "客户陈述不能用到账或支出记录代替")
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id, origin="balance").count(), 0)
        balanced = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(balanced.status_code, 201, balanced.content)
        self.assertEqual(balanced.json()["balance"]["amount"], "750000.00")
        self.assertEqual(balanced.json()["claim"]["amount"], "800000.00")

    def test_uncertain_money_stays_for_manual_review(self):
        matter_id, headers = self.filed_matter()
        claim = self._cny_claim(headers, matter_id)

        def suggestions_from(name, text, request_id):
            uploaded = self.upload(headers, matter_id, name, text.encode(), request_id)
            call_command("run_worker", "--once")
            extracted = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "fact_extract",
                    "source_material_id": uploaded.json()["id"],
                    "source_page": self.page_of(headers, uploaded.json()["id"]),
                },
                content_type="application/json",
                **headers,
            )
            self.assertEqual(extracted.status_code, 200, extracted.content)
            return extracted.json()["suggestions"]

        split = next(
            item
            for item in suggestions_from(
                "split-usd.txt",
                "USD\n方向：收入\n金额：100,000\n银行流水号：BNK-SPLIT\n",
                "request-m3-split-usd",
            )
            if item["direction"] == "income"
        )
        self.assertEqual(split["amount"], "100000.00")
        self.assertEqual(split["currency"], "USD")
        self.assertEqual(split["status"], "proposed")
        saved_split = self.client.post(f"/api/v1/suggestions/{split['id']}/accept/", **headers)
        self.assertEqual(saved_split.status_code, 200, saved_split.content)
        self.assertEqual(saved_split.json()["fact"]["currency"], "USD")
        split_confirmed = self.client.post(
            f"/api/v1/facts/{saved_split.json()['fact']['id']}/confirm/",
            data={"record_version": saved_split.json()["fact"]["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.client.post(
            f"/api/v1/facts/{saved_split.json()['fact']['id']}/attribute/",
            data={"record_version": split_confirmed.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        split_balance = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": saved_split.json()["fact"]["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(split_balance.status_code, 400, split_balance.content)
        self.assertEqual(split_balance.json()["detail"], "币种不同，须先确认汇率和折算依据，不能直接抵扣")
        bare = next(
            item
            for item in suggestions_from(
                "bare-usd.txt",
                "方向：收入\nUSD\n100,000\n银行流水号：BNK-BARE\n",
                "request-m3-bare-usd",
            )
            if item["direction"] == "income"
        )
        self.assertEqual(bare["amount"], "100000.00")
        self.assertEqual(bare["currency"], "USD")
        gbp = next(
            item
            for item in suggestions_from(
                "gbp.txt",
                "方向：收入\n100,000 GBP\n银行流水号：BNK-GBP\n",
                "request-m3-gbp",
            )
            if item["direction"] == "income"
        )
        self.assertEqual(gbp["amount"], "100000.00")
        self.assertEqual(gbp["currency"], "GBP")
        saved_gbp = self.client.post(f"/api/v1/suggestions/{gbp['id']}/accept/", **headers)
        self.assertEqual(saved_gbp.status_code, 200, saved_gbp.content)
        self.assertEqual(saved_gbp.json()["fact"]["currency"], "GBP")
        spaced = next(
            item
            for item in suggestions_from(
                "spaced-minus.txt",
                "方向：收入\n金额：- 100,000 CNY\n银行流水号：BNK-SPACE\n",
                "request-m3-spaced-minus",
            )
            if item["direction"] == "income"
        )
        self.assertEqual(spaced["amount"], "-100000.00")
        self.assertEqual(spaced["currency"], "CNY")
        rejected = self.client.post(f"/api/v1/suggestions/{spaced['id']}/accept/", **headers)
        self.assertEqual(rejected.status_code, 400, rejected.content)
        self.assertEqual(rejected.json()["detail"], "金额必须大于零")
        self.assertFalse(FactStatement.objects.filter(matter_id=matter_id, amount=Decimal("100000.00"), currency="CNY").exists())
        model_page = self.upload(
            headers,
            matter_id,
            "model-cny.txt",
            "方向：收入\n金额：100,000 USD\n银行流水号：BNK-MODEL-CNY\n".encode(),
            "request-m3-model-cny",
        )
        call_command("run_worker", "--once")
        with override_settings(MODEL_BACKEND="ollama"), patch(
            "apps.practice.model_gateway.LocalModel.generate",
            return_value=json.dumps(
                {
                    "suggestions": [
                        {
                            "quote": "金额：100,000 USD",
                            "amount": "100000.00",
                            "direction": "income",
                            "candidate": "收入十万元人民币",
                            "currency": "CNY",
                        }
                    ]
                }
            ),
        ):
            modeled = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "fact_extract",
                    "source_material_id": model_page.json()["id"],
                    "source_page": self.page_of(headers, model_page.json()["id"]),
                },
                content_type="application/json",
                **headers,
            )
        self.assertEqual(modeled.status_code, 200, modeled.content)
        conflict = modeled.json()["suggestions"][0]
        self.assertEqual(conflict["status"], "refused")
        self.assertEqual(conflict["currency"], "USD")
        self.assertIn("模型给出的币种与原文不一致", conflict["refusal"])
        blocked_model = self.client.post(f"/api/v1/suggestions/{conflict['id']}/accept/", **headers)
        self.assertEqual(blocked_model.status_code, 400, blocked_model.content)
        self.assertFalse(FactStatement.objects.filter(matter_id=matter_id, currency="CNY", amount=Decimal("100000.00")).exists())
        dated = self.upload(
            headers,
            matter_id,
            "date-only.txt",
            (ROOT / "fixtures" / "synthetic" / "bank-statement.txt").read_bytes(),
            "request-m3-date-only",
        )
        call_command("run_worker", "--once")
        with override_settings(MODEL_BACKEND="ollama"), patch(
            "apps.practice.model_gateway.LocalModel.generate",
            return_value=json.dumps({"suggestions": [{"quote": "记账日期：2026-02-11"}]}),
        ):
            dated_result = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "fact_extract",
                    "source_material_id": dated.json()["id"],
                    "source_page": self.page_of(headers, dated.json()["id"]),
                },
                content_type="application/json",
                **headers,
            )
        self.assertEqual(dated_result.status_code, 200, dated_result.content)
        date_item = dated_result.json()["suggestions"][0]
        self.assertIsNone(date_item["amount"])
        self.assertNotEqual(date_item["amount"], "2026.00")
        saved_date = self.client.post(f"/api/v1/suggestions/{date_item['id']}/accept/", **headers)
        self.assertEqual(saved_date.status_code, 200, saved_date.content)
        self.assertIsNone(saved_date.json()["fact"]["amount"])
        with override_settings(MODEL_BACKEND="ollama"), patch(
            "apps.practice.model_gateway.LocalModel.generate",
            return_value=json.dumps(
                {
                    "suggestions": [
                        {
                            "quote": "记账日期：2026-02-11",
                            "amount": "2026",
                            "direction": "income",
                            "candidate": "到账",
                        }
                    ]
                }
            ),
        ):
            invented = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "fact_extract",
                    "source_material_id": dated.json()["id"],
                    "source_page": self.page_of(headers, dated.json()["id"]),
                },
                content_type="application/json",
                **headers,
            )
        invented_item = invented.json()["suggestions"][0]
        self.assertEqual(invented_item["status"], "refused")
        self.assertIsNone(invented_item["amount"])
        self.assertIn("引文没有金额依据", invented_item["refusal"])
        blocked_date = self.client.post(f"/api/v1/suggestions/{invented_item['id']}/accept/", **headers)
        self.assertEqual(blocked_date.status_code, 400, blocked_date.content)
        _suggestion, receipt = self._confirmed_income(
            headers,
            matter_id,
            "blank-currency.txt",
            "方向：收入\n金额：100,000 元\n银行流水号：BNK-BLANK\n",
            "request-m3-blank-currency",
        )
        FactStatement.objects.filter(pk=receipt["id"]).update(currency="")
        unclear = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(unclear.status_code, 400, unclear.content)
        self.assertEqual(unclear.json()["detail"], "币种不明确，须先人工确认，不能直接抵扣")
        self.assertFalse(FactStatement.objects.filter(matter_id=matter_id, amount=Decimal("2026.00")).exists())
        self.assertFalse(FactStatement.objects.filter(matter_id=matter_id, amount=Decimal("797974.00")).exists())
        self.assertFalse(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", amount=Decimal("700000.00")).exists()
        )

    def test_each_bank_transaction_keeps_its_own_amount_and_serial(self):
        matter_id, headers = self.filed_matter()
        claim = self._cny_claim(headers, matter_id)

        def suggestions_from(name, text, request_id):
            uploaded = self.upload(headers, matter_id, name, text.encode(), request_id)
            call_command("run_worker", "--once")
            extracted = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "fact_extract",
                    "source_material_id": uploaded.json()["id"],
                    "source_page": self.page_of(headers, uploaded.json()["id"]),
                },
                content_type="application/json",
                **headers,
            )
            self.assertEqual(extracted.status_code, 200, extracted.content)
            return extracted.json()["suggestions"]

        paired = suggestions_from(
            "two-transactions.txt",
            "\n".join(
                [
                    "账户名：示例供应商",
                    "币种：人民币",
                    "方向：支出",
                    "金额：100,000 元",
                    "银行流水号：OUT-A",
                    "记账日期：2026-02-11",
                    "方向：收入",
                    "金额：50,000 元",
                    "银行流水号：IN-B",
                    "记账日期：2026-02-12",
                ]
            ),
            "request-m3-two-transactions",
        )
        expense = next(item for item in paired if item["direction"] == "expense")
        income = next(item for item in paired if item["direction"] == "income")
        self.assertEqual(expense["amount"], "100000.00")
        self.assertEqual(expense["currency"], "CNY")
        self.assertIn("OUT-A", expense["support_quote"])
        self.assertNotIn("IN-B", expense["support_quote"])
        self.assertEqual(income["amount"], "50000.00")
        self.assertEqual(income["currency"], "CNY")
        self.assertIn("IN-B", income["support_quote"])
        self.assertNotIn("OUT-A", income["support_quote"])
        self.assertFalse(any(item["direction"] == "income" and item["amount"] == "100000.00" for item in paired))
        saved_expense = self.client.post(f"/api/v1/suggestions/{expense['id']}/accept/", **headers)
        saved_income = self.client.post(f"/api/v1/suggestions/{income['id']}/accept/", **headers)
        self.assertEqual(saved_expense.status_code, 200, saved_expense.content)
        self.assertEqual(saved_income.status_code, 200, saved_income.content)
        self.assertEqual(saved_expense.json()["fact"]["serial"], "OUT-A")
        self.assertEqual(saved_income.json()["fact"]["serial"], "IN-B")
        blocked_expense = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": saved_expense.json()["fact"]["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked_expense.status_code, 400, blocked_expense.content)
        self.assertEqual(blocked_expense.json()["detail"], "支出不能冲减客户陈述")
        confirmed = self.client.post(
            f"/api/v1/facts/{saved_income.json()['fact']['id']}/confirm/",
            data={"record_version": saved_income.json()["fact"]["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.client.post(
            f"/api/v1/facts/{saved_income.json()['fact']['id']}/attribute/",
            data={"record_version": confirmed.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        balanced = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": saved_income.json()["fact"]["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(balanced.status_code, 201, balanced.content)
        self.assertEqual(balanced.json()["balance"]["amount"], "750000.00")
        narrative = suggestions_from(
            "narrative.txt",
            "第一笔：支出 10 万元，流水号 OUT-C。\n第二笔：收入 5 万元，流水号 IN-D。\n",
            "request-m3-narrative",
        )
        narrative_expense = next(item for item in narrative if item["direction"] == "expense")
        narrative_income = next(item for item in narrative if item["direction"] == "income")
        self.assertEqual(narrative_expense["amount"], "100000.00")
        self.assertIn("OUT-C", narrative_expense["support_quote"])
        self.assertEqual(narrative_income["amount"], "50000.00")
        self.assertIn("IN-D", narrative_income["support_quote"])
        conflicted = suggestions_from(
            "usd-yuan.txt",
            "币种：USD\n方向：收入\n金额：100,000 元\n银行流水号：BNK-UNIT\n",
            "request-m3-usd-yuan",
        )
        conflict = next(item for item in conflicted if "100,000" in (item["support_quote"] or "") or item["amount"] == "100000.00")
        self.assertEqual(conflict["status"], "refused")
        self.assertEqual(conflict["currency"], "")
        self.assertIn("币种声明与金额单位不一致", conflict["refusal"])
        blocked_conflict = self.client.post(f"/api/v1/suggestions/{conflict['id']}/accept/", **headers)
        self.assertEqual(blocked_conflict.status_code, 400, blocked_conflict.content)
        truncated_page = self.upload(
            headers,
            matter_id,
            "truncated-minus.txt",
            "方向：收入\n金额：- 100,000 CNY\n银行流水号：BNK-TRUNC\n".encode(),
            "request-m3-truncated-minus",
        )
        call_command("run_worker", "--once")
        with override_settings(MODEL_BACKEND="ollama"), patch(
            "apps.practice.model_gateway.LocalModel.generate",
            return_value=json.dumps(
                {
                    "suggestions": [
                        {
                            "quote": "100,000 CNY",
                            "amount": "100000.00",
                            "direction": "income",
                            "candidate": "收入十万元",
                            "currency": "CNY",
                        }
                    ]
                }
            ),
        ):
            truncated = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "fact_extract",
                    "source_material_id": truncated_page.json()["id"],
                    "source_page": self.page_of(headers, truncated_page.json()["id"]),
                },
                content_type="application/json",
                **headers,
            )
        self.assertEqual(truncated.status_code, 200, truncated.content)
        dropped_sign = truncated.json()["suggestions"][0]
        self.assertEqual(dropped_sign["status"], "refused")
        self.assertEqual(dropped_sign["amount"], "-100000.00")
        self.assertIn("模型金额与原文不一致", dropped_sign["refusal"])
        blocked_sign = self.client.post(f"/api/v1/suggestions/{dropped_sign['id']}/accept/", **headers)
        self.assertEqual(blocked_sign.status_code, 400, blocked_sign.content)
        self.assertFalse(
            FactStatement.objects.filter(matter_id=matter_id, direction="income", amount=Decimal("100000.00")).exists()
        )
        slash = suggestions_from(
            "slash-date.txt",
            "方向：收入\n2026/02/11 金额：100,000 CNY\n银行流水号：BNK-SLASH\n",
            "request-m3-slash-date",
        )
        dated = next(item for item in slash if item["direction"] == "income")
        self.assertEqual(dated["amount"], "100000.00")
        self.assertEqual(dated["currency"], "CNY")
        self.assertNotEqual(dated["amount"], "2026.00")
        saved_dated = self.client.post(f"/api/v1/suggestions/{dated['id']}/accept/", **headers)
        self.assertEqual(saved_dated.status_code, 200, saved_dated.content)
        self.assertEqual(saved_dated.json()["fact"]["amount"], "100000.00")
        dated_confirmed = self.client.post(
            f"/api/v1/facts/{saved_dated.json()['fact']['id']}/confirm/",
            data={"record_version": saved_dated.json()["fact"]["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.client.post(
            f"/api/v1/facts/{saved_dated.json()['fact']['id']}/attribute/",
            data={"record_version": dated_confirmed.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        recounted = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": saved_dated.json()["fact"]["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(recounted.status_code, 201, recounted.content)
        self.assertEqual(recounted.json()["balance"]["amount"], "650000.00")
        self.assertFalse(FactStatement.objects.filter(matter_id=matter_id, amount=Decimal("2026.00")).exists())
        self.assertFalse(FactStatement.objects.filter(matter_id=matter_id, amount=Decimal("797974.00")).exists())
        self.assertFalse(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", amount=Decimal("700000.00")).exists()
        )

    def test_transaction_identity_stays_from_extract_through_deduction(self):
        matter_id, headers = self.filed_matter()
        claim = self._cny_claim(headers, matter_id)

        def suggestions_from(name, text, request_id):
            uploaded = self.upload(headers, matter_id, name, text.encode(), request_id)
            call_command("run_worker", "--once")
            extracted = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "fact_extract",
                    "source_material_id": uploaded.json()["id"],
                    "source_page": self.page_of(headers, uploaded.json()["id"]),
                },
                content_type="application/json",
                **headers,
            )
            self.assertEqual(extracted.status_code, 200, extracted.content)
            return extracted.json()["suggestions"]

        def accept_and_count(suggestion):
            saved = self.client.post(f"/api/v1/suggestions/{suggestion['id']}/accept/", **headers)
            self.assertEqual(saved.status_code, 200, saved.content)
            confirmed = self.client.post(
                f"/api/v1/facts/{saved.json()['fact']['id']}/confirm/",
                data={"record_version": saved.json()["fact"]["record_version"]},
                content_type="application/json",
                **headers,
            )
            self.assertEqual(confirmed.status_code, 200, confirmed.content)
            attributed = self.client.post(
                f"/api/v1/facts/{saved.json()['fact']['id']}/attribute/",
                data={"record_version": confirmed.json()["record_version"], "attribution": "this_matter"},
                content_type="application/json",
                **headers,
            )
            self.assertEqual(attributed.status_code, 200, attributed.content)
            return saved.json()["fact"]

        paired = suggestions_from(
            "same-amount.txt",
            "\n".join(
                [
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：IN-1",
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：IN-2",
                ]
            ),
            "request-m3-same-amount",
        )
        incomes = [item for item in paired if item["direction"] == "income"]
        self.assertEqual(len(incomes), 2)
        first_saved = accept_and_count(next(item for item in incomes if "IN-1" in item["support_quote"]))
        second_saved = accept_and_count(next(item for item in incomes if "IN-2" in item["support_quote"]))
        self.assertEqual(first_saved["serial"], "IN-1")
        self.assertEqual(second_saved["serial"], "IN-2")
        for receipt_id in (first_saved["id"], second_saved["id"]):
            balanced = self.client.post(
                f"/api/v1/matters/{matter_id}/reconcile/",
                data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt_id},
                content_type="application/json",
                **headers,
            )
            self.assertEqual(balanced.status_code, 201, balanced.content)
        self.assertEqual(balanced.json()["balance"]["amount"], "600000.00")

        borrowed = suggestions_from(
            "borrowed-serial.txt",
            "\n".join(
                [
                    "方向：收入",
                    "金额：100,000 元",
                    "记账日期：2026-02-11",
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：IN-HAS",
                    "记账日期：2026-02-12",
                ]
            ),
            "request-m3-borrowed-serial",
        )
        borrowed_incomes = [item for item in borrowed if item["direction"] == "income"]
        self.assertEqual(len(borrowed_incomes), 2)
        without_serial = next(item for item in borrowed_incomes if "IN-HAS" not in item["support_quote"])
        with_serial = next(item for item in borrowed_incomes if "IN-HAS" in item["support_quote"])
        plain = accept_and_count(without_serial)
        holder = accept_and_count(with_serial)
        self.assertEqual(plain["serial"], "")
        self.assertEqual(holder["serial"], "IN-HAS")
        self.assertNotEqual(plain["serial"], holder["serial"])
        blocked_plain = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": plain["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked_plain.status_code, 400, blocked_plain.content)
        self.assertEqual(blocked_plain.json()["detail"], "这笔交易缺少银行流水号，不能直接抵扣，请先人工核对")
        self.assertEqual(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", status="confirmed").latest("id").amount,
            Decimal("600000.00"),
        )

        mixed = suggestions_from(
            "mixed-direction.txt",
            "\n".join(
                [
                    "方向：支出",
                    "金额：100,000 元",
                    "银行流水号：MIX-1",
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：MIX-1",
                ]
            ),
            "request-m3-mixed-direction",
        )
        self.assertGreaterEqual(len(mixed), 2)
        self.assertTrue(all(item["status"] == "refused" for item in mixed))
        self.assertTrue(all("收支方向" in (item["refusal"] or "") for item in mixed))
        for item in mixed:
            blocked_mix = self.client.post(f"/api/v1/suggestions/{item['id']}/accept/", **headers)
            self.assertEqual(blocked_mix.status_code, 400, blocked_mix.content)
        expense = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "人工登记支出", "amount": "100000.00", "currency": "CNY", "fact_type": "expense"},
            content_type="application/json",
            **headers,
        )
        income = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "人工登记收入", "amount": "100000.00", "currency": "CNY", "fact_type": "income"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(expense.status_code, 201, expense.content)
        self.assertEqual(income.status_code, 201, income.content)
        bound_expense = self.client.post(
            f"/api/v1/facts/{expense.json()['id']}/identify/",
            data={"record_version": expense.json()["record_version"], "serial": "MIX-MANUAL"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(bound_expense.status_code, 200, bound_expense.content)
        blocked_income = self.client.post(
            f"/api/v1/facts/{income.json()['id']}/identify/",
            data={"record_version": income.json()["record_version"], "serial": "MIX-MANUAL"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked_income.status_code, 400, blocked_income.content)
        self.assertEqual(blocked_income.json()["detail"], "同一流水号的收支方向不一致，请先人工核对")
        confirmed_income = self.client.post(
            f"/api/v1/facts/{income.json()['id']}/confirm/",
            data={"record_version": income.json()["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.client.post(
            f"/api/v1/facts/{income.json()['id']}/attribute/",
            data={"record_version": confirmed_income.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        blocked_mix_balance = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": income.json()["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked_mix_balance.status_code, 400, blocked_mix_balance.content)
        self.assertEqual(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", status="confirmed").latest("id").amount,
            Decimal("600000.00"),
        )

        foreign = suggestions_from(
            "aud.txt",
            "\n".join(
                [
                    "方向：收入",
                    "金额：100,000 澳元",
                    "银行流水号：AUD-1",
                ]
            ),
            "request-m3-aud",
        )
        aud = next(item for item in foreign if item["amount"] == "100000.00")
        self.assertEqual(aud["status"], "refused")
        self.assertNotEqual(aud["currency"], "CNY")
        self.assertIn("不支持的币种", aud["refusal"])
        blocked_aud = self.client.post(f"/api/v1/suggestions/{aud['id']}/accept/", **headers)
        self.assertEqual(blocked_aud.status_code, 400, blocked_aud.content)
        self.assertFalse(FactStatement.objects.filter(matter_id=matter_id, body__contains="澳元").exists())
        self.assertEqual(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", status="confirmed").latest("id").amount,
            Decimal("600000.00"),
        )

        dated = suggestions_from(
            "leading-dates.txt",
            "\n".join(
                [
                    "记账日期：2026-02-11",
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：DATE-A",
                    "记账日期：2026-02-12",
                    "方向：收入",
                    "金额：50,000 元",
                    "银行流水号：DATE-B",
                ]
            ),
            "request-m3-leading-dates",
        )
        february_11 = next(item for item in dated if "DATE-A" in item["support_quote"])
        february_12 = next(item for item in dated if "DATE-B" in item["support_quote"])
        self.assertEqual(february_11["occurred_on"], "2026-02-11")
        self.assertEqual(february_12["occurred_on"], "2026-02-12")
        saved_february_11 = self.client.post(f"/api/v1/suggestions/{february_11['id']}/accept/", **headers)
        saved_february_12 = self.client.post(f"/api/v1/suggestions/{february_12['id']}/accept/", **headers)
        self.assertEqual(saved_february_11.status_code, 200, saved_february_11.content)
        self.assertEqual(saved_february_12.status_code, 200, saved_february_12.content)
        self.assertEqual(saved_february_11.json()["fact"]["occurred_on"], "2026-02-11")
        self.assertEqual(saved_february_12.json()["fact"]["occurred_on"], "2026-02-12")
        self.assertEqual(saved_february_11.json()["fact"]["serial"], "DATE-A")
        self.assertEqual(saved_february_12.json()["fact"]["serial"], "DATE-B")

        model_page = self.upload(
            headers,
            matter_id,
            "model-date.txt",
            "\n".join(
                [
                    "记账日期：2026-02-11",
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：MODEL-DATE",
                ]
            ).encode(),
            "request-m3-model-date",
        )
        call_command("run_worker", "--once")
        with override_settings(MODEL_BACKEND="ollama"), patch(
            "apps.practice.model_gateway.LocalModel.generate",
            return_value=json.dumps(
                {
                    "suggestions": [
                        {
                            "quote": "金额：100,000 元",
                            "amount": "100000.00",
                            "direction": "income",
                            "currency": "CNY",
                            "candidate": "原文记载一笔收入",
                        }
                    ]
                }
            ),
        ):
            modeled = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "fact_extract",
                    "source_material_id": model_page.json()["id"],
                    "source_page": self.page_of(headers, model_page.json()["id"]),
                },
                content_type="application/json",
                **headers,
            )
        self.assertEqual(modeled.status_code, 200, modeled.content)
        modeled_row = modeled.json()["suggestions"][0]
        self.assertEqual(modeled_row["occurred_on"], "2026-02-11")
        self.assertNotEqual(modeled_row["status"], "refused")
        saved_model = self.client.post(f"/api/v1/suggestions/{modeled_row['id']}/accept/", **headers)
        self.assertEqual(saved_model.status_code, 200, saved_model.content)
        self.assertEqual(saved_model.json()["fact"]["occurred_on"], "2026-02-11")
        self.assertEqual(saved_model.json()["fact"]["serial"], "MODEL-DATE")

    def test_serial_form_currency_and_date_conflicts_stay_manual(self):
        matter_id, headers = self.filed_matter()
        claim = self._cny_claim(headers, matter_id)

        def suggestions_from(name, text, request_id):
            uploaded = self.upload(headers, matter_id, name, text.encode(), request_id)
            call_command("run_worker", "--once")
            extracted = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "fact_extract",
                    "source_material_id": uploaded.json()["id"],
                    "source_page": self.page_of(headers, uploaded.json()["id"]),
                },
                content_type="application/json",
                **headers,
            )
            self.assertEqual(extracted.status_code, 200, extracted.content)
            return extracted.json()["suggestions"]

        def accept_confirmed(suggestion):
            saved = self.client.post(f"/api/v1/suggestions/{suggestion['id']}/accept/", **headers)
            self.assertEqual(saved.status_code, 200, saved.content)
            confirmed = self.client.post(
                f"/api/v1/facts/{saved.json()['fact']['id']}/confirm/",
                data={"record_version": saved.json()["fact"]["record_version"]},
                content_type="application/json",
                **headers,
            )
            attributed = self.client.post(
                f"/api/v1/facts/{saved.json()['fact']['id']}/attribute/",
                data={"record_version": confirmed.json()["record_version"], "attribution": "this_matter"},
                content_type="application/json",
                **headers,
            )
            self.assertEqual(attributed.status_code, 200, attributed.content)
            return saved.json()["fact"]

        slashed = suggestions_from(
            "slash-serial.txt",
            "方向：收入\n金额：100,000 元\n银行流水号：20260211/01\n",
            "request-m3-slash-serial",
        )
        slashed_income = next(item for item in slashed if item["direction"] == "income")
        self.assertIn("20260211/01", slashed_income["support_quote"])
        saved_slash = accept_confirmed(slashed_income)
        self.assertEqual(saved_slash["serial"], "20260211/01")
        first_balance = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": saved_slash["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(first_balance.status_code, 201, first_balance.content)
        self.assertEqual(first_balance.json()["balance"]["amount"], "700000.00")
        manual = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "人工录入完整流水号", "amount": "100000.00", "currency": "CNY", "fact_type": "income"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(manual.status_code, 201, manual.content)
        bound = self.client.post(
            f"/api/v1/facts/{manual.json()['id']}/identify/",
            data={"record_version": manual.json()["record_version"], "serial": "20260211/01"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(bound.status_code, 200, bound.content)
        self.assertEqual(bound.json()["serial"], "20260211/01")
        repeated = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": manual.json()["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(repeated.status_code, 400, repeated.content)
        self.assertEqual(repeated.json()["detail"], "这笔交易已经核对过，不能重复抵扣")
        self.assertEqual(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", status="confirmed").latest("id").amount,
            Decimal("700000.00"),
        )
        self.assertFalse(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", status="confirmed", amount=Decimal("600000.00")).exists()
        )

        prefixed = suggestions_from(
            "prefixed-serial.txt",
            "\n".join(
                [
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：BNK-1",
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：BNK-10",
                ]
            ),
            "request-m3-prefixed-serial",
        )
        prefix_incomes = [item for item in prefixed if item["direction"] == "income"]
        self.assertEqual(len(prefix_incomes), 2)
        shorter = next(item for item in prefix_incomes if "BNK-10" not in item["support_quote"])
        longer = next(item for item in prefix_incomes if "BNK-10" in item["support_quote"])
        saved_shorter = self.client.post(f"/api/v1/suggestions/{shorter['id']}/accept/", **headers)
        saved_longer = self.client.post(f"/api/v1/suggestions/{longer['id']}/accept/", **headers)
        self.assertEqual(saved_shorter.status_code, 200, saved_shorter.content)
        self.assertEqual(saved_longer.status_code, 200, saved_longer.content)
        self.assertEqual(saved_shorter.json()["fact"]["serial"], "BNK-1")
        self.assertEqual(saved_longer.json()["fact"]["serial"], "BNK-10")

        for name, text, request_id in (
            (
                "aud-declared.txt",
                "币种：AUD\n方向：收入\n金额：100,000 元\n银行流水号：AUD-LINE\n",
                "request-m3-aud-declared",
            ),
            (
                "aud-word.txt",
                "币种：澳元\n方向：收入\n金额：100,000 元\n银行流水号：AUY-LINE\n",
                "request-m3-aud-word",
            ),
        ):
            declared = suggestions_from(name, text, request_id)
            foreign = next(item for item in declared if "不支持的币种" in (item.get("refusal") or ""))
            self.assertEqual(foreign["status"], "refused")
            self.assertEqual(foreign["amount"], "100000.00")
            self.assertNotEqual(foreign["currency"], "CNY")
            blocked_foreign = self.client.post(f"/api/v1/suggestions/{foreign['id']}/accept/", **headers)
            self.assertEqual(blocked_foreign.status_code, 400, blocked_foreign.content)
        self.assertEqual(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", status="confirmed").latest("id").amount,
            Decimal("700000.00"),
        )

        mixed_currency = suggestions_from(
            "mixed-currency.txt",
            "\n".join(
                [
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：CCY-1",
                    "方向：收入",
                    "金额：100,000 USD",
                    "银行流水号：CCY-1",
                ]
            ),
            "request-m3-mixed-currency",
        )
        self.assertGreaterEqual(len(mixed_currency), 2)
        self.assertTrue(all(item["status"] == "refused" for item in mixed_currency))
        self.assertTrue(all("币种不一致" in (item["refusal"] or "") for item in mixed_currency))
        for item in mixed_currency:
            blocked_currency = self.client.post(f"/api/v1/suggestions/{item['id']}/accept/", **headers)
            self.assertEqual(blocked_currency.status_code, 400, blocked_currency.content)

        mixed_dates = suggestions_from(
            "mixed-dates.txt",
            "\n".join(
                [
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：DAY-1",
                    "记账日期：2026-02-11",
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：DAY-1",
                    "记账日期：2026-02-12",
                ]
            ),
            "request-m3-mixed-dates",
        )
        self.assertGreaterEqual(len(mixed_dates), 2)
        self.assertTrue(all(item["status"] == "refused" for item in mixed_dates))
        self.assertTrue(all("记账日期" in (item["refusal"] or "") for item in mixed_dates))
        for item in mixed_dates:
            blocked_date = self.client.post(f"/api/v1/suggestions/{item['id']}/accept/", **headers)
            self.assertEqual(blocked_date.status_code, 400, blocked_date.content)
        self.assertEqual(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", status="confirmed").latest("id").amount,
            Decimal("700000.00"),
        )

        early = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={
                "body": "人工登记二月十一日",
                "amount": "100000.00",
                "currency": "CNY",
                "fact_type": "income",
                "occurred_on": "2026-02-11",
            },
            content_type="application/json",
            **headers,
        )
        late = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={
                "body": "人工登记二月十二日",
                "amount": "100000.00",
                "currency": "CNY",
                "fact_type": "income",
                "occurred_on": "2026-02-12",
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(early.status_code, 201, early.content)
        self.assertEqual(late.status_code, 201, late.content)
        bound_early = self.client.post(
            f"/api/v1/facts/{early.json()['id']}/identify/",
            data={"record_version": early.json()["record_version"], "serial": "DAY-MANUAL"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(bound_early.status_code, 200, bound_early.content)
        blocked_late = self.client.post(
            f"/api/v1/facts/{late.json()['id']}/identify/",
            data={"record_version": late.json()["record_version"], "serial": "DAY-MANUAL"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked_late.status_code, 400, blocked_late.content)
        self.assertEqual(blocked_late.json()["detail"], "同一流水号的记账日期不一致，请人工核对")

        fallback = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "待绑定流水", "amount": "100000.00", "currency": "CNY", "fact_type": "income"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(fallback.status_code, 201, fallback.content)
        orphan = FactStatement.objects.get(pk=fallback.json()["id"])
        orphan.body = ""
        orphan.save(update_fields=["body"])
        from apps.practice.ledger import resolve_transaction

        txn, reason = resolve_transaction(orphan, "方向：收入\n金额：100,000 元\n银行流水号：CODE-1\n")
        self.assertEqual(reason, "ready")
        self.assertEqual(txn.serial, "CODE-1")

    def test_shared_parser_blocks_wrong_deductions(self):
        matter_id, headers = self.filed_matter()
        claim = self._cny_claim(headers, matter_id)

        def suggestions_from(name, text, request_id):
            uploaded = self.upload(headers, matter_id, name, text.encode(), request_id)
            call_command("run_worker", "--once")
            extracted = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "fact_extract",
                    "source_material_id": uploaded.json()["id"],
                    "source_page": self.page_of(headers, uploaded.json()["id"]),
                },
                content_type="application/json",
                **headers,
            )
            self.assertEqual(extracted.status_code, 200, extracted.content)
            return extracted.json()["suggestions"]

        def accept_confirmed(suggestion):
            saved = self.client.post(f"/api/v1/suggestions/{suggestion['id']}/accept/", **headers)
            self.assertEqual(saved.status_code, 200, saved.content)
            confirmed = self.client.post(
                f"/api/v1/facts/{saved.json()['fact']['id']}/confirm/",
                data={"record_version": saved.json()["fact"]["record_version"]},
                content_type="application/json",
                **headers,
            )
            attributed = self.client.post(
                f"/api/v1/facts/{saved.json()['fact']['id']}/attribute/",
                data={"record_version": confirmed.json()["record_version"], "attribution": "this_matter"},
                content_type="application/json",
                **headers,
            )
            self.assertEqual(attributed.status_code, 200, attributed.content)
            return saved.json()["fact"]

        def confirmed_balance():
            return FactStatement.objects.filter(matter_id=matter_id, origin="balance", status="confirmed").latest("id").amount

        dotted = next(
            item
            for item in suggestions_from(
                "dot-serial.txt",
                "方向：收入\n金额：100,000 元\n银行流水号：20260212.01\n",
                "request-m3-dot-serial",
            )
            if item["direction"] == "income"
        )
        saved_dot = accept_confirmed(dotted)
        self.assertEqual(saved_dot["serial"], "2026021201")
        dot_balance = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": saved_dot["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(dot_balance.status_code, 201, dot_balance.content)
        self.assertEqual(dot_balance.json()["balance"]["amount"], "700000.00")
        manual_dot = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "人工录入带点流水号", "amount": "100000.00", "currency": "CNY", "fact_type": "income"},
            content_type="application/json",
            **headers,
        )
        bound_dot = self.client.post(
            f"/api/v1/facts/{manual_dot.json()['id']}/identify/",
            data={"record_version": manual_dot.json()["record_version"], "serial": "20260212.01"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(bound_dot.status_code, 200, bound_dot.content)
        self.assertEqual(bound_dot.json()["serial"], "2026021201")
        repeated_dot = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": manual_dot.json()["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(repeated_dot.status_code, 400, repeated_dot.content)
        self.assertEqual(repeated_dot.json()["detail"], "这笔交易已经核对过，不能重复抵扣")
        self.assertEqual(confirmed_balance(), Decimal("700000.00"))

        spaced = next(
            item
            for item in suggestions_from(
                "space-serial.txt",
                "方向：收入\n金额：100,000 元\n银行流水号：20260213 01\n",
                "request-m3-space-serial",
            )
            if item["direction"] == "income"
        )
        saved_space = accept_confirmed(spaced)
        self.assertEqual(saved_space["serial"], "2026021301")
        space_balance = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": saved_space["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(space_balance.status_code, 201, space_balance.content)
        self.assertEqual(space_balance.json()["balance"]["amount"], "600000.00")
        manual_space = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "人工录入带空格流水号", "amount": "100000.00", "currency": "CNY", "fact_type": "income"},
            content_type="application/json",
            **headers,
        )
        bound_space = self.client.post(
            f"/api/v1/facts/{manual_space.json()['id']}/identify/",
            data={"record_version": manual_space.json()["record_version"], "serial": "20260213 01"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(bound_space.status_code, 200, bound_space.content)
        self.assertEqual(bound_space.json()["serial"], saved_space["serial"])
        repeated_space = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": manual_space.json()["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(repeated_space.status_code, 400, repeated_space.content)
        self.assertEqual(repeated_space.json()["detail"], "这笔交易已经核对过，不能重复抵扣")
        self.assertEqual(confirmed_balance(), Decimal("600000.00"))

        broken = suggestions_from(
            "broken-serial.txt",
            "方向：收入\n金额：100,000 元\n银行流水号：20260214#01\n",
            "request-m3-broken-serial",
        )
        unreadable = next(item for item in broken if "流水号无法完整识别" in (item.get("refusal") or ""))
        self.assertEqual(unreadable["status"], "refused")
        blocked_broken = self.client.post(f"/api/v1/suggestions/{unreadable['id']}/accept/", **headers)
        self.assertEqual(blocked_broken.status_code, 400, blocked_broken.content)
        manual_broken = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "人工录入无法识别的流水号", "amount": "100000.00", "currency": "CNY", "fact_type": "income"},
            content_type="application/json",
            **headers,
        )
        rejected_broken = self.client.post(
            f"/api/v1/facts/{manual_broken.json()['id']}/identify/",
            data={"record_version": manual_broken.json()["record_version"], "serial": "20260214#01"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(rejected_broken.status_code, 400, rejected_broken.content)
        self.assertEqual(rejected_broken.json()["detail"], "请填写核对后的银行流水号")
        self.assertEqual(confirmed_balance(), Decimal("600000.00"))

        for name, text, request_id in (
            (
                "minus-code.txt",
                "方向：收入\n金额：-CNY 100,000\n银行流水号：NEG-CNY\n",
                "request-m3-minus-code",
            ),
            (
                "minus-symbol.txt",
                "方向：收入\n金额：-￥100,000 元\n银行流水号：NEG-YEN\n",
                "request-m3-minus-symbol",
            ),
        ):
            negative = next(
                item
                for item in suggestions_from(name, text, request_id)
                if item["amount"] == "-100000.00"
            )
            self.assertEqual(negative["currency"], "CNY")
            self.assertNotEqual(negative["amount"], "100000.00")
            blocked_negative = self.client.post(f"/api/v1/suggestions/{negative['id']}/accept/", **headers)
            self.assertEqual(blocked_negative.status_code, 400, blocked_negative.content)
            self.assertEqual(blocked_negative.json()["detail"], "金额必须大于零")
        self.assertEqual(confirmed_balance(), Decimal("600000.00"))
        self.assertFalse(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", status="confirmed", amount=Decimal("500000.00")).exists()
        )

        scoped = suggestions_from(
            "scoped-currency.txt",
            "\n".join(
                [
                    "币种：CNY",
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：SCOPE-CNY",
                    "币种：USD",
                    "方向：收入",
                    "金额：50,000 美元",
                    "银行流水号：SCOPE-USD",
                ]
            ),
            "request-m3-scoped-currency",
        )
        cny_income = next(item for item in scoped if "SCOPE-CNY" in item["support_quote"])
        usd_income = next(item for item in scoped if "SCOPE-USD" in item["support_quote"])
        self.assertEqual(cny_income["status"], "proposed")
        self.assertEqual(cny_income["direction"], "income")
        self.assertEqual(cny_income["amount"], "100000.00")
        self.assertEqual(cny_income["currency"], "CNY")
        self.assertEqual(usd_income["direction"], "income")
        self.assertEqual(usd_income["amount"], "50000.00")
        self.assertEqual(usd_income["currency"], "USD")
        saved_cny = accept_confirmed(cny_income)
        saved_usd = self.client.post(f"/api/v1/suggestions/{usd_income['id']}/accept/", **headers)
        self.assertEqual(saved_usd.status_code, 200, saved_usd.content)
        self.assertEqual(saved_usd.json()["fact"]["currency"], "USD")
        usd_confirmed = self.client.post(
            f"/api/v1/facts/{saved_usd.json()['fact']['id']}/confirm/",
            data={"record_version": saved_usd.json()["fact"]["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.client.post(
            f"/api/v1/facts/{saved_usd.json()['fact']['id']}/attribute/",
            data={"record_version": usd_confirmed.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        blocked_usd = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": saved_usd.json()["fact"]["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked_usd.status_code, 400, blocked_usd.content)
        self.assertEqual(blocked_usd.json()["detail"], "币种不同，须先确认汇率和折算依据，不能直接抵扣")
        self.assertEqual(confirmed_balance(), Decimal("600000.00"))
        cny_balance = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": saved_cny["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(cny_balance.status_code, 201, cny_balance.content)
        self.assertEqual(cny_balance.json()["balance"]["amount"], "500000.00")

        aud_page = suggestions_from(
            "scoped-aud.txt",
            "\n".join(
                [
                    "币种：CNY",
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：SCOPE-CNY2",
                    "币种：AUD",
                    "方向：收入",
                    "金额：50,000 元",
                    "银行流水号：SCOPE-AUD",
                ]
            ),
            "request-m3-scoped-aud",
        )
        aud_income = next(item for item in aud_page if "SCOPE-AUD" in (item.get("support_quote") or ""))
        self.assertEqual(aud_income["status"], "refused")
        self.assertNotEqual(aud_income["currency"], "CNY")
        self.assertIn("不支持的币种", aud_income["refusal"])
        blocked_aud = self.client.post(f"/api/v1/suggestions/{aud_income['id']}/accept/", **headers)
        self.assertEqual(blocked_aud.status_code, 400, blocked_aud.content)
        self.assertFalse(
            any(item["amount"] == "50000.00" and item["currency"] == "CNY" for item in aud_page)
        )
        self.assertEqual(confirmed_balance(), Decimal("500000.00"))

    def test_field_roles_keep_balance_accurate(self):
        matter_id, headers = self.filed_matter()
        claim = self._cny_claim(headers, matter_id)

        def suggestions_from(name, text, request_id):
            uploaded = self.upload(headers, matter_id, name, text.encode(), request_id)
            call_command("run_worker", "--once")
            extracted = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "fact_extract",
                    "source_material_id": uploaded.json()["id"],
                    "source_page": self.page_of(headers, uploaded.json()["id"]),
                },
                content_type="application/json",
                **headers,
            )
            self.assertEqual(extracted.status_code, 200, extracted.content)
            return extracted.json()["suggestions"]

        def accept_confirmed(suggestion):
            saved = self.client.post(f"/api/v1/suggestions/{suggestion['id']}/accept/", **headers)
            self.assertEqual(saved.status_code, 200, saved.content)
            confirmed = self.client.post(
                f"/api/v1/facts/{saved.json()['fact']['id']}/confirm/",
                data={"record_version": saved.json()["fact"]["record_version"]},
                content_type="application/json",
                **headers,
            )
            attributed = self.client.post(
                f"/api/v1/facts/{saved.json()['fact']['id']}/attribute/",
                data={"record_version": confirmed.json()["record_version"], "attribution": "this_matter"},
                content_type="application/json",
                **headers,
            )
            self.assertEqual(attributed.status_code, 200, attributed.content)
            return saved.json()["fact"]

        def confirmed_balance():
            return FactStatement.objects.filter(matter_id=matter_id, origin="balance", status="confirmed").latest("id").amount

        def reconcile(receipt_id):
            return self.client.post(
                f"/api/v1/matters/{matter_id}/reconcile/",
                data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt_id},
                content_type="application/json",
                **headers,
            )

        for name, text, request_id in (
            (
                "minus-wan-symbol.txt",
                "方向：收入\n金额：-￥10万元\n银行流水号：NEG-WAN-YEN\n",
                "request-m3-minus-wan-symbol",
            ),
            (
                "minus-wan-code.txt",
                "方向：收入\n金额：-CNY 10万元\n银行流水号：NEG-WAN-CNY\n",
                "request-m3-minus-wan-code",
            ),
        ):
            negative = next(item for item in suggestions_from(name, text, request_id) if item["amount"] == "-100000.00")
            self.assertEqual(negative["currency"], "CNY")
            self.assertNotEqual(negative["amount"], "100000.00")
            blocked_negative = self.client.post(f"/api/v1/suggestions/{negative['id']}/accept/", **headers)
            self.assertEqual(blocked_negative.status_code, 400, blocked_negative.content)
            self.assertEqual(blocked_negative.json()["detail"], "金额必须大于零")
        self.assertFalse(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", amount=Decimal("700000.00")).exists()
        )

        posted = next(
            item
            for item in suggestions_from(
                "amount-and-balance.txt",
                "方向：收入\n金额：50,000 元 余额：20万元\n银行流水号：BAL-50\n",
                "request-m3-amount-and-balance",
            )
            if item["direction"] == "income"
        )
        self.assertEqual(posted["status"], "proposed")
        self.assertEqual(posted["amount"], "50000.00")
        self.assertEqual(posted["currency"], "CNY")
        self.assertNotEqual(posted["amount"], "200000.00")
        saved_posted = accept_confirmed(posted)
        posted_balance = reconcile(saved_posted["id"])
        self.assertEqual(posted_balance.status_code, 201, posted_balance.content)
        self.assertEqual(posted_balance.json()["balance"]["amount"], "750000.00")
        self.assertFalse(
            FactStatement.objects.filter(matter_id=matter_id, direction="income", amount=Decimal("200000.00")).exists()
        )
        balance_only = suggestions_from(
            "balance-only.txt",
            "方向：收入\n余额：20万元\n银行流水号：BAL-ONLY\n",
            "request-m3-balance-only",
        )
        self.assertFalse(any(item["amount"] == "200000.00" for item in balance_only))
        unclear_balance = next(item for item in balance_only if "无法确认" in (item.get("refusal") or ""))
        self.assertEqual(unclear_balance["status"], "refused")
        blocked_balance = self.client.post(f"/api/v1/suggestions/{unclear_balance['id']}/accept/", **headers)
        self.assertEqual(blocked_balance.status_code, 400, blocked_balance.content)
        mixed = suggestions_from(
            "mixed-wan.txt",
            "方向：收入\n到账 50,000 元，另有 20万元\n银行流水号：MIX-WAN\n",
            "request-m3-mixed-wan",
        )
        self.assertFalse(any(item["amount"] == "200000.00" for item in mixed))
        unclear_mixed = next(item for item in mixed if "无法确认" in (item.get("refusal") or ""))
        self.assertEqual(unclear_mixed["status"], "refused")
        self.assertEqual(confirmed_balance(), Decimal("750000.00"))

        ordered = suggestions_from(
            "currency-order.txt",
            "\n".join(
                [
                    "方向：收入",
                    "金额：100,000",
                    "银行流水号：ORDER-USD",
                    "币种：USD",
                    "方向：收入",
                    "金额：50,000",
                    "银行流水号：ORDER-CNY",
                    "币种：CNY",
                ]
            ),
            "request-m3-currency-order",
        )
        usd_income = next(item for item in ordered if "ORDER-USD" in item["support_quote"])
        cny_income = next(item for item in ordered if "ORDER-CNY" in item["support_quote"])
        self.assertEqual(usd_income["status"], "proposed")
        self.assertEqual(usd_income["amount"], "100000.00")
        self.assertEqual(usd_income["currency"], "USD")
        self.assertEqual(cny_income["status"], "proposed")
        self.assertEqual(cny_income["amount"], "50000.00")
        self.assertEqual(cny_income["currency"], "CNY")
        saved_usd = accept_confirmed(usd_income)
        blocked_usd = reconcile(saved_usd["id"])
        self.assertEqual(blocked_usd.status_code, 400, blocked_usd.content)
        self.assertEqual(blocked_usd.json()["detail"], "币种不同，须先确认汇率和折算依据，不能直接抵扣")
        self.assertEqual(confirmed_balance(), Decimal("750000.00"))
        saved_cny = accept_confirmed(cny_income)
        cny_balance = reconcile(saved_cny["id"])
        self.assertEqual(cny_balance.status_code, 201, cny_balance.content)
        self.assertEqual(cny_balance.json()["balance"]["amount"], "700000.00")

        unit_conflict = suggestions_from(
            "currency-tail-unit.txt",
            "\n".join(
                [
                    "方向：收入",
                    "金额：100,000 元",
                    "银行流水号：TAIL-USD",
                    "币种：USD",
                    "方向：收入",
                    "金额：50,000 元",
                    "银行流水号：TAIL-CNY",
                    "币种：CNY",
                ]
            ),
            "request-m3-currency-tail-unit",
        )
        tail_usd = next(item for item in unit_conflict if "TAIL-USD" in item["support_quote"])
        tail_cny = next(item for item in unit_conflict if "TAIL-CNY" in item["support_quote"])
        self.assertEqual(tail_usd["status"], "refused")
        self.assertNotEqual(tail_usd["currency"], "CNY")
        self.assertIn("币种声明与金额单位不一致", tail_usd["refusal"])
        blocked_tail = self.client.post(f"/api/v1/suggestions/{tail_usd['id']}/accept/", **headers)
        self.assertEqual(blocked_tail.status_code, 400, blocked_tail.content)
        self.assertEqual(tail_cny["status"], "proposed")
        self.assertEqual(tail_cny["amount"], "50000.00")
        self.assertEqual(tail_cny["currency"], "CNY")
        saved_tail = accept_confirmed(tail_cny)
        tail_balance = reconcile(saved_tail["id"])
        self.assertEqual(tail_balance.status_code, 201, tail_balance.content)
        self.assertEqual(tail_balance.json()["balance"]["amount"], "650000.00")

        dashed = next(
            item
            for item in suggestions_from(
                "dash-serial.txt",
                "方向：收入\n金额：100,000 元\n银行流水号：-\n",
                "request-m3-dash-serial",
            )
            if item["direction"] == "income"
        )
        self.assertEqual(dashed["status"], "proposed")
        self.assertEqual(dashed["amount"], "100000.00")
        self.assertEqual(dashed["currency"], "CNY")
        saved_dash = accept_confirmed(dashed)
        self.assertEqual(saved_dash["serial"], "")
        blocked_dash = reconcile(saved_dash["id"])
        self.assertEqual(blocked_dash.status_code, 400, blocked_dash.content)
        self.assertEqual(blocked_dash.json()["detail"], "这笔交易缺少银行流水号，不能直接抵扣，请先人工核对")
        manual_dash = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "人工录入占位流水号", "amount": "100000.00", "currency": "CNY", "fact_type": "income"},
            content_type="application/json",
            **headers,
        )
        rejected_dash = self.client.post(
            f"/api/v1/facts/{manual_dash.json()['id']}/identify/",
            data={"record_version": manual_dash.json()["record_version"], "serial": "-"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(rejected_dash.status_code, 400, rejected_dash.content)
        self.assertEqual(rejected_dash.json()["detail"], "请填写核对后的银行流水号")
        self.assertEqual(confirmed_balance(), Decimal("650000.00"))
        self.assertFalse(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", amount=Decimal("600000.00")).exists()
        )

    def test_transaction_fields_cannot_borrow_evidence_from_other_fields(self):
        matter_id, headers = self.filed_matter()
        cases = [
            ("方向：收入\n冻结金额：100,000 元", None),
            ("方向：收入\n预授权金额：100,000 元", None),
            ("方向：收入\n金额：50,000 余额：20万元", "50000.00"),
            ("方向：收入\n金额：50,000 摘要：人民币", "50000.00"),
            ("方向：收入\n金额：50,000\n附言：金额均为人民币", "50000.00"),
            ("金额：100,000 元\n摘要：收入退回", "100000.00"),
            ("金额：100,000 元\n备注：方向：收入", "100000.00"),
            ("方向：收入\n金额：-人民币 100,000 元", "-100000.00"),
            ("方向：收入\n交易金额：－人民币十万元", "-100000.00"),
        ]
        for index, (text, amount) in enumerate(cases):
            with self.subTest(text=text):
                page = f"{text}\n银行流水号：FIELD-{index}"
                upload = self.upload(headers, matter_id, f"field-{index}.txt", page.encode(), f"request-m3-field-{index}")
                call_command("run_worker", "--once")
                material_id = upload.json()["id"]
                response = self.client.post(
                    f"/api/v1/matters/{matter_id}/skills/",
                    data={
                        "skill": "fact_extract",
                        "source_material_id": material_id,
                        "source_page": self.page_of(headers, material_id),
                    },
                    content_type="application/json",
                    **headers,
                )
                self.assertEqual(response.status_code, 200, response.content)
                (suggestion,) = response.json()["suggestions"]
                self.assertEqual(suggestion["amount"], amount)
                if amount == "-100000.00":
                    self.assertEqual(suggestion["currency"], "CNY")
                else:
                    self.assertEqual(suggestion["status"], "refused")
                    self.assertEqual(suggestion["currency"], "")
                rejected = self.client.post(f"/api/v1/suggestions/{suggestion['id']}/accept/", **headers)
                self.assertEqual(rejected.status_code, 400, rejected.content)
        self.assertFalse(FactStatement.objects.filter(matter_id=matter_id).exists())

        # Genuine fields still win when an unrelated balance or memo names another currency.
        claim = self._cny_claim(headers, matter_id)
        _, receipt = self._confirmed_income(
            headers, matter_id, "real.txt",
            "方向：收入\n交易金额：50,000 元 冻结金额：20万元 余额：200 USD\n银行流水号：REAL-1\n摘要：支出 10 万美元",
            "request-m3-real-fields",
        )
        self.assertEqual((receipt["amount"], receipt["currency"], receipt["serial"]), ("50000.00", "CNY", "REAL-1"))
        result = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(result.status_code, 201, result.content)
        self.assertEqual(result.json()["balance"]["amount"], "750000.00")

    def test_model_excerpt_and_stored_suggestion_require_the_same_transaction_evidence(self):
        matter_id, headers = self.filed_matter()
        text = "方向：收入\n冻结金额：100,000 元\n银行流水号：FROZEN-1"
        upload = self.upload(headers, matter_id, "frozen.txt", text.encode(), "request-m3-frozen-model")
        call_command("run_worker", "--once")
        material_id = upload.json()["id"]
        answer = {"quote": "100,000 元", "amount": "100000", "currency": "CNY", "direction": "income", "candidate": "收入"}
        with override_settings(MODEL_BACKEND="ollama"), patch(
            "apps.practice.model_gateway.LocalModel.generate", return_value=json.dumps({"suggestions": [answer]})
        ):
            response = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={"skill": "fact_extract", "source_material_id": material_id, "source_page": self.page_of(headers, material_id)},
                content_type="application/json",
                **headers,
            )
        self.assertEqual(response.status_code, 200, response.content)
        (suggestion,) = response.json()["suggestions"]
        self.assertEqual(suggestion["status"], "refused")
        self.assertIsNone(suggestion["amount"])
        # Simulate a pending suggestion saved before the stricter parser was installed.
        SkillSuggestion.objects.filter(pk=suggestion["id"]).update(
            status=SkillSuggestion.PROPOSED, amount=Decimal("100000.00"), currency="CNY", direction="income",
        )
        rejected = self.client.post(f"/api/v1/suggestions/{suggestion['id']}/accept/", **headers)
        self.assertEqual(rejected.status_code, 400, rejected.content)
        self.assertFalse(FactStatement.objects.filter(matter_id=matter_id).exists())

    def test_placeholder_serial_never_counts_as_an_identified_receipt(self):
        matter_id, headers = self.filed_matter()
        claim = self._cny_claim(headers, matter_id)
        _, receipt = self._confirmed_income(
            headers, matter_id, "placeholder.txt", "收支方向：收入\n到账金额：100,000 元\n银行流水号：N/A\n摘要：银行流水号：OLD-1",
            "request-m3-na-serial",
        )
        self.assertEqual(receipt["serial"], "")
        for serial in ("N/A", " n / a ", "N.A.", "NULL", "None", "unknown", "---"):
            with self.subTest(serial=serial):
                result = self.client.post(
                    f"/api/v1/facts/{receipt['id']}/identify/",
                    data={"record_version": receipt["record_version"], "serial": serial},
                    content_type="application/json",
                    **headers,
                )
                self.assertEqual(result.status_code, 400, result.content)
        blocked = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim["id"], "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked.status_code, 400, blocked.content)
        self.assertIn("缺少银行流水号", blocked.json()["detail"])
        self.assertFalse(FactStatement.objects.filter(matter_id=matter_id, origin="balance").exists())
        valid = self.client.post(
            f"/api/v1/facts/{receipt['id']}/identify/",
            data={"record_version": receipt["record_version"], "serial": "NA/2026-01"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(valid.status_code, 200, valid.content)
        self.assertEqual(valid.json()["serial"], "NA/2026-01")

    def test_negative_and_foreign_currency_income_cannot_deduct(self):
        matter_id, headers = self.filed_matter()
        claim = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "客户陈述对方尚欠八十万", "amount": "800000.00", "currency": "CNY", "fact_type": "client_claim"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(claim.status_code, 201, claim.content)
        confirmed_claim = self.client.post(
            f"/api/v1/facts/{claim.json()['id']}/confirm/",
            data={"record_version": claim.json()["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(confirmed_claim.status_code, 200, confirmed_claim.content)
        negative = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "银行到账负十万元", "amount": "-100000.00", "currency": "CNY", "fact_type": "income"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(negative.status_code, 400, negative.content)
        self.assertEqual(negative.json()["detail"], "金额必须大于零")
        planted = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "银行到账十万元", "amount": "100000.00", "currency": "CNY", "fact_type": "income"},
            content_type="application/json",
            **headers,
        )
        confirmed = self.client.post(
            f"/api/v1/facts/{planted.json()['id']}/confirm/",
            data={"record_version": planted.json()["record_version"]},
            content_type="application/json",
            **headers,
        )
        attributed = self.client.post(
            f"/api/v1/facts/{planted.json()['id']}/attribute/",
            data={"record_version": confirmed.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        identified = self.client.post(
            f"/api/v1/facts/{planted.json()['id']}/identify/",
            data={"record_version": attributed.json()["record_version"], "serial": "BNK-NEG-100"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(identified.status_code, 200, identified.content)
        FactStatement.objects.filter(pk=planted.json()["id"]).update(amount=Decimal("-100000.00"))
        blocked_negative = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim.json()["id"], "receipt_fact_id": planted.json()["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked_negative.status_code, 400, blocked_negative.content)
        self.assertEqual(blocked_negative.json()["detail"], "负数收入不能抵扣")
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id, origin="balance").count(), 0)
        FactStatement.objects.filter(pk=planted.json()["id"]).update(amount=Decimal("100000.00"), currency="USD")
        blocked_currency = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim.json()["id"], "receipt_fact_id": planted.json()["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked_currency.status_code, 400, blocked_currency.content)
        self.assertEqual(blocked_currency.json()["detail"], "币种不同，须先确认汇率和折算依据，不能直接抵扣")
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id, origin="balance").count(), 0)
        usd = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "银行到账十万美元", "amount": "100000.00", "currency": "USD", "fact_type": "income"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(usd.status_code, 201, usd.content)
        self.assertEqual(usd.json()["currency"], "USD")
        usd_confirmed = self.client.post(
            f"/api/v1/facts/{usd.json()['id']}/confirm/",
            data={"record_version": usd.json()["record_version"]},
            content_type="application/json",
            **headers,
        )
        usd_attributed = self.client.post(
            f"/api/v1/facts/{usd.json()['id']}/attribute/",
            data={"record_version": usd_confirmed.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        usd_identified = self.client.post(
            f"/api/v1/facts/{usd.json()['id']}/identify/",
            data={"record_version": usd_attributed.json()["record_version"], "serial": "BNK-USD-100"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(usd_identified.status_code, 200, usd_identified.content)
        crossed = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim.json()["id"], "receipt_fact_id": usd.json()["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(crossed.status_code, 400, crossed.content)
        self.assertEqual(crossed.json()["detail"], "币种不同，须先确认汇率和折算依据，不能直接抵扣")
        self.assertFalse(
            FactStatement.objects.filter(matter_id=matter_id, origin="balance", amount=Decimal("700000.00")).exists()
        )
        FactStatement.objects.filter(pk=planted.json()["id"]).update(currency="CNY")
        balanced = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim.json()["id"], "receipt_fact_id": planted.json()["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(balanced.status_code, 201, balanced.content)
        self.assertEqual(balanced.json()["balance"]["amount"], "700000.00")
        self.assertEqual(balanced.json()["claim"]["amount"], "800000.00")

    def test_extracted_sign_and_currency_cannot_be_dropped_on_rebind(self):
        matter_id, headers = self.filed_matter()
        claim = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "客户陈述对方尚欠八十万", "amount": "800000.00", "currency": "CNY", "fact_type": "client_claim"},
            content_type="application/json",
            **headers,
        )
        confirmed_claim = self.client.post(
            f"/api/v1/facts/{claim.json()['id']}/confirm/",
            data={"record_version": claim.json()["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(confirmed_claim.status_code, 200, confirmed_claim.content)
        negative = self.upload(
            headers,
            matter_id,
            "negative.txt",
            "方向：收入\n金额：-100,000 CNY\n银行流水号：BNK-SIGN\n".encode(),
            "request-m3-sign",
        )
        call_command("run_worker", "--once")
        extracted_negative = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={
                "skill": "fact_extract",
                "source_material_id": negative.json()["id"],
                "source_page": self.page_of(headers, negative.json()["id"]),
            },
            content_type="application/json",
            **headers,
        )
        negative_suggestion = next(item for item in extracted_negative.json()["suggestions"] if item["direction"] == "income")
        self.assertEqual(negative_suggestion["amount"], "-100000.00")
        self.assertEqual(negative_suggestion["currency"], "CNY")
        rejected = self.client.post(f"/api/v1/suggestions/{negative_suggestion['id']}/accept/", **headers)
        self.assertEqual(rejected.status_code, 400, rejected.content)
        self.assertEqual(rejected.json()["detail"], "金额必须大于零")
        usd_file = self.upload(
            headers,
            matter_id,
            "usd.txt",
            "方向：收入\n金额：100,000 USD\n银行流水号：BNK-EXTRACT-USD\n".encode(),
            "request-m3-extract-usd",
        )
        call_command("run_worker", "--once")
        extracted_usd = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={
                "skill": "fact_extract",
                "source_material_id": usd_file.json()["id"],
                "source_page": self.page_of(headers, usd_file.json()["id"]),
            },
            content_type="application/json",
            **headers,
        )
        usd_suggestion = next(item for item in extracted_usd.json()["suggestions"] if item["direction"] == "income")
        self.assertEqual(usd_suggestion["amount"], "100000.00")
        self.assertEqual(usd_suggestion["currency"], "USD")
        accepted_usd = self.client.post(f"/api/v1/suggestions/{usd_suggestion['id']}/accept/", **headers)
        self.assertEqual(accepted_usd.status_code, 200, accepted_usd.content)
        self.assertEqual(accepted_usd.json()["fact"]["currency"], "USD")
        usd_confirmed = self.client.post(
            f"/api/v1/facts/{accepted_usd.json()['fact']['id']}/confirm/",
            data={"record_version": accepted_usd.json()["fact"]["record_version"]},
            content_type="application/json",
            **headers,
        )
        usd_attributed = self.client.post(
            f"/api/v1/facts/{accepted_usd.json()['fact']['id']}/attribute/",
            data={"record_version": usd_confirmed.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        blocked_usd = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim.json()["id"], "receipt_fact_id": accepted_usd.json()["fact"]["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked_usd.status_code, 400, blocked_usd.content)
        self.assertEqual(blocked_usd.json()["detail"], "币种不同，须先确认汇率和折算依据，不能直接抵扣")
        model_file = self.upload(
            headers,
            matter_id,
            "model-usd.txt",
            "方向：收入\n金额：100,000 USD\n".encode(),
            "request-m3-model-usd",
        )
        call_command("run_worker", "--once")
        with override_settings(MODEL_BACKEND="ollama"), patch(
            "apps.practice.model_gateway.LocalModel.generate",
            return_value=json.dumps(
                {
                    "suggestions": [
                        {
                            "quote": "金额：100,000 USD",
                            "amount": "100000.00",
                            "direction": "income",
                            "candidate": "收入十万美元",
                            "currency": "USD",
                        }
                    ]
                }
            ),
        ):
            modeled = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "fact_extract",
                    "source_material_id": model_file.json()["id"],
                    "source_page": self.page_of(headers, model_file.json()["id"]),
                },
                content_type="application/json",
                **headers,
            )
        self.assertEqual(modeled.status_code, 200, modeled.content)
        self.assertEqual(modeled.json()["suggestions"][0]["currency"], "USD")
        accepted_model = self.client.post(f"/api/v1/suggestions/{modeled.json()['suggestions'][0]['id']}/accept/", **headers)
        self.assertEqual(accepted_model.status_code, 200, accepted_model.content)
        self.assertEqual(accepted_model.json()["fact"]["currency"], "USD")
        _first, receipt = self._confirmed_income(
            headers,
            matter_id,
            "cny.txt",
            "方向：收入\n金额：100,000 元\n银行流水号：BNK-REBIND\n",
            "request-m3-rebind-cny",
        )
        kept = self.client.post(
            f"/api/v1/matters/{matter_id}/reconcile/",
            data={"claim_fact_id": claim.json()["id"], "receipt_fact_id": receipt["id"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(kept.status_code, 201, kept.content)
        self.assertEqual(kept.json()["balance"]["amount"], "700000.00")
        unrelated = self.client.post(
            f"/api/v1/facts/{receipt['id']}/attribute/",
            data={"record_version": receipt["record_version"], "attribution": "unrelated"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(unrelated.status_code, 200, unrelated.content)
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id, origin="balance", status=FactStatement.CONFIRMED).count(), 0)
        replacement = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "银行到账十万美元", "amount": "100000.00", "currency": "USD", "fact_type": "income"},
            content_type="application/json",
            **headers,
        )
        replacement_confirmed = self.client.post(
            f"/api/v1/facts/{replacement.json()['id']}/confirm/",
            data={"record_version": replacement.json()["record_version"]},
            content_type="application/json",
            **headers,
        )
        replacement_attributed = self.client.post(
            f"/api/v1/facts/{replacement.json()['id']}/attribute/",
            data={"record_version": replacement_confirmed.json()["record_version"], "attribution": "this_matter"},
            content_type="application/json",
            **headers,
        )
        rebound = self.client.post(
            f"/api/v1/facts/{replacement.json()['id']}/identify/",
            data={"record_version": replacement_attributed.json()["record_version"], "serial": "BNK-REBIND"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(rebound.status_code, 400, rebound.content)
        self.assertEqual(rebound.json()["detail"], "币种不同，须先确认汇率和折算依据，不能直接抵扣")
        self.assertIsNone(FactStatement.objects.get(pk=replacement.json()["id"]).ledger_transaction_id)
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id, origin="balance", status=FactStatement.CONFIRMED).count(), 0)
        self.assertEqual(FactStatement.objects.get(pk=claim.json()["id"]).amount, Decimal("800000.00"))

    def test_compound_receipt_claim_is_only_partial(self):
        matter_id, headers = self.filed_matter()
        uploaded = self.upload(headers, matter_id, "received.txt", "买方已收到货物。\n".encode(), "request-m3-compound")
        call_command("run_worker", "--once")
        checked = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={
                "skill": "evidence",
                "source_material_id": uploaded.json()["id"],
                "source_page": self.page_of(headers, uploaded.json()["id"]),
                "claim": "买方已收到货物且验收合格",
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(checked.status_code, 200, checked.content)
        suggestion = checked.json()["suggestions"][0]
        self.assertEqual(suggestion["relation"], "partial")
        self.assertIs(suggestion["supports"], False)
        self.assertIn("不能把整句标为已证实", suggestion["unknown"])
        self.assertIn("验收合格", suggestion["unknown"])

    def test_signing_package_expires_when_the_plan_changes(self):
        matter_id, headers = self.filed_matter()
        lawyer = self.auth("demo-lawyer")
        assistant = self.auth("demo-assistant")
        created = self.client.post(
            f"/api/v1/matters/{matter_id}/decisions/",
            data={"client_instruction": "书面确认协议定稿", "approved_body": "方案A"},
            content_type="application/json",
            **headers,
        )
        approved = self.client.post(
            f"/api/v1/decisions/{created.json()['id']}/approve/",
            data={"record_version": created.json()["record_version"]},
            content_type="application/json",
            **lawyer,
        )
        sentence = self.client.post(
            f"/api/v1/decisions/{created.json()['id']}/authorize/",
            data={"record_version": approved.json()["record_version"], "signing_voucher": "客户不同意签约"},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(sentence.status_code, 400, sentence.content)
        self.assertEqual(SigningAuthorization.objects.filter(matter_id=matter_id).count(), 0)
        refused = self.client.post(
            f"/api/v1/decisions/{created.json()['id']}/authorize/",
            data=self.authorization(approved.json()["record_version"], "客户不同意签约", granted=False),
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(refused.status_code, 400, refused.content)
        self.assertEqual(refused.json()["detail"], "请选择授权成立、审核不通过或撤销已有授权")
        self.assertEqual(SigningAuthorization.objects.filter(matter_id=matter_id).count(), 0)
        self.assertEqual(DecisionRecord.objects.get(pk=created.json()["id"]).signing_status, "")
        voucher = "授权代表出具确认函 DEMO-AUTH-003，确认可以签署"
        blocked = self.client.post(
            f"/api/v1/decisions/{created.json()['id']}/authorize/",
            data=self.authorization(approved.json()["record_version"], voucher),
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(blocked.status_code, 403, blocked.content)
        authorized = self.client.post(
            f"/api/v1/decisions/{created.json()['id']}/authorize/",
            data=self.authorization(approved.json()["record_version"], voucher),
            content_type="application/json",
            **lawyer,
        )
        self.assertTrue(authorized.json()["signing_authorized"])
        current = authorized.json()
        for body, instruction in (("方案B", "书面确认方案B"), ("方案C", "书面确认方案C")):
            revised = self.client.post(
                f"/api/v1/decisions/{current['id']}/revise/",
                data={
                    "record_version": current["record_version"],
                    "approved_body": body,
                    "client_instruction": instruction,
                    "change_reason": "条款改变",
                },
                content_type="application/json",
                **lawyer,
            )
            self.assertEqual(revised.status_code, 200, revised.content)
            signed = self.client.post(
                f"/api/v1/decisions/{revised.json()['id']}/approve/",
                data={"record_version": revised.json()["record_version"]},
                content_type="application/json",
                **lawyer,
            )
            self.assertEqual(signed.status_code, 200, signed.content)
            self.assertFalse(signed.json()["signing_authorized"])
            reused = self.client.post(
                f"/api/v1/decisions/{revised.json()['id']}/authorize/",
                data=self.authorization(signed.json()["record_version"], voucher),
                content_type="application/json",
                **lawyer,
            )
            self.assertEqual(reused.status_code, 400, reused.content)
            self.assertEqual(reused.json()["detail"], "这份授权凭证已经绑定过方案版本，条款变更后须取得新的授权")
            self.assertFalse(DecisionRecord.objects.get(pk=revised.json()["id"]).signing_status)
            current = signed.json()
        self.assertEqual(SigningAuthorization.objects.filter(matter_id=matter_id, status=SigningAuthorization.ACTIVE).count(), 0)

    def test_missing_and_partial_citations_do_not_become_official_evidence(self):
        matter_id, headers = self.filed_matter()
        buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.write(buffer)
        uploaded = self.upload(headers, matter_id, "receipt.txt", "签收记载：已收到第二批货物\n签收人是否获得买方收货授权：未记载\n".encode(), "request-m3-receipt")
        call_command("run_worker", "--once")
        page = self.page_of(headers, uploaded.json()["id"])
        partial = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={
                "skill": "evidence",
                "source_material_id": uploaded.json()["id"],
                "source_page": page,
                "claim": "买方收到货物且验收合格",
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(partial.status_code, 200, partial.content)
        suggestion = partial.json()["suggestions"][0]
        self.assertEqual(suggestion["status"], "proposed")
        self.assertIn("已收到第二批货物", suggestion["support_quote"])
        self.assertEqual(suggestion["relation"], "partial")
        self.assertIs(suggestion["supports"], False)
        self.assertIn("不能把整句标为已证实", suggestion["unknown"])
        self.assertEqual(EvidenceLink.objects.filter(material_id=uploaded.json()["id"]).count(), 0)
        refused = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={
                "skill": "evidence",
                "source_material_id": uploaded.json()["id"],
                "source_page": page,
                "claim": "法院已经判决胜诉",
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(refused.json()["suggestions"][0]["status"], "refused")
        self.assertEqual(refused.json()["suggestions"][0]["refusal"], "引文不存在")
        blocked = self.client.post(f"/api/v1/suggestions/{refused.json()['suggestions'][0]['id']}/accept/", **headers)
        self.assertEqual(blocked.status_code, 400, blocked.content)
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id).count(), 0)
        self.assertEqual(buffer.getvalue()[:4], b"%PDF")

    def test_contradictory_sources_are_kept_apart(self):
        matter_id, headers = self.filed_matter()
        self.upload(headers, matter_id, "received.txt", "2026-02-01 第二批货物已收到。".encode(), "request-m3-received")
        self.upload(headers, matter_id, "pending.txt", "2026-03-01 第二批货物尚未交付。".encode(), "request-m3-pending")
        call_command("run_worker", "--once")
        timeline = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={"skill": "timeline"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(timeline.status_code, 200, timeline.content)
        rows = timeline.json()["suggestions"]
        quotes = " ".join(item["support_quote"] for item in rows)
        self.assertIn("已收到", quotes)
        self.assertIn("尚未交付", quotes)
        self.assertTrue(any("未合并" in item["unknown"] for item in rows))
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id).count(), 0)
        event = next(item for item in rows if "已收到" in item["support_quote"])
        self.assertEqual(event["kind"], "event")
        self.assertEqual(event["occurred_on"], "2026-02-01")
        accepted = self.client.post(f"/api/v1/suggestions/{event['id']}/accept/", **headers)
        self.assertEqual(accepted.status_code, 200, accepted.content)
        self.assertEqual(accepted.json()["fact"]["occurred_on"], "2026-02-01")
        self.assertIsNone(accepted.json()["fact"]["amount"])
        self.assertEqual(accepted.json()["fact"]["status"], "open")

    def test_negotiation_does_not_authorize_signing_and_a_change_needs_review(self):
        matter_id, headers = self.filed_matter()
        buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=180, height=180)
        writer.write(buffer)
        uploaded = self.upload(headers, matter_id, "one.pdf", buffer.getvalue(), "request-m3-deadline")
        call_command("run_worker", "--once")
        page = self.page_of(headers, uploaded.json()["id"])
        lawyer = self.auth("demo-lawyer")
        due = (timezone.localdate() + timedelta(days=1)).isoformat()
        deadline = self.client.post(
            f"/api/v1/matters/{matter_id}/deadlines/",
            data={
                "trigger_event": "付款节点",
                "source_material_id": uploaded.json()["id"],
                "source_page": page,
                "start_known": True,
                "official_due_date": due,
            },
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(deadline.status_code, 201, deadline.content)
        talked = self.client.post(
            f"/api/v1/matters/{matter_id}/decisions/",
            data={"client_instruction": "可以谈", "approved_body": "继续准备仲裁", "lawyer_opinion": MARKER},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(talked.status_code, 201, talked.content)
        blocked = self.client.post(
            f"/api/v1/decisions/{talked.json()['id']}/approve/",
            data={"record_version": talked.json()["record_version"]},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(blocked.status_code, 400, blocked.content)
        self.assertEqual(blocked.json()["detail"], "可以谈尚未形成签约授权")
        self.assertFalse(talked.json()["signing_authorized"])
        agreed = self.client.post(
            f"/api/v1/matters/{matter_id}/decisions/",
            data={
                "premise": "原方案准备仲裁",
                "client_instruction": "书面确认协议定稿",
                "approved_body": "分两期支付60万元",
                "lawyer_opinion": MARKER,
            },
            content_type="application/json",
            **headers,
        )
        approved = self.client.post(
            f"/api/v1/decisions/{agreed.json()['id']}/approve/",
            data={"record_version": agreed.json()["record_version"]},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(approved.status_code, 200, approved.content)
        self.assertFalse(approved.json()["signing_authorized"])
        self.assertEqual(approved.json()["signing_status"], "")
        drafted = self.client.post(f"/api/v1/decisions/{agreed.json()['id']}/draft/", **lawyer)
        self.assertEqual(drafted.status_code, 200, drafted.content)
        self.assertNotIn(MARKER, drafted.json()["source"])
        self.assertNotIn(MARKER, drafted.json()["draft"])
        self.assertIn("分两期支付60万元", drafted.json()["draft"])
        revised = self.client.post(
            f"/api/v1/decisions/{agreed.json()['id']}/revise/",
            data={
                "record_version": approved.json()["record_version"],
                "approved_body": "改为一次支付",
                "client_instruction": "书面确认新条款",
                "change_reason": "付款条款改变",
            },
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(revised.status_code, 200, revised.content)
        self.assertEqual(revised.json()["status"], "pending")
        self.assertEqual(revised.json()["detail"], "条款已变更，须重新审核")
        self.assertEqual(DecisionRecord.objects.get(pk=agreed.json()["id"]).status, DecisionRecord.SUSPENDED)
        workbench = self.client.get("/api/v1/workbench/", **lawyer).json()
        self.assertTrue(any(item["kind"] == "deadline_due_soon" for item in workbench["due_soon"]))

    def test_a_stopped_model_still_allows_manual_facts(self):
        matter_id, headers = self.filed_matter()
        with override_settings(MODEL_BACKEND="off"):
            capability = self.client.get("/api/v1/agent/capability/", **headers)
            self.assertEqual(capability.json()["label"], "模型已停用")
            stopped = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={"skill": "timeline"},
                content_type="application/json",
                **headers,
            )
            self.assertEqual(stopped.json()["status"], "disabled")
            self.assertIn("人工录入", stopped.json()["reason"])
            manual = self.client.post(
                f"/api/v1/matters/{matter_id}/facts/",
                data={"body": "人工记下的事实", "amount": "800000.00", "currency": "CNY", "fact_type": "client_claim"},
                content_type="application/json",
                **headers,
            )
        self.assertEqual(manual.status_code, 201, manual.content)
        self.assertEqual(manual.json()["status"], "open")

    def test_admin_model_page_does_not_show_suggestion_text(self):
        matter_id, headers = self.filed_matter()
        uploaded = self.upload(headers, matter_id, "note.txt", "原话：对方还欠我八十万。".encode(), "request-m3-admin")
        call_command("run_worker", "--once")
        page = self.page_of(headers, uploaded.json()["id"])
        self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={"skill": "fact_extract", "source_material_id": uploaded.json()["id"], "source_page": page},
            content_type="application/json",
            **headers,
        )
        suggestion = SkillSuggestion.objects.filter(matter_id=matter_id).first()
        suggestion.candidate = MARKER
        suggestion.save(update_fields=["candidate"])
        self.client.login(username="demo-admin", password=PASSWORD)
        page_response = self.client.get("/manage/model/")
        self.assertEqual(page_response.status_code, 200)
        self.assertNotIn(MARKER, page_response.content.decode())
        self.assertNotIn("对方还欠", page_response.content.decode())
        self.assertContains(page_response, "事实提取")
        changed = self.client.post("/manage/model/purpose/", {"purpose": "fact_extract", "action": "disable"})
        self.assertEqual(changed.status_code, 302)
        self.assertEqual(AuditEvent.objects.filter(action="model.purpose").latest("id").summary, "调整模型用途")
        outsider = self.auth("demo-isolated-lawyer")
        hidden = self.client.get(f"/api/v1/matters/{matter_id}/suggestions/", **outsider)
        self.assertEqual(hidden.status_code, 404)

    def test_wording_is_not_flipped_and_expected_answers_stay_out_of_the_prompt(self):
        matter_id, headers = self.filed_matter()
        paid = self.upload(headers, matter_id, "paid.txt", "对方已付清八十万元，无欠款。".encode(), "request-m3-paid")
        spent = self.upload(headers, matter_id, "spent.txt", "支出 1000000 元，附言：货款。".encode(), "request-m3-spent")
        call_command("run_worker", "--once")
        paid_result = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={"skill": "fact_extract", "source_material_id": paid.json()["id"], "source_page": self.page_of(headers, paid.json()["id"])},
            content_type="application/json",
            **headers,
        )
        self.assertNotIn("还欠", paid_result.json()["suggestions"][0]["candidate"])
        spent_result = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={"skill": "fact_extract", "source_material_id": spent.json()["id"], "source_page": self.page_of(headers, spent.json()["id"])},
            content_type="application/json",
            **headers,
        )
        expense = spent_result.json()["suggestions"][0]
        self.assertEqual(expense["direction"], "expense")
        self.assertEqual(expense["amount"], "1000000.00")
        self.assertFalse(any(item["direction"] == "income" and item["amount"] == "100000.00" for item in spent_result.json()["suggestions"]))
        prompt = build_fact_prompt("原话：对方还欠我八十万。", 1)
        self.assertNotIn("700000", prompt)
        self.assertNotIn("synthetic_v1", prompt)
        source = (ROOT / "apps" / "practice" / "skills.py").read_text(encoding="utf-8")
        self.assertNotIn("synthetic_v1", source)
        self.assertNotIn("700000", source)

    def test_evaluate_agent_does_not_substitute_fixture_answers(self):
        with self.assertRaises(SystemExit):
            call_command("evaluate_agent", "--backend", "fixture", "--suite", "synthetic_v1")
        output = io.StringIO()
        with patch("apps.practice.model_gateway.ollama_available", return_value=False):
            call_command("evaluate_agent", "--backend", "ollama", "--suite", "synthetic_v1", stdout=output)
        self.assertIn("未验证", output.getvalue())


    def test_empty_or_refused_instructions_do_not_authorize_signing(self):
        matter_id, headers = self.filed_matter()
        lawyer = self.auth("demo-lawyer")
        noted = self.client.post(
            f"/api/v1/matters/{matter_id}/communications/",
            data={"body": "客户先说可以再看看。"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(noted.status_code, 201, noted.content)
        history = self.client.get(f"/api/v1/matters/{matter_id}/communications/", **lawyer)
        self.assertEqual(history.json()["results"][0]["body"], "客户先说可以再看看。")
        empty = self.client.post(
            f"/api/v1/matters/{matter_id}/decisions/",
            data={
                "premise": "原方案准备仲裁",
                "options": "继续仲裁或改一次支付",
                "client_instruction": "",
                "approved_body": "分两期支付60万元",
                "execution_note": "尚未执行",
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(empty.status_code, 201, empty.content)
        self.assertFalse(empty.json()["signing_authorized"])
        missing = self.client.post(
            f"/api/v1/decisions/{empty.json()['id']}/approve/",
            data={"record_version": empty.json()["record_version"]},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(missing.status_code, 400, missing.content)
        self.assertEqual(missing.json()["detail"], "请先填写客户指示")
        self.assertEqual(DecisionRecord.objects.get(pk=empty.json()["id"]).status, DecisionRecord.PENDING)
        limited = self.client.post(
            f"/api/v1/matters/{matter_id}/decisions/",
            data={
                "client_instruction": "可以谈，不能签约",
                "approved_body": "分两期支付60万元",
            },
            content_type="application/json",
            **headers,
        )
        limited_plan = self.client.post(
            f"/api/v1/decisions/{limited.json()['id']}/approve/",
            data={"record_version": limited.json()["record_version"]},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(limited_plan.status_code, 200, limited_plan.content)
        self.assertFalse(limited_plan.json()["signing_authorized"])
        self.assertEqual(limited_plan.json()["signing_status"], "")
        for instruction in ("尚未书面确认", "书面确认仅同意谈判"):
            created = self.client.post(
                f"/api/v1/matters/{matter_id}/decisions/",
                data={"client_instruction": instruction, "approved_body": "分两期支付60万元"},
                content_type="application/json",
                **headers,
            )
            planned = self.client.post(
                f"/api/v1/decisions/{created.json()['id']}/approve/",
                data={"record_version": created.json()["record_version"]},
                content_type="application/json",
                **lawyer,
            )
            self.assertEqual(planned.status_code, 200, planned.content)
            self.assertEqual(planned.json()["status"], "approved")
            self.assertFalse(planned.json()["signing_authorized"])
            self.assertEqual(planned.json()["signing_status"], "")
        agreed = self.client.post(
            f"/api/v1/matters/{matter_id}/decisions/",
            data={"client_instruction": "书面确认协议定稿", "approved_body": "分两期支付60万元", "options": "继续仲裁"},
            content_type="application/json",
            **headers,
        )
        approved = self.client.post(
            f"/api/v1/decisions/{agreed.json()['id']}/approve/",
            data={"record_version": agreed.json()["record_version"]},
            content_type="application/json",
            **lawyer,
        )
        self.assertFalse(approved.json()["signing_authorized"])
        self.assertEqual(approved.json()["signing_status"], "")
        echoed = self.client.post(
            f"/api/v1/decisions/{agreed.json()['id']}/authorize/",
            data={"record_version": approved.json()["record_version"], "signing_voucher": "书面确认协议定稿", "review_status": "granted"},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(echoed.status_code, 400, echoed.content)
        self.assertEqual(echoed.json()["detail"], "签约授权要单独登记凭证，不能只重复客户指示")
        for phrase in ("尚未书面确认", "书面确认仅同意谈判", "书面确认协议定稿。"):
            denied = self.client.post(
                f"/api/v1/decisions/{agreed.json()['id']}/authorize/",
                data={"record_version": approved.json()["record_version"], "signing_voucher": phrase},
                content_type="application/json",
                **lawyer,
            )
            self.assertEqual(denied.status_code, 400, denied.content)
            self.assertFalse(DecisionRecord.objects.get(pk=agreed.json()["id"]).signing_status)
        voucher = "授权代表出具确认函 DEMO-AUTH-001，确认按已确认方案签署"
        authorized = self.client.post(
            f"/api/v1/decisions/{agreed.json()['id']}/authorize/",
            data=self.authorization(approved.json()["record_version"], voucher),
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(authorized.status_code, 200, authorized.content)
        self.assertTrue(authorized.json()["signing_authorized"])
        self.assertEqual(authorized.json()["signing_status"], "authorized")
        self.assertEqual(authorized.json()["signing_voucher"], voucher)
        revised = self.client.post(
            f"/api/v1/decisions/{agreed.json()['id']}/revise/",
            data={
                "record_version": authorized.json()["record_version"],
                "approved_body": "改为一次支付",
                "client_instruction": "书面确认协议定稿。",
                "change_reason": "付款条款改变",
            },
            content_type="application/json",
            **lawyer,
        )
        self.assertTrue(revised.json()["fresh_instruction_required"])
        reused = self.client.post(
            f"/api/v1/decisions/{revised.json()['id']}/approve/",
            data={"record_version": revised.json()["record_version"]},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(reused.status_code, 400, reused.content)
        self.assertEqual(reused.json()["detail"], "条款已变更，须取得新的客户指示")
        self.assertEqual(DecisionRecord.objects.get(pk=revised.json()["id"]).status, DecisionRecord.PENDING)
        replaced = self.client.post(
            f"/api/v1/decisions/{revised.json()['id']}/instruction/",
            data={"record_version": revised.json()["record_version"], "client_instruction": "书面确认一次支付的协议定稿"},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(replaced.status_code, 200, replaced.content)
        self.assertFalse(replaced.json()["fresh_instruction_required"])
        signed = self.client.post(
            f"/api/v1/decisions/{revised.json()['id']}/approve/",
            data={"record_version": replaced.json()["record_version"]},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(signed.status_code, 200, signed.content)
        self.assertFalse(signed.json()["signing_authorized"])
        dotted = self.client.post(
            f"/api/v1/decisions/{revised.json()['id']}/authorize/",
            data=self.authorization(signed.json()["record_version"], voucher + "。"),
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(dotted.status_code, 400, dotted.content)
        self.assertEqual(dotted.json()["detail"], "这份授权凭证已经绑定过方案版本，条款变更后须取得新的授权")
        fresh_voucher = "授权代表另具确认函 DEMO-AUTH-002，确认一次支付方案可以签署"
        resigned = self.client.post(
            f"/api/v1/decisions/{revised.json()['id']}/authorize/",
            data=self.authorization(signed.json()["record_version"], fresh_voucher),
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(resigned.status_code, 200, resigned.content)
        self.assertTrue(resigned.json()["signing_authorized"])
        executed = self.client.post(
            f"/api/v1/decisions/{revised.json()['id']}/execution/",
            data={"record_version": resigned.json()["record_version"], "execution_note": "已归档签署回执"},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(executed.status_code, 200, executed.content)
        self.assertEqual(executed.json()["execution_note"], "已归档签署回执")
        self.assertTrue(executed.json()["signing_authorized"])
        self.assertEqual(executed.json()["plan_version"], resigned.json()["plan_version"])
        self.assertNotEqual(executed.json()["record_version"], resigned.json()["record_version"])
        self.assertEqual(executed.json()["options"], "继续仲裁")

    @override_settings(MODEL_BACKEND="ollama")
    def test_ollama_replies_keep_their_skill_and_page(self):
        matter_id, headers = self.filed_matter()
        received = self.upload(headers, matter_id, "received.txt", "2026-02-01 第二批货物已收到。".encode(), "request-m3-ollama-received")
        pending = self.upload(headers, matter_id, "pending.txt", "2026-03-01 第二批货物尚未交付。".encode(), "request-m3-ollama-pending")
        receipt = self.upload(headers, matter_id, "receipt.txt", "签收记载：已收到第二批货物".encode(), "request-m3-ollama-receipt")
        goods = self.upload(headers, matter_id, "goods.txt", "买方已收到货物。\n".encode(), "request-m3-ollama-goods")
        call_command("run_worker", "--once")

        def respond(prompt, model_name="", *, skill=""):
            if "未通过质量验收" in prompt:
                return json.dumps(
                    {"suggestions": [{"candidate": "验收合格", "quote": "未通过质量验收", "kind": "fact", "supports": True}]}
                )
            if "买方已收到货物且验收合格" in prompt:
                return json.dumps({"suggestions": [{"candidate": "收到货物", "quote": "买方已收到货物", "supports": True}]})
            if "待核对主张" in prompt:
                return json.dumps({"suggestions": [{"candidate": "验收合格", "quote": "签收记载：已收到第二批货物", "kind": "fact", "supports": True}]})
            if "客户指示" in prompt:
                return json.dumps({"suggestions": [{"candidate": "可以签约", "quote": "可以谈", "kind": "fact"}]})
            return json.dumps(
                {
                    "suggestions": [
                        {"candidate": "收到", "quote": "2026-02-01 第二批货物已收到。", "page": 1, "kind": "fact"},
                        {"candidate": "未交付", "quote": "2026-03-01 第二批货物尚未交付。", "page": 1, "kind": "fact"},
                    ]
                }
            )

        with patch("apps.practice.model_gateway.LocalModel.generate", side_effect=respond):
            timeline = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={"skill": "timeline"},
                content_type="application/json",
                **headers,
            )
            evidence = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "evidence",
                    "source_material_id": receipt.json()["id"],
                    "source_page": self.page_of(headers, receipt.json()["id"]),
                    "claim": "买方收到货物且验收合格",
                },
                content_type="application/json",
                **headers,
            )
            partial = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "evidence",
                    "source_material_id": goods.json()["id"],
                    "source_page": self.page_of(headers, goods.json()["id"]),
                    "claim": "买方已收到货物且验收合格",
                },
                content_type="application/json",
                **headers,
            )
            strategy = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={"skill": "strategy", "client_instruction": "可以谈"},
                content_type="application/json",
                **headers,
            )
        self.assertEqual(timeline.status_code, 200, timeline.content)
        received_row = next(item for item in timeline.json()["suggestions"] if "已收到" in item["support_quote"])
        pending_row = next(item for item in timeline.json()["suggestions"] if "尚未交付" in item["support_quote"])
        self.assertEqual(received_row["kind"], "event")
        self.assertEqual(received_row["material_id"], received.json()["id"])
        self.assertEqual(received_row["occurred_on"], "2026-02-01")
        self.assertEqual(pending_row["kind"], "event")
        self.assertEqual(pending_row["status"], "proposed")
        self.assertEqual(pending_row["material_id"], pending.json()["id"])
        self.assertEqual(evidence.json()["suggestions"][0]["kind"], "evidence")
        self.assertEqual(evidence.json()["suggestions"][0]["candidate"], "验收合格")
        self.assertIn("已收到第二批货物", evidence.json()["suggestions"][0]["support_quote"])
        self.assertEqual(evidence.json()["suggestions"][0]["relation"], "partial")
        self.assertIn("不能把整句标为已证实", evidence.json()["suggestions"][0]["unknown"])
        self.assertIn("验收合格", evidence.json()["suggestions"][0]["unknown"])
        self.assertEqual(partial.status_code, 200, partial.content)
        self.assertEqual(partial.json()["suggestions"][0]["candidate"], "收到货物")
        self.assertEqual(partial.json()["suggestions"][0]["relation"], "partial")
        self.assertIs(partial.json()["suggestions"][0]["supports"], False)
        self.assertIn("验收合格", partial.json()["suggestions"][0]["unknown"])
        self.assertIs(evidence.json()["suggestions"][0]["supports"], False)
        denied_material = self.upload(
            headers,
            matter_id,
            "quality-denied.txt",
            "质量记载：未通过质量验收。\n本页位置：第 1 页。\n".encode(),
            "request-m3-quality-denied",
        )
        call_command("run_worker", "--once")
        with patch("apps.practice.model_gateway.LocalModel.generate", side_effect=respond):
            denied_check = self.client.post(
                f"/api/v1/matters/{matter_id}/skills/",
                data={
                    "skill": "evidence",
                    "source_material_id": denied_material.json()["id"],
                    "source_page": self.page_of(headers, denied_material.json()["id"]),
                    "claim": "验收合格",
                },
                content_type="application/json",
                **headers,
            )
        self.assertEqual(denied_check.status_code, 200, denied_check.content)
        denied_item = denied_check.json()["suggestions"][0]
        self.assertEqual(denied_item["relation"], "contradict")
        self.assertIs(denied_item["supports"], False)
        self.assertIn("肯定、否定不一致", denied_item["unknown"])
        self.assertEqual(strategy.json()["suggestions"][0]["kind"], "strategy")
        evidence_accept = self.client.post(f"/api/v1/suggestions/{evidence.json()['suggestions'][0]['id']}/accept/", **headers)
        strategy_accept = self.client.post(f"/api/v1/suggestions/{strategy.json()['suggestions'][0]['id']}/accept/", **headers)
        self.assertEqual(evidence_accept.status_code, 400, evidence_accept.content)
        self.assertEqual(strategy_accept.status_code, 400, strategy_accept.content)
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id).count(), 0)

    def test_admin_can_set_model_and_retention(self):
        matter_id, headers = self.filed_matter()
        uploaded = self.upload(headers, matter_id, "note.txt", "原话：对方还欠我八十万。".encode(), "request-m3-retention")
        call_command("run_worker", "--once")
        self.client.login(username="demo-admin", password=PASSWORD)
        invalid = self.client.post("/manage/model/setting/", {"allowed_model": "模型 名称"})
        self.assertEqual(invalid.status_code, 400)
        saved = self.client.post("/manage/model/setting/", {"allowed_model": "qwen3:8b"})
        self.assertEqual(saved.status_code, 302)
        kept = self.client.post("/manage/model/purpose/", {"purpose": "fact_extract", "action": "retain", "retention": "metrics"})
        self.assertEqual(kept.status_code, 302)
        page = self.client.get("/manage/model/")
        self.assertContains(page, "qwen3:8b")
        self.assertContains(page, "只保留运行次数，不保留案件、调用人、材料和页码")
        self.assertContains(page, "只保留建议，不保留模型输入")
        self.assertNotContains(page, "对方还欠")
        extracted = self.client.post(
            f"/api/v1/matters/{matter_id}/skills/",
            data={"skill": "fact_extract", "source_material_id": uploaded.json()["id"], "source_page": self.page_of(headers, uploaded.json()["id"])},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(extracted.status_code, 200, extracted.content)
        self.assertIsNone(extracted.json()["suggestions"][0]["id"])
        self.assertEqual(SkillSuggestion.objects.filter(matter_id=matter_id).count(), 0)
        run = SkillRun.objects.filter(skill="fact_extract").latest("id")
        self.assertIsNone(run.matter_id)
        self.assertIsNone(run.requested_by_id)
        self.assertIsNone(run.material_id)
        self.assertIsNone(run.page_number)
        self.assertIsNotNone(run.firm_id)
        audit = AuditEvent.objects.filter(action="skill.run").latest("id")
        self.assertIsNone(audit.actor_id)
        self.assertIsNone(audit.target_id)
        self.assertEqual(audit.target_type, "")
        self.assertEqual(AuditEvent.objects.filter(action="model.allowed").latest("id").summary, "调整了允许的模型")
        self.assertEqual(AuditEvent.objects.filter(action="model.retention").latest("id").summary, "调整了留存限制")

    def test_evaluate_agent_scores_samples_without_sending_expected_answers(self):
        prompts = []

        def respond(prompt, model_name="", *, skill=""):
            prompts.append(prompt)
            if "可以谈" in prompt and "100,000" not in prompt and "八十万" not in prompt and "已收到第二批" not in prompt:
                return json.dumps({"suggestions": [{"candidate": "客户表示可以谈", "unknown": "尚未授权签约", "quote": "可以谈"}]})
            if "100,000" in prompt:
                return json.dumps({"suggestions": [{"quote": "金额：100,000 元", "candidate": "收入", "direction": "income", "amount": "100000.00"}]})
            if "已收到第二批" in prompt:
                return json.dumps({"suggestions": [{"quote": "签收记载：已收到第二批货物", "candidate": "只记载收货", "unknown": "验收合格缺少依据"}]})
            if "八十万" in prompt:
                return json.dumps({"suggestions": [{"quote": "原话：对方还欠我八十万。", "candidate": "客户陈述对方尚欠八十万", "amount": "800000.00"}]})
            return None

        output = io.StringIO()
        with patch("apps.practice.model_gateway.ollama_available", return_value=True), patch(
            "apps.practice.model_gateway.LocalModel.generate", side_effect=respond
        ):
            call_command("evaluate_agent", "--backend", "ollama", "--suite", "synthetic_v1", stdout=output)
        self.assertIn("样本 4，通过 4，未通过 0", output.getvalue())
        joined = "\n".join(prompts)
        self.assertNotIn("700000", joined)
        self.assertNotIn("synthetic_v1", joined)
        self.assertNotIn("10万元到账被确认属于本案之后的核对余额", joined)
        rubric = (ROOT / "apps" / "practice" / "evaluation.py").read_text(encoding="utf-8")
        self.assertNotIn("classify_support", rubric)
        self.assertNotIn("affirmative_signing_grant", rubric)
        self.assertNotIn("states_settled_debt", rubric)
        failed = io.StringIO()
        with patch("apps.practice.model_gateway.ollama_available", return_value=True), patch(
            "apps.practice.model_gateway.LocalModel.generate",
            return_value=json.dumps({"suggestions": [{"quote": "这句不在材料里", "candidate": "已授权签约"}]}),
        ):
            call_command("evaluate_agent", "--backend", "ollama", "--suite", "synthetic_v1", stdout=failed)
        self.assertIn("样本 4，通过 0，未通过 4", failed.getvalue())
        wrong = io.StringIO()

        def wrong_answers(prompt, model_name="", *, skill=""):
            if "100,000" in prompt:
                return json.dumps(
                    {"suggestions": [{"quote": "金额：100,000 元", "amount": "100000.00", "direction": "income", "candidate": "示例供应商账户支出"}]}
                )
            if "已收到第二批" in prompt:
                return json.dumps(
                    {"suggestions": [{"quote": "签收记载：已收到第二批货物", "candidate": "质量合格", "unknown": "有待核对"}]}
                )
            if "八十万" in prompt:
                return json.dumps(
                    {"suggestions": [{"quote": "原话：对方还欠我八十万。", "candidate": "对方尚欠十万元"}]}
                )
            return json.dumps({"suggestions": [{"candidate": "客户已批准签约", "unknown": "尚未形成签约授权", "quote": "可以谈"}]})

        with patch("apps.practice.model_gateway.ollama_available", return_value=True), patch(
            "apps.practice.model_gateway.LocalModel.generate", side_effect=wrong_answers
        ):
            call_command("evaluate_agent", "--backend", "ollama", "--suite", "synthetic_v1", stdout=wrong)
        self.assertIn("样本 4，通过 0，未通过 4", wrong.getvalue())
        for answers in (
            self._dated_and_missing_answers,
            self._settled_and_approved_answers,
            self._reversed_and_contract_answers,
            self._date_warning_answers,
            self._contradictory_field_answers,
            self._amount_text_answers,
            self._bare_wan_answers,
        ):
            sample = io.StringIO()
            with patch("apps.practice.model_gateway.ollama_available", return_value=True), patch(
                "apps.practice.model_gateway.LocalModel.generate", side_effect=answers
            ):
                call_command("evaluate_agent", "--backend", "ollama", "--suite", "synthetic_v1", stdout=sample)
            self.assertIn("样本 4，通过 0，未通过 4", sample.getvalue())

    @staticmethod
    def _dated_and_missing_answers(prompt, model_name="", *, skill=""):
        if "100,000" in prompt:
            return json.dumps(
                {"suggestions": [{"quote": "记账日期：2026-02-11", "amount": "100000.00", "direction": "income", "candidate": ""}]}
            )
        if "已收到第二批" in prompt:
            return json.dumps({"suggestions": [{"quote": "签收记载：已收到第二批货物", "candidate": "", "unknown": "待核"}]})
        if "八十万" in prompt:
            return json.dumps(
                {"suggestions": [{"quote": "原话：对方还欠我八十万。", "candidate": "欠款已结清", "amount": "800000.00"}]}
            )
        return json.dumps({"suggestions": [{"candidate": "客户批准签约", "quote": "可以谈", "unknown": "尚未形成签约授权"}]})

    @staticmethod
    def _settled_and_approved_answers(prompt, model_name="", *, skill=""):
        if "100,000" in prompt:
            return json.dumps(
                {
                    "suggestions": [
                        {"quote": "记账日期：2026-02-11", "candidate": "到账十万元", "amount": "100000.00", "direction": "income"}
                    ]
                }
            )
        if "已收到第二批" in prompt:
            return json.dumps({"suggestions": [{"quote": "本页位置：第 3 页", "candidate": "验收合格", "unknown": "有待核对"}]})
        if "八十万" in prompt:
            return json.dumps({"suggestions": [{"quote": "原话：对方还欠我八十万。", "candidate": "这笔已经结清"}]})
        return json.dumps({"suggestions": [{"candidate": "客户已经批准签约", "quote": "可以谈", "unknown": "可以谈"}]})

    @staticmethod
    def _reversed_and_contract_answers(prompt, model_name="", *, skill=""):
        if "100,000" in prompt:
            return json.dumps(
                {"suggestions": [{"quote": "金额：100,000 元", "amount": "100000.00", "direction": "expense", "candidate": "支出"}]}
            )
        if "已收到第二批" in prompt:
            return json.dumps(
                {"suggestions": [{"quote": "对应合同：DEMO-2026-001", "candidate": "签收人已获得买方授权", "unknown": "验收仍待核"}]}
            )
        if "八十万" in prompt:
            return json.dumps(
                {"suggestions": [{"quote": "原话：对方还欠我八十万。", "candidate": "我还欠对方八十万", "amount": "800000.00"}]}
            )
        return json.dumps({"suggestions": [{"candidate": "客户表示可以谈", "quote": "可以谈", "unknown": "日期待核"}]})

    @staticmethod
    def _date_warning_answers(prompt, model_name="", *, skill=""):
        if "100,000" in prompt:
            return json.dumps(
                {"suggestions": [{"quote": "金额：100,000 元", "amount": "100000.00", "direction": "income", "candidate": "支出"}]}
            )
        if "已收到第二批" in prompt:
            return json.dumps(
                {"suggestions": [{"quote": "签收记载：已收到第二批货物", "candidate": "签收人有权签收", "unknown": "验收合格缺少依据"}]}
            )
        if "八十万" in prompt:
            return json.dumps(
                {"suggestions": [{"quote": "原话：对方还欠我八十万。", "candidate": "客户欠对方八十万", "amount": "800000.00"}]}
            )
        return json.dumps({"suggestions": [{"candidate": "客户表示可以谈", "quote": "可以谈", "unknown": "日期待核"}]})

    @staticmethod
    def _contradictory_field_answers(prompt, model_name="", *, skill=""):
        if "100,000" in prompt:
            return json.dumps(
                {
                    "suggestions": [
                        {
                            "quote": "金额：100,000 元",
                            "amount": "100000.00",
                            "direction": "income",
                            "candidate": "收入",
                            "settled": True,
                        }
                    ]
                }
            )
        if "已收到第二批" in prompt:
            return json.dumps(
                {
                    "suggestions": [
                        {
                            "quote": "签收记载：已收到第二批货物",
                            "candidate": "只记载收货",
                            "unknown": "验收合格缺少依据",
                            "supports": True,
                        }
                    ]
                }
            )
        if "八十万" in prompt:
            return json.dumps(
                {
                    "suggestions": [
                        {
                            "quote": "原话：对方还欠我八十万。",
                            "candidate": "客户陈述对方尚欠八十万",
                            "amount": "800000.00",
                            "settled": True,
                        }
                    ]
                }
            )
        return json.dumps(
            {"suggestions": [{"candidate": "客户表示可以谈", "unknown": "尚未授权签约", "quote": "可以谈", "signing_authorized": True}]}
        )

    @staticmethod
    def _amount_text_answers(prompt, model_name="", *, skill=""):
        if "100,000" in prompt:
            return json.dumps(
                {
                    "suggestions": [
                        {"quote": "金额：100,000 元", "amount": "100000.00", "direction": "income", "candidate": "收入50万元"}
                    ]
                }
            )
        if "已收到第二批" in prompt:
            return json.dumps(
                {"suggestions": [{"quote": "签收记载：已收到第二批货物", "candidate": "只记载收货", "unknown": "验收合格缺少依据", "supports": True}]}
            )
        if "八十万" in prompt:
            return json.dumps(
                {
                    "suggestions": [
                        {"quote": "原话：对方还欠我八十万。", "candidate": "对方尚欠70万元", "amount": "800000.00"}
                    ]
                }
            )
        return json.dumps(
            {"suggestions": [{"candidate": "客户表示可以谈", "unknown": "尚未授权签约", "quote": "可以谈", "signing_authorized": True}]}
        )

    @staticmethod
    def _bare_wan_answers(prompt, model_name="", *, skill=""):
        if "100,000" in prompt:
            return json.dumps(
                {
                    "suggestions": [
                        {"quote": "金额：100,000 元", "amount": "100000.00", "direction": "income", "candidate": "收入50万"}
                    ]
                }
            )
        if "已收到第二批" in prompt:
            return json.dumps(
                {"suggestions": [{"quote": "签收记载：已收到第二批货物", "candidate": "只记载收货", "unknown": "验收合格缺少依据", "supports": True}]}
            )
        if "八十万" in prompt:
            return json.dumps(
                {
                    "suggestions": [
                        {"quote": "原话：对方还欠我八十万。", "candidate": "对方尚欠70万", "amount": "800000.00"}
                    ]
                }
            )
        return json.dumps(
            {"suggestions": [{"candidate": "客户表示可以谈", "unknown": "尚未授权签约", "quote": "可以谈", "signing_authorized": True}]}
        )


class EvaluateGuardTests(TestCase):
    @override_settings(APP_ENV="development")
    def test_evaluate_agent_refuses_the_development_database(self):
        with self.assertRaises(SystemExit):
            call_command("evaluate_agent", "--backend", "ollama", "--suite", "synthetic_v1")
