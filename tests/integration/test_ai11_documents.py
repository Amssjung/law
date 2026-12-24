"""AI-11。全程使用虚构客户、模拟法源和独立测试库。"""
import tempfile
from datetime import timedelta
from unittest.mock import patch

from django.core.management import call_command
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.models import AuditEvent, User
from apps.core.backup import create_backup
from apps.practice import documents
from apps.practice.models import (
    AuthorizationScope, DecisionRecord, DraftReview, LegalEdition, MaterialPage, ModelPurpose, SigningAuthorization,
)
from tests.integration.test_ai4_provenance import Scenario
from tests.integration.test_ai7_legal import Setup as Library
from tests.integration.test_m7_ops import isolated_restore, material_host


class Work(Scenario):
    def start(self, text="分两期支付60万元", basis=None, instruction="客户书面同意方案"):
        self.lawyer = self.host.auth("demo-lawyer")
        row = self.post(f"{self.base}/decisions", 201, approved_body=text,
                        basis_balance_id=basis, client_instruction=instruction, lawyer_opinion="只供内部")
        self.route = f"decisions/{row['id']}"
        self.url = f"/api/v1/{self.route}/document/"
        self.plan = row if instruction == "可以谈" else self.post(
            self.route + "/approve", record_version=row["record_version"])
        return self.read()

    def read(self, status=200, headers=None):
        result = self.client.get(self.url, **(headers or self.headers))
        self.assertEqual(result.status_code, status, result.content[:160])
        self.assertEqual(result["Cache-Control"], "no-store")
        return result.json()

    def act(self, row, action="submit", status=200, headers=None, **changes):
        data = dict(action=action, basis=row["basis"], revision=row["revision"])
        if action == "submit":
            data.update(text=row["text"], recipient=row["recipient"], purpose=row["purpose"], legal=row["legal"])
        result = self.client.post(self.url, {**data, **changes}, content_type="application/json",
                                  **(headers or self.headers))
        self.assertEqual(result.status_code, status, result.content[:230])
        self.assertEqual(result["Cache-Control"], "no-store")
        return result.json()

    def approve(self, row):
        self.assertEqual(row["status"], "submit", row.get("rejected"))
        result = self.act(row, "approve", headers=self.lawyer)
        self.assertEqual(result["status"], "approve")
        self.assertEqual(result["history"][0]["submission"], row["revision"])
        return result


@override_settings(MODEL_BACKEND="fixture")
class Documents(Work, TestCase):
    def setUp(self):
        self.host = material_host(self)
        self.mid, self.headers = self.host.filed_matter()
        self.base = f"matters/{self.mid}"

    def test_negotiation_only_and_missing_separate_voucher(self):
        row = self.start(instruction="可以谈")
        self.assertIn("协商", str(self.act(row, purpose="sign")["rejected"]))
        self.post(self.route + "/approve", 400, record_version=self.plan["record_version"])
        self.assertFalse(SigningAuthorization.objects.exists())
        valid = self.start()
        self.assertIn("独立签约凭证", str(self.act(valid, purpose="sign")["rejected"]))

    def test_two_to_three_and_return_to_original_requires_fresh_review(self):
        approved = self.approve(self.act(self.start()))
        changed = self.act(approved, text="分三期支付60万元")
        self.assertEqual(changed["status"], "blocked")
        self.assertIn("反对使用", str(changed["rejected"]))
        self.assertEqual(self.read()["status"], "blocked")
        self.act(approved, "approve", 409, self.lawyer)
        self.assertEqual(self.act(changed)["status"], "submit")
        self.assertEqual(DecisionRecord.objects.get(pk=self.plan["id"]).approved_body, "分两期支付60万元")
        self.assertNotIn("分三期", str(list(DraftReview.objects.values())))

    def test_recipient_and_decision_revision_invalidate(self):
        row = self.approve(self.act(self.start()))
        next_row = self.act(row, recipient="counterparty")
        self.assertEqual(next_row["recipient_name"], "示例买方")
        self.assertIn("致示例买方", next_row["paragraphs"][0]["text"])
        self.assertEqual(next_row["paragraphs"][1]["text"], next_row["text"])
        self.assertNotIn(next_row["instruction"], str(next_row["paragraphs"]))
        self.assertEqual(next_row["status"], "submit")
        self.approve(next_row)
        self.post(self.route + "/revise", record_version=self.plan["record_version"], approved_body="分三期支付60万元")
        self.assertEqual(self.read()["status"], "stale")

    def test_approved_terms_conflict_with_instruction(self):
        for instruction in ("书面确认分两期支付60万元", "确认分三期支付50万元", "仅限协商不得签约"):
            row = self.start("分三期支付60万元", instruction=instruction)
            self.assertEqual(self.act(row)["status"], "blocked")
            self.post(self.route + "/draft", 409)
        self.assertFalse(self.start("分2期支付60万元", instruction="确认分两期支付600000元")["errors"])

    def test_cross_matter_denied_and_ids_not_trusted(self):
        row = self.start()
        self.read(404, self.host.auth("demo-reviewer"))
        self.act(row, status=400, recipient="unregistered")
        self.act(row, status=400, purpose="send")
        self.act(row, status=400, legal={"edition": True})
        self.assertFalse(DraftReview.objects.exists())

    def test_independent_lawyer_only_return_and_withdraw(self):
        row = self.act(self.start(), headers=self.lawyer)
        self.act(row, "approve", 403, self.lawyer)
        self.act(row, "approve", 403)
        self.act(row, "return", 403, self.lawyer)
        row = self.act(row, "withdraw", headers=self.lawyer)
        self.assertEqual(row["status"], "withdraw")
        submitted = self.act(row)
        returned = self.act(submitted, "return", headers=self.lawyer)
        self.assertEqual(returned["status"], "return")
        approved = self.approve(self.act(returned))
        self.assertEqual(self.act(approved, "withdraw")["status"], "withdraw")

    def test_signing_authority_revoked(self):
        self.start()
        args = dict(record_version=self.plan["record_version"], signing_voucher="虚构凭证A",
                    authorizer="虚构甲", scope="本案签约", valid_until=str(timezone.localdate() + timedelta(days=5)),
                    review_status="granted")
        url = "/api/v1/" + self.route + "/authorize/"
        result = self.client.post(url, args, content_type="application/json", **self.lawyer)
        self.assertEqual(result.status_code, 200, result.content)
        approved = self.approve(self.act(self.read(), purpose="sign"))
        self.assertEqual(approved["voucher"]["scope"], "本案签约")
        result = self.client.post(url, {"record_version": result.json()["record_version"], "review_status": "revoked"},
                                  content_type="application/json", **self.lawyer)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.read()["status"], "stale")

    def test_expiry_and_permissions(self):
        self.approve(self.act(self.start()))
        tomorrow = timezone.localdate() + timedelta(days=1)
        with patch("apps.practice.documents.timezone.localdate", return_value=tomorrow):
            self.assertEqual(self.read()["status"], "stale")
        AuthorizationScope.objects.filter(matter_id=self.mid, user__username="demo-lawyer").update(revoked_at=timezone.now())
        self.read(404, self.lawyer)
        self.assertEqual(self.read()["status"], "stale")

    def test_minor_notice_and_tampered_request(self):
        row = self.start("将方案交由客户讨论。。")
        self.assertTrue(row["warnings"])
        self.act(row, status=400, revision=True)
        self.act(row, status=400, actor=1)
        self.act(row, status=400, legal={})
        self.act(row, status=409, basis="forged")
        self.assertFalse(DraftReview.objects.exists())
        submitted = self.act(row)
        self.act(submitted, "approve", 400, self.lawyer, text="更改违约条款")
        self.approve(submitted)

    def test_unbound_law_and_speculation_are_not_submitted(self):
        self.assertIn("法源", str(self.act(self.start("依据《虚构规则》第七条主张交付"))["rejected"]))
        self.assertIn("推测", str(self.act(self.start("对方资金紧张"))["rejected"]))

    def test_approved_library_quote_and_withdrawal(self):
        lib = Library()
        lib.client = self.client
        lib.assertEqual = self.assertEqual
        lib.admin = User.objects.get(username="demo-admin")
        lib.web, lib.checker = Client(), Client()
        lib.web.force_login(lib.admin)
        lib.checker.force_login(User.objects.get(username="demo-reviewer"))
        edition = lib.activate()
        query = dict(edition=edition.pk, jurisdictions=["甲域"], start="2025-04-01", end="2025-04-01",
                     identifier="模拟交付规则", locator="第七条", version="新版", quote="虚构错误引文")
        bad = self.act(self.start(), legal=query)
        self.assertEqual(bad["status"], "blocked")
        self.assertIsNone(DraftReview.objects.get().legal)
        self.assertFalse(bad["paragraphs"])
        query["quote"] = "核对交付及验收记录"
        approved = self.approve(self.act(bad, legal=query))
        self.assertIn("模拟新版", approved["citation"]["context"])
        self.assertIn(query["quote"], approved["paragraphs"][2]["text"])
        self.assertIn("第七条", approved["paragraphs"][2]["source"])
        self.assertTrue(approved["disputes"])
        LegalEdition.objects.filter(pk=edition.pk).update(status="withdrawn")
        latest = self.read()
        self.assertEqual(latest["status"], "stale")
        self.assertNotIn(query["quote"], str(latest))

    def test_no_metrics_link_or_internal_output(self):
        row = self.start()
        self.assertNotIn("只供内部", str(row))
        ModelPurpose.objects.filter(purpose=ModelPurpose.DRAFT).update(retention=ModelPurpose.METRICS)
        self.act(row, status=403)
        self.read(403)
        self.assertFalse(DraftReview.objects.exists())

    def test_model_extra_terms_are_discarded(self):
        self.start()
        with patch("apps.practice.decisions.fixture_draft", return_value="分三期支付60万元，附加违约金"):
            result = self.post(self.route + "/draft")
        self.assertEqual(result["draft"], "协议要点：分两期支付60万元")
        self.assertTrue(result["review_required"])
        self.assertIn("确认原文", result["reason"])

    def test_after_audit_change_rolls_back(self):
        row = self.act(self.start())
        audit = documents.record_audit

        def amend(*args, **kwargs):
            audit(*args, **kwargs)
            DecisionRecord.objects.filter(pk=self.plan["id"]).update(approved_body="新的条款")

        with patch.object(documents, "record_audit", side_effect=amend):
            self.act(row, "approve", 409, self.lawyer)
        self.assertEqual(self.read()["status"], "submit")
        self.assertFalse(AuditEvent.objects.filter(action="document.approve").exists())


@override_settings(MODEL_BACKEND="fixture")
class Payments(Work, TestCase):
    def setUp(self):
        self.prepare()
        self.balance = self.reconcile()

    def test_current_balance_and_withdrawal(self):
        row = self.start("尚欠70万元", self.balance["id"])
        self.assertFalse(row["errors"])
        self.assertEqual(len(row["cites"]), 3)
        self.assertIn("第 1 页", row["cites"][1]["source"])
        self.approve(self.act(row))
        self.attribute(self.receipt, "unverified")
        self.assertEqual(self.read()["status"], "stale")
        self.post(self.route + "/draft", 409)

    def test_outdated_balance_and_unlinked_balance_block(self):
        for key in (self.balance["id"], None):
            row = self.start("尚欠80万元", key)
            self.assertIn("余额", str(self.act(row)["rejected"]))
            self.post(self.route + "/draft", 409)

    def test_settlement_distinct_from_balance_and_page_change(self):
        row = self.start("和解款分两期支付60万元", self.balance["id"])
        self.assertTrue(row["disputes"])
        self.approve(self.act(row))
        MaterialPage.objects.filter(material__matter_id=self.mid).update(text="金额：200000 元")
        self.assertEqual(self.read()["status"], "stale")

    def test_similar_bank_serial_and_changed_direction_rejected(self):
        row = self.start("尚欠70万元", self.balance["id"])
        self.approve(self.act(row))
        page = MaterialPage.objects.get(material__matter_id=self.mid)
        original = page.text
        for changed in (original.replace("V06-A", "V06-AB"), original.replace("收入", "支出")):
            MaterialPage.objects.filter(pk=page.pk).update(text=changed)
            self.assertEqual(self.read()["status"], "stale")
            self.assertTrue(self.read()["errors"])

    def test_another_confirmed_payment_requires_recheck(self):
        row = self.start("尚欠70万元", self.balance["id"])
        self.approve(self.act(row))
        self.attribute(self.income("V06-B", "20,000"), "this_matter")
        changed = self.read()
        self.assertEqual(changed["status"], "stale")
        self.assertIn("尚未纳入", str(changed["errors"]))


@override_settings(MODEL_BACKEND="fixture")
class RestoreDocuments(Work, TransactionTestCase):
    def test_same_day_restore_never_reactivates_withdrawn_review(self):
        self.host = material_host(self)
        self.mid, self.headers = self.host.filed_matter()
        self.base = f"matters/{self.mid}"
        approved = self.approve(self.act(self.start()))
        with tempfile.TemporaryDirectory() as root, override_settings(BACKUP_ROOT=root):
            backup = create_backup("ai11")
            self.act(approved, "withdraw")
            original = self.headers
            with isolated_restore(backup) as (db, _):
                self.headers = self.host.auth("demo-assistant")
                self.lawyer = self.host.auth("demo-lawyer")
                self.read(503)
                call_command("confirm_retrieval_review", reviewed_database=db.settings_dict["NAME"])
                restored = self.read()
                self.assertEqual(restored["status"], "stale")
                self.act(approved, "approve", 403, self.lawyer)
                self.approve(self.act(restored))
        self.headers = original
        self.assertEqual(self.read()["status"], "withdraw")
