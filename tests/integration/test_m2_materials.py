import io
import os
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from pypdf import PdfWriter

from apps.accounts.models import AuditEvent, Device
from apps.practice.models import (
    AuthorizationScope,
    Deadline,
    EvidenceLink,
    FactStatement,
    MaterialPage,
    MaterialRecord,
    ParseJob,
    PotentialMatter,
    ReviewEvent,
    WorkTask,
)
from apps.practice.worker import LEASE, _commit_pages, _settle

User = get_user_model()
PASSWORD = "local-test-password"
ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "fixtures" / "synthetic"


class M2MaterialTests(TestCase):
    def setUp(self):
        call_command("seed_demo")
        for user in User.objects.all():
            user.set_password(PASSWORD)
            user.save(update_fields=["password"])
        for user in User.objects.select_related("firm"):
            Device.objects.create(
                firm=user.firm,
                user=user,
                label=user.username,
                device_key=f"device-{user.username}",
            )

    def auth(self, username):
        response = self.client.post(
            "/api/v1/auth/login/",
            data={"username": username, "password": PASSWORD, "device_key": f"device-{username}"},
            content_type="application/json",
            HTTP_X_CLIENT_VERSION="0.1.0",
        )
        self.assertEqual(response.status_code, 200, response.content)
        return {
            "HTTP_AUTHORIZATION": f"Bearer {response.json()['token']}",
            "HTTP_X_CLIENT_VERSION": "0.1.0",
        }

    def filed_matter(self):
        assistant = self.auth("demo-assistant")
        created = self.client.post(
            "/api/v1/matters/",
            data={
                "client_party": "示例客户",
                "counterparty": "示例买方",
                "related_parties": "",
                "matter_type": "货款争议",
                "urgent_date": timezone.localdate().isoformat(),
            },
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(created.status_code, 201, created.content)
        matter_id = created.json()["id"]
        review = ReviewEvent.objects.get(matter_id=matter_id, kind=ReviewEvent.CONFLICT)
        cleared = self.client.post(
            f"/api/v1/reviews/{review.id}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **self.auth("demo-reviewer"),
        )
        self.assertEqual(cleared.status_code, 200, cleared.content)
        interviewed = self.client.post(
            f"/api/v1/matters/{matter_id}/interview/",
            data={"notes": "只谈这一笔货款。"},
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(interviewed.status_code, 200, interviewed.content)
        engaged = self.client.post(
            f"/api/v1/matters/{matter_id}/engagement/",
            data={
                "scope": "货款争议",
                "instruction_authority": "客户本人",
                "authorization_basis": "书面委托",
            },
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(engaged.status_code, 200, engaged.content)
        lawyer = User.objects.get(username="demo-lawyer")
        submitted = self.client.post(
            f"/api/v1/matters/{matter_id}/file/",
            data={"responsible_lawyer_id": lawyer.id},
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(submitted.status_code, 200, submitted.content)
        decided = self.client.post(
            f"/api/v1/reviews/{submitted.json()['id']}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **self.auth("demo-lawyer"),
        )
        self.assertEqual(decided.status_code, 200, decided.content)
        return matter_id, assistant

    def upload(self, headers, matter_id, name, data, request_id, supersedes_id=None):
        payload = {
            "file": SimpleUploadedFile(name, data, content_type="text/plain" if name.endswith(".txt") else "application/pdf"),
            "request_id": request_id,
        }
        if supersedes_id is not None:
            payload["supersedes_id"] = str(supersedes_id)
        return self.client.post(f"/api/v1/matters/{matter_id}/materials/", data=payload, **headers)

    def test_import_receipt_preview_and_page_links(self):
        matter_id, headers = self.filed_matter()
        blocked = self.upload(headers, matter_id, "note.doc", b"hello", "request-doc-01")
        self.assertEqual(blocked.status_code, 400, blocked.content)
        receipt = self.upload(
            headers,
            matter_id,
            "delivery-receipt.txt",
            (FIXTURES / "delivery-receipt.txt").read_bytes(),
            "request-receipt-1",
        )
        self.assertEqual(receipt.status_code, 201, receipt.content)
        self.assertEqual(receipt.json()["detail"], "已收到材料")
        statement = self.upload(
            headers,
            matter_id,
            "client-statement.txt",
            (FIXTURES / "client-statement.txt").read_bytes(),
            "request-client-1",
        )
        bank = self.upload(
            headers,
            matter_id,
            "bank-statement.txt",
            (FIXTURES / "bank-statement.txt").read_bytes(),
            "request-bank-1",
        )
        unclear = self.upload(
            headers,
            matter_id,
            "deadline.txt",
            "合同约定收到货后七日内付款，但起算点不清。".encode(),
            "request-deadline-1",
        )
        self.assertEqual(statement.status_code, 201)
        self.assertEqual(bank.status_code, 201)
        self.assertEqual(unclear.status_code, 201)
        call_command("run_worker", "--once")
        preview = self.client.get(f"/api/v1/materials/{receipt.json()['id']}/", **headers)
        self.assertEqual(preview.status_code, 200, preview.content)
        page = preview.json()["pages"][0]
        self.assertEqual(page["page_number"], 3)
        self.assertIn("已收到第二批货物", page["text"])
        self.assertEqual(FactStatement.objects.filter(matter_id=matter_id).count(), 0)
        self.assertEqual(EvidenceLink.objects.filter(material_id=receipt.json()["id"]).count(), 0)
        deadline = Deadline.objects.get(matter_id=matter_id)
        self.assertIn("起算点不清", deadline.trigger_event)
        self.assertIsNone(deadline.official_due_date)
        self.assertEqual(deadline.verification_status, Deadline.UNVERIFIED)
        self.assertEqual(WorkTask.objects.filter(matter_id=matter_id, deadline=deadline).count(), 1)
        audit = AuditEvent.objects.filter(action="material.import").first()
        self.assertEqual(audit.summary, "收到材料")
        self.assertNotIn("delivery-receipt", audit.summary)
        self.assertNotIn("示例客户", audit.summary)

    def test_repeat_submit_and_cross_end_edit(self):
        matter_id, headers = self.filed_matter()
        data = (FIXTURES / "delivery-receipt.txt").read_bytes()
        first = self.upload(headers, matter_id, "delivery-receipt.txt", data, "request-repeat-1")
        second = self.upload(headers, matter_id, "delivery-receipt.txt", data, "request-repeat-1")
        third = self.upload(headers, matter_id, "copy.txt", data, "request-repeat-2")
        changed = self.upload(headers, matter_id, "other.txt", b"different bytes", "request-repeat-1")
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.json()["duplicate"])
        self.assertEqual(second.json()["id"], first.json()["id"])
        self.assertEqual(third.json()["id"], first.json()["id"])
        self.assertEqual(changed.status_code, 409)
        self.assertEqual(MaterialRecord.objects.filter(matter_id=matter_id, state=MaterialRecord.HELD).count(), 1)
        created = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "客户陈述金额", "amount": "800000.00", "currency": "CNY", "fact_type": "client_claim"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(created.status_code, 201, created.content)
        fact_id = created.json()["id"]
        lawyer = self.auth("demo-lawyer")
        saved = self.client.post(
            f"/api/v1/facts/{fact_id}/",
            data={"body": "承办律师核对后的表述", "record_version": 1},
            content_type="application/json",
            **lawyer,
        )
        stale = self.client.post(
            f"/api/v1/facts/{fact_id}/",
            data={"body": "助理端的旧版本", "record_version": 1},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(stale.status_code, 409, stale.content)
        self.assertEqual(FactStatement.objects.get(pk=fact_id).body, "承办律师核对后的表述")
        self.assertIn("current", stale.json())

    def test_parser_keeps_original_wording_and_separate_deadlines(self):
        matter_id, headers = self.filed_matter()
        samples = [
            ("paid.txt", "对方已付清八十万元，无欠款。", "对方还欠我八十万"),
            ("spend.txt", "支出 1000000 元，附言：货款。", "收入 100000"),
            ("notice.txt", "已收到通知，第二批货物尚未交付。", "第二批货物已交付"),
        ]
        for index, (name, text, forbidden) in enumerate(samples):
            uploaded = self.upload(headers, matter_id, name, text.encode(), f"request-wording-{index}")
            self.assertEqual(uploaded.status_code, 201, uploaded.content)
        call_command("run_worker", "--once")
        bodies = " ".join(FactStatement.objects.filter(matter_id=matter_id).values_list("body", flat=True))
        titles = " ".join(EvidenceLink.objects.filter(material__matter_id=matter_id).values_list("limitation", flat=True))
        for _name, text, forbidden in samples:
            self.assertNotIn(forbidden, bodies)
            self.assertNotIn(forbidden, titles)
            self.assertTrue(MaterialPage.objects.filter(material__matter_id=matter_id, text__contains=text).exists())
        payment = self.upload(
            headers,
            matter_id,
            "payment-deadline.txt",
            "付款期限：收到全部货物后七日内支付。".encode(),
            "request-pay-deadline",
        )
        objection = self.upload(
            headers,
            matter_id,
            "objection-deadline.txt",
            "异议期限：签收后七日内提出质量异议。".encode(),
            "request-objection-deadline",
        )
        self.assertEqual(payment.status_code, 201)
        self.assertEqual(objection.status_code, 201)
        call_command("run_worker", "--once")
        deadlines = list(Deadline.objects.filter(matter_id=matter_id).order_by("id"))
        self.assertGreaterEqual(len(deadlines), 2)
        self.assertTrue(all(item.official_due_date is None for item in deadlines))
        tasks = list(WorkTask.objects.filter(matter_id=matter_id, kind=WorkTask.VERIFY))
        self.assertGreaterEqual(len(tasks), 2)
        self.assertEqual(len({task.deadline_id for task in tasks}), len(tasks))
        desk = self.client.get("/api/v1/workbench/", **headers).json()["pending_check"]
        shown = {item["title"] for item in desk}
        self.assertTrue(any("付款期限" in title for title in shown))
        self.assertTrue(any("异议期限" in title for title in shown))

    def test_version_conflict_and_confirmation_record(self):
        matter_id, headers = self.filed_matter()
        original = self.upload(headers, matter_id, "v1.txt", "第一版原文。".encode(), "request-v1")
        assistant_revision = self.upload(
            headers,
            matter_id,
            "v2-assistant.txt",
            "助理修订。".encode(),
            "request-v2-assistant",
            supersedes_id=original.json()["id"],
        )
        lawyer = self.auth("demo-lawyer")
        lawyer_revision = self.upload(
            lawyer,
            matter_id,
            "v2-lawyer.txt",
            "律师修订。".encode(),
            "request-v2-lawyer",
            supersedes_id=original.json()["id"],
        )
        self.assertEqual(assistant_revision.status_code, 201, assistant_revision.content)
        self.assertEqual(assistant_revision.json()["version_number"], 2)
        self.assertEqual(lawyer_revision.status_code, 409, lawyer_revision.content)
        self.assertEqual(lawyer_revision.json()["current"]["id"], assistant_revision.json()["id"])
        self.assertEqual(
            MaterialRecord.objects.filter(matter_id=matter_id, version_number=2, state=MaterialRecord.HELD).count(),
            1,
        )
        created = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "第一版事实", "amount": "800000.00", "currency": "CNY", "fact_type": "client_claim"},
            content_type="application/json",
            **lawyer,
        )
        fact_id = created.json()["id"]
        edited = self.client.post(
            f"/api/v1/facts/{fact_id}/",
            data={"body": "第二版事实", "record_version": 1},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(edited.status_code, 200, edited.content)
        stale_confirm = self.client.post(
            f"/api/v1/facts/{fact_id}/confirm/",
            data={"record_version": 1},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(stale_confirm.status_code, 409, stale_confirm.content)
        self.assertEqual(FactStatement.objects.get(pk=fact_id).status, FactStatement.OPEN)
        confirmed = self.client.post(
            f"/api/v1/facts/{fact_id}/confirm/",
            data={"record_version": edited.json()["record_version"]},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        self.assertEqual(confirmed.json()["confirmations"][0]["body"], "第二版事实")
        reopened = self.client.post(
            f"/api/v1/facts/{fact_id}/",
            data={"body": "确认后又改写", "record_version": confirmed.json()["record_version"]},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(reopened.status_code, 200, reopened.content)
        fact = FactStatement.objects.get(pk=fact_id)
        self.assertEqual(fact.status, FactStatement.OPEN)
        self.assertEqual(fact.body, "确认后又改写")
        self.assertEqual(fact.confirmations.get().body, "第二版事实")

    def test_blank_page_stays_empty(self):
        matter_id, headers = self.filed_matter()
        buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.write(buffer)
        blank = self.upload(headers, matter_id, "scan.pdf", buffer.getvalue(), "request-blank-1")
        self.assertEqual(blank.status_code, 201, blank.content)
        call_command("run_worker", "--once")
        page = MaterialPage.objects.get(material_id=blank.json()["id"])
        self.assertEqual(page.status, MaterialPage.NEEDS_CHECK)
        self.assertEqual(page.text, "")
        missing_version = self.client.get(
            f"/api/v1/materials/{blank.json()['id']}/original/",
            HTTP_AUTHORIZATION=headers["HTTP_AUTHORIZATION"],
        )
        self.assertEqual(missing_version.status_code, 403)
        original = self.client.get(f"/api/v1/materials/{blank.json()['id']}/original/", **headers)
        self.assertEqual(original.status_code, 200, original.content)
        self.assertIn("application/pdf", original["Content-Type"])
        self.assertTrue(original.content.startswith(b"%PDF"))

    def test_retry_after_interruption_and_revocation(self):
        matter_id, headers = self.filed_matter()
        uploaded = self.upload(headers, matter_id, "note.txt", "已收到第二批货物。".encode(), "request-retry-1")
        material_id = uploaded.json()["id"]
        with patch("apps.practice.worker.extract_pages", side_effect=RuntimeError("stopped")):
            call_command("run_worker", "--once")
        job = ParseJob.objects.get(material_id=material_id)
        self.assertEqual(job.status, ParseJob.PENDING)
        self.assertEqual(job.attempts, 1)
        self.assertEqual(job.last_error, "解析失败")
        call_command("run_worker", "--once")
        job.refresh_from_db()
        self.assertEqual(job.status, ParseJob.DONE)
        self.assertIn("已收到第二批货物", MaterialPage.objects.get(material_id=material_id).text)
        ParseJob.objects.filter(material_id=material_id).update(status=ParseJob.RUNNING, claimed_at=None, claimed_by="")
        call_command("run_worker", "--once")
        self.assertEqual(ParseJob.objects.get(material_id=material_id).status, ParseJob.DONE)
        ParseJob.objects.filter(material_id=material_id).update(
            status=ParseJob.RUNNING,
            claimed_at=timezone.now(),
            claimed_by="worker-a",
        )
        with patch("apps.practice.worker.extract_pages") as extract, patch.dict(os.environ, {"LAW_WORKER_ID": "worker-b"}):
            call_command("run_worker", "--once")
            self.assertEqual(extract.call_count, 0)
        live = ParseJob.objects.get(material_id=material_id)
        self.assertEqual(live.status, ParseJob.RUNNING)
        self.assertEqual(live.claimed_by, "worker-a")
        stale = ParseJob.objects.get(material_id=material_id)
        stale.claimed_by = "worker-a"
        ParseJob.objects.filter(material_id=material_id).update(claimed_by="worker-b")
        self.assertEqual(_settle(stale, ParseJob.DONE, ""), 0)
        self.assertEqual(ParseJob.objects.get(material_id=material_id).claimed_by, "worker-b")
        self.assertEqual(ParseJob.objects.get(material_id=material_id).status, ParseJob.RUNNING)
        ParseJob.objects.filter(material_id=material_id).update(
            status=ParseJob.RUNNING,
            claimed_by="worker-a",
            claimed_at=timezone.now() - LEASE - timedelta(seconds=1),
        )
        with patch.dict(os.environ, {"LAW_WORKER_ID": "worker-b"}):
            call_command("run_worker", "--once")
        recovered = ParseJob.objects.get(material_id=material_id)
        self.assertEqual(recovered.status, ParseJob.DONE)
        self.assertEqual(recovered.claimed_by, "worker-b")
        MaterialRecord.objects.filter(pk=material_id).update(state=MaterialRecord.REVOKED)
        hidden = self.client.get(f"/api/v1/materials/{material_id}/", **headers)
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(hidden.json()["detail"], "没有可查看的记录")
        ParseJob.objects.filter(material_id=material_id).update(status=ParseJob.PENDING, attempts=0)
        call_command("run_worker", "--once")
        self.assertEqual(ParseJob.objects.get(material_id=material_id).status, ParseJob.CANCELLED)
        MaterialRecord.objects.filter(pk=material_id).update(state=MaterialRecord.HELD)
        AuthorizationScope.objects.filter(matter_id=matter_id, user__username="demo-assistant").update(
            revoked_at=timezone.now()
        )
        denied = self.client.get(f"/api/v1/materials/{material_id}/", **headers)
        self.assertEqual(denied.status_code, 404)

    def test_unclear_deadline_from_api_does_not_set_a_date(self):
        matter_id, headers = self.filed_matter()
        created = self.client.post(
            f"/api/v1/matters/{matter_id}/deadlines/",
            data={
                "trigger_event": "七日内",
                "original_timezone": "Asia/Shanghai",
                "start_known": False,
                "official_due_date": "2026-12-31",
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(created.status_code, 201, created.content)
        self.assertIsNone(created.json()["official_due_date"])
        self.assertEqual(created.json()["verification_status"], "unverified")
        tasks = self.client.get("/api/v1/tasks/", **headers).json()["tasks"]
        self.assertTrue(any(item["title"] == "核实期限：七日内" for item in tasks))
        desk = self.client.get("/api/v1/workbench/", **headers).json()["pending_check"]
        self.assertTrue(any(item["title"] == "核实期限：七日内" for item in desk))
        assistant_blocked = self.client.post(
            f"/api/v1/deadlines/{created.json()['id']}/verify/",
            data={
                "record_version": created.json()["record_version"],
                "start_known": True,
                "official_due_date": "2026-12-31",
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(assistant_blocked.status_code, 403, assistant_blocked.content)
        self.assertEqual(assistant_blocked.json()["detail"], "关键期限由承办律师确认")
        self.assertEqual(Deadline.objects.get(pk=created.json()["id"]).verification_status, Deadline.UNVERIFIED)
        lawyer = self.auth("demo-lawyer")
        blocked = self.client.post(
            f"/api/v1/deadlines/{created.json()['id']}/verify/",
            data={"record_version": created.json()["record_version"], "start_known": False},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(blocked.status_code, 400, blocked.content)
        self.assertEqual(Deadline.objects.get(pk=created.json()["id"]).verification_status, Deadline.UNVERIFIED)
        self.assertEqual(WorkTask.objects.get(deadline_id=created.json()["id"]).status, WorkTask.OPEN)
        verified = self.client.post(
            f"/api/v1/deadlines/{created.json()['id']}/verify/",
            data={
                "record_version": created.json()["record_version"],
                "start_known": True,
                "official_due_date": "2026-12-31",
            },
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(verified.status_code, 200, verified.content)
        self.assertEqual(verified.json()["verification_status"], "verified")
        self.assertEqual(verified.json()["official_due_date"], "2026-12-31")
        self.assertEqual(verified.json()["task_status"], "done")
        after = self.client.get("/api/v1/workbench/", **headers).json()["pending_check"]
        self.assertFalse(any(item["title"] == "核实期限：七日内" for item in after))

    def test_fact_keeps_source_page_and_timeline_order(self):
        matter_id, headers = self.filed_matter()
        uploaded = self.upload(
            headers,
            matter_id,
            "receipt.txt",
            "第 3 页\n签收记载：已收到第二批货物。".encode(),
            "request-source-1",
        )
        call_command("run_worker", "--once")
        material_id = uploaded.json()["id"]
        later = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={
                "body": "后发生的签收",
                "fact_type": "other",
                "source_material_id": material_id,
                "source_page": 3,
                "occurred_on": "2026-04-02",
                "sequence": 2,
            },
            content_type="application/json",
            **headers,
        )
        earlier = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={
                "body": "先发生的通知",
                "fact_type": "other",
                "source_material_id": material_id,
                "source_page": 3,
                "occurred_on": "2026-03-01",
                "sequence": 1,
            },
            content_type="application/json",
            **headers,
        )
        undated = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "日期未定", "sequence": 3, "fact_type": "other"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(later.status_code, 201, later.content)
        self.assertEqual(later.json()["source_material_id"], material_id)
        self.assertEqual(later.json()["source_page"], 3)
        self.assertIn("已收到第二批货物", later.json()["page_text"])
        self.assertEqual(earlier.status_code, 201, earlier.content)
        self.assertEqual(undated.status_code, 201, undated.content)
        listed = self.client.get(f"/api/v1/matters/{matter_id}/facts/", **headers).json()["results"]
        self.assertEqual([item["body"] for item in listed], ["先发生的通知", "后发生的签收", "日期未定"])

    def test_same_deadline_text_stays_separate_per_contract(self):
        matter_id, headers = self.filed_matter()
        sentence = "付款期限：签收后七日内付款。"
        first = self.upload(headers, matter_id, "contract-a.txt", f"合同甲\n{sentence}".encode(), "request-contract-a")
        second = self.upload(headers, matter_id, "contract-b.txt", f"合同乙\n{sentence}".encode(), "request-contract-b")
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(second.status_code, 201, second.content)
        call_command("run_worker", "--once")
        rows = list(Deadline.objects.filter(matter_id=matter_id, trigger_event=sentence).order_by("id"))
        self.assertEqual(len(rows), 2)
        self.assertEqual({row.source_material_id for row in rows}, {first.json()["id"], second.json()["id"]})
        self.assertEqual({row.source_page for row in rows}, {1})
        tasks = list(WorkTask.objects.filter(deadline__in=rows))
        self.assertEqual(len(tasks), 2)
        self.assertEqual(len({task.title for task in tasks}), 2)
        shown = {item["title"] for item in self.client.get("/api/v1/workbench/", **headers).json()["pending_check"]}
        self.assertEqual(len([title for title in shown if sentence in title]), 2)
        listed = self.client.get(f"/api/v1/matters/{matter_id}/deadlines/", **headers).json()
        self.assertIs(listed["can_confirm"], False)
        by_name = {item["source_name"]: item["source_version"] for item in listed["results"] if item["trigger_event"] == sentence}
        self.assertEqual(by_name, {"contract-a.txt": 1, "contract-b.txt": 1})

    def test_issue_and_evidence_are_entered_by_hand(self):
        matter_id, headers = self.filed_matter()
        uploaded = self.upload(headers, matter_id, "receipt.txt", "第 3 页\n已收到第二批货物。".encode(), "request-issue-1")
        call_command("run_worker", "--once")
        created = self.client.post(
            f"/api/v1/matters/{matter_id}/issues/",
            data={"title": "第二批货物是否已经交付"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(created.status_code, 201, created.content)
        delivery = self.client.post(
            f"/api/v1/issues/{created.json()['id']}/evidence/",
            data={
                "source_material_id": uploaded.json()["id"],
                "source_page": 3,
                "supports": True,
                "support_scope": "delivery",
                "limitation": "签收单只支持交付，不能认定质量验收合格",
            },
            content_type="application/json",
            **headers,
        )
        quality = self.client.post(
            f"/api/v1/issues/{created.json()['id']}/evidence/",
            data={
                "source_material_id": uploaded.json()["id"],
                "source_page": 3,
                "supports": False,
                "support_scope": "quality",
                "limitation": "签收单只支持交付，不能认定质量验收合格",
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(delivery.status_code, 201, delivery.content)
        self.assertEqual(quality.status_code, 201, quality.content)
        by_scope = {item["support_scope"]: item for item in quality.json()["evidence"]}
        self.assertTrue(by_scope["delivery"]["supports"])
        self.assertFalse(by_scope["quality"]["supports"])
        self.assertEqual(by_scope["delivery"]["page_number"], 3)
        self.assertIn("不能认定质量验收合格", by_scope["quality"]["limitation"])

    def test_confirmed_deadline_stays_on_the_workbench(self):
        matter_id, headers = self.filed_matter()
        today = timezone.localdate()
        PotentialMatter.objects.filter(pk=matter_id).update(urgent_date=today + timedelta(days=45))
        lawyer = self.auth("demo-lawyer")
        forced = self.client.post(
            f"/api/v1/matters/{matter_id}/deadlines/",
            data={
                "trigger_event": "助理直接确认",
                "start_known": True,
                "official_due_date": (today + timedelta(days=1)).isoformat(),
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(forced.status_code, 403, forced.content)
        created = {}
        for name, delta in (("明天付款", 1), ("今天开庭", 0), ("昨天送达", -1)):
            row = self.client.post(
                f"/api/v1/matters/{matter_id}/deadlines/",
                data={"trigger_event": name, "start_known": False},
                content_type="application/json",
                **headers,
            )
            self.assertEqual(row.status_code, 201, row.content)
            created[name] = row.json()
        verified = self.client.post(
            f"/api/v1/deadlines/{created['明天付款']['id']}/verify/",
            data={
                "record_version": created["明天付款"]["record_version"],
                "start_known": True,
                "official_due_date": (today + timedelta(days=1)).isoformat(),
            },
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(verified.status_code, 200, verified.content)
        self.assertEqual(verified.json()["task_status"], "done")
        for name, delta in (("今天开庭", 0), ("昨天送达", -1)):
            done = self.client.post(
                f"/api/v1/deadlines/{created[name]['id']}/verify/",
                data={
                    "record_version": created[name]["record_version"],
                    "start_known": True,
                    "official_due_date": (today + timedelta(days=delta)).isoformat(),
                },
                content_type="application/json",
                **lawyer,
            )
            self.assertEqual(done.status_code, 200, done.content)
        desk = self.client.get("/api/v1/workbench/", **lawyer).json()
        titles = {item["kind"]: item["title"] for item in desk["due_soon"] if item.get("matter_id") == matter_id}
        self.assertEqual(titles["deadline_due_soon"], f"临期：{(today + timedelta(days=1)).isoformat()} 明天付款")
        self.assertEqual(titles["deadline_due_today"], f"今日到期：{today.isoformat()} 今天开庭")
        self.assertEqual(titles["deadline_overdue"], f"已逾期：{(today - timedelta(days=1)).isoformat()} 昨天送达")
        self.assertFalse(any(item["kind"] == "due_soon" and item["id"] == matter_id for item in desk["due_soon"]))
        pending = [item["title"] for item in desk["pending_check"] if item.get("matter_id") == matter_id]
        self.assertEqual(pending, [])
        tasks = self.client.get("/api/v1/tasks/", **headers).json()["tasks"]
        self.assertTrue(any(item["kind"] == "deadline_due_soon" and "明天付款" in item["title"] for item in tasks))
        self.assertFalse(any(item["title"] == "核实期限：明天付款" for item in tasks))

    def test_missing_page_cannot_become_a_confirmed_basis(self):
        matter_id, headers = self.filed_matter()
        buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.write(buffer)
        uploaded = self.upload(headers, matter_id, "one.pdf", buffer.getvalue(), "request-missing-page")
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        material_id = uploaded.json()["id"]
        pending = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "引用不存在的页", "fact_type": "other", "source_material_id": material_id, "source_page": 9},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(pending.status_code, 201, pending.content)
        self.assertEqual(pending.json()["status"], "open")
        early = self.client.post(
            f"/api/v1/facts/{pending.json()['id']}/confirm/",
            data={"record_version": pending.json()["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(early.status_code, 400, early.content)
        self.assertEqual(early.json()["detail"], "来源页还没有解析完成，不能确认")
        waiting = self.client.post(
            f"/api/v1/matters/{matter_id}/issues/",
            data={"title": "解析前的页码"},
            content_type="application/json",
            **headers,
        )
        held = self.client.post(
            f"/api/v1/issues/{waiting.json()['id']}/evidence/",
            data={"source_material_id": material_id, "source_page": 9, "supports": True, "support_scope": "other"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(held.status_code, 201, held.content)
        self.assertEqual(held.json()["evidence"][0]["status"], "proposed")
        call_command("run_worker", "--once")
        self.assertEqual(list(MaterialPage.objects.filter(material_id=material_id).values_list("page_number", flat=True)), [1])
        late = self.client.post(
            f"/api/v1/facts/{pending.json()['id']}/confirm/",
            data={"record_version": pending.json()["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(late.status_code, 400, late.content)
        self.assertEqual(late.json()["detail"], "这份材料没有这一页，不能确认")
        self.assertEqual(FactStatement.objects.get(pk=pending.json()["id"]).status, FactStatement.OPEN)
        rejected = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "解析后再引用第九页", "fact_type": "other", "source_material_id": material_id, "source_page": 9},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(rejected.status_code, 400, rejected.content)
        self.assertEqual(rejected.json()["detail"], "这份材料没有这一页")
        issue = self.client.post(
            f"/api/v1/matters/{matter_id}/issues/",
            data={"title": "第九页是否存在"},
            content_type="application/json",
            **headers,
        )
        linked = self.client.post(
            f"/api/v1/issues/{issue.json()['id']}/evidence/",
            data={"source_material_id": material_id, "source_page": 9, "supports": True, "support_scope": "other"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(linked.status_code, 400, linked.content)
        dated = self.client.post(
            f"/api/v1/matters/{matter_id}/deadlines/",
            data={"trigger_event": "第九页期限", "source_material_id": material_id, "source_page": 9, "start_known": False},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(dated.status_code, 400, dated.content)
        kept = self.client.post(
            f"/api/v1/matters/{matter_id}/facts/",
            data={"body": "第一页可以核对", "fact_type": "other", "source_material_id": material_id, "source_page": 1},
            content_type="application/json",
            **headers,
        )
        confirmed = self.client.post(
            f"/api/v1/facts/{kept.json()['id']}/confirm/",
            data={"record_version": kept.json()["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        self.assertEqual(confirmed.json()["status"], "confirmed")

    def test_late_worker_cannot_overwrite_a_taken_over_parse(self):
        matter_id, headers = self.filed_matter()
        uploaded = self.upload(headers, matter_id, "note.txt", "原句。".encode(), "request-late-writer")
        call_command("run_worker", "--once")
        material_id = uploaded.json()["id"]
        material = MaterialRecord.objects.get(pk=material_id)
        ParseJob.objects.filter(material_id=material_id).update(status=ParseJob.RUNNING, claimed_by="worker-a")
        MaterialPage.objects.filter(material_id=material_id).update(text="原文")
        owner = ParseJob.objects.get(material_id=material_id)

        def interrupted(_material, _pages):
            MaterialPage.objects.filter(material_id=material_id).update(text="半截结果")
            raise RuntimeError("stopped")

        with patch("apps.practice.worker.apply_extracted_text", side_effect=interrupted):
            with self.assertRaises(RuntimeError):
                _commit_pages(owner, material, [(1, "半截结果", MaterialPage.EXTRACTED)])
        self.assertEqual(MaterialPage.objects.get(material_id=material_id).text, "原文")
        self.assertEqual(ParseJob.objects.get(material_id=material_id).status, ParseJob.RUNNING)
        self.assertTrue(_commit_pages(owner, material, [(1, "A先写完", MaterialPage.EXTRACTED)]))
        self.assertEqual(MaterialPage.objects.get(material_id=material_id).text, "A先写完")
        self.assertEqual(ParseJob.objects.get(material_id=material_id).status, ParseJob.DONE)
        ParseJob.objects.filter(material_id=material_id).update(status=ParseJob.DONE, claimed_by="worker-b")
        MaterialPage.objects.filter(material_id=material_id).update(text="B的结果")
        owner.claimed_by = "worker-a"
        self.assertFalse(_commit_pages(owner, material, [(1, "A的迟到结果", MaterialPage.EXTRACTED)]))
        saved = ParseJob.objects.get(material_id=material_id)
        self.assertEqual(saved.status, ParseJob.DONE)
        self.assertEqual(saved.claimed_by, "worker-b")
        self.assertEqual(MaterialPage.objects.get(material_id=material_id).text, "B的结果")

    def test_official_deadline_requires_a_real_page(self):
        matter_id, headers = self.filed_matter()
        buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.write(buffer)
        uploaded = self.upload(headers, matter_id, "one.pdf", buffer.getvalue(), "request-official-page")
        material_id = uploaded.json()["id"]
        lawyer = self.auth("demo-lawyer")
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        early = self.client.post(
            f"/api/v1/matters/{matter_id}/deadlines/",
            data={
                "trigger_event": "第九页正式期限",
                "source_material_id": material_id,
                "source_page": 9,
                "start_known": True,
                "official_due_date": tomorrow,
            },
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(early.status_code, 400, early.content)
        self.assertEqual(early.json()["detail"], "来源页还没有解析完成，不能确认")
        self.assertFalse(Deadline.objects.filter(matter_id=matter_id, trigger_event="第九页正式期限").exists())
        call_command("run_worker", "--once")
        late = self.client.post(
            f"/api/v1/matters/{matter_id}/deadlines/",
            data={
                "trigger_event": "第九页正式期限",
                "source_material_id": material_id,
                "source_page": 9,
                "start_known": True,
                "official_due_date": tomorrow,
            },
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(late.status_code, 400, late.content)
        self.assertEqual(late.json()["detail"], "这份材料没有这一页")
        accepted = self.client.post(
            f"/api/v1/matters/{matter_id}/deadlines/",
            data={
                "trigger_event": "第一页正式期限",
                "source_material_id": material_id,
                "source_page": 1,
                "start_known": True,
                "official_due_date": tomorrow,
            },
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(accepted.status_code, 201, accepted.content)
        self.assertEqual(accepted.json()["verification_status"], "verified")
        self.assertEqual(accepted.json()["source_name"], "one.pdf")
        self.assertEqual(accepted.json()["source_version"], 1)
        desk = self.client.get("/api/v1/workbench/", **lawyer).json()["due_soon"]
        self.assertTrue(any("第一页正式期限" in item["title"] for item in desk))
        self.assertFalse(any("第九页正式期限" in item["title"] for item in desk))
        assistant_list = self.client.get(f"/api/v1/matters/{matter_id}/deadlines/", **headers).json()
        lawyer_list = self.client.get(f"/api/v1/matters/{matter_id}/deadlines/", **lawyer).json()
        self.assertIs(assistant_list["can_confirm"], False)
        self.assertIs(lawyer_list["can_confirm"], True)

    def test_evidence_link_can_be_confirmed_corrected_and_removed(self):
        matter_id, headers = self.filed_matter()
        buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=180, height=180)
        writer.write(buffer)
        uploaded = self.upload(headers, matter_id, "scan.pdf", buffer.getvalue(), "request-evidence-confirm")
        material_id = uploaded.json()["id"]
        issue = self.client.post(
            f"/api/v1/matters/{matter_id}/issues/",
            data={"title": "第一页能否支持"},
            content_type="application/json",
            **headers,
        )
        linked = self.client.post(
            f"/api/v1/issues/{issue.json()['id']}/evidence/",
            data={
                "source_material_id": material_id,
                "source_page": 1,
                "supports": False,
                "support_scope": "delivery",
                "limitation": "只核对页码",
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(linked.status_code, 201, linked.content)
        row = linked.json()["evidence"][0]
        self.assertEqual(row["status"], "proposed")
        self.assertEqual(row["original_name"], "scan.pdf")
        self.assertFalse(row["supports"])
        blocked = self.client.post(
            f"/api/v1/evidence/{row['id']}/confirm/",
            data={"record_version": row["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked.status_code, 400, blocked.content)
        self.assertEqual(blocked.json()["detail"], "来源页还没有解析完成，不能确认")
        ninth = self.client.post(
            f"/api/v1/issues/{issue.json()['id']}/evidence/",
            data={"source_material_id": material_id, "source_page": 9, "supports": True, "support_scope": "other"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(ninth.status_code, 201, ninth.content)
        call_command("run_worker", "--once")
        still = self.client.get(f"/api/v1/matters/{matter_id}/issues/", **headers).json()["results"][0]["evidence"][0]
        self.assertEqual(still["status"], "proposed")
        duplicate = self.client.post(
            f"/api/v1/issues/{issue.json()['id']}/evidence/",
            data={"source_material_id": material_id, "source_page": 1, "supports": True, "support_scope": "delivery"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(duplicate.status_code, 409, duplicate.content)
        self.assertEqual(duplicate.json()["detail"], "这条证据关联已经记录过")
        confirmed = self.client.post(
            f"/api/v1/evidence/{still['id']}/confirm/",
            data={"record_version": still["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        saved = confirmed.json()["evidence"][0]
        self.assertEqual(saved["status"], "recorded")
        self.assertFalse(saved["supports"])
        revised = self.client.post(
            f"/api/v1/evidence/{saved['id']}/",
            data={
                "record_version": saved["record_version"],
                "supports": True,
                "limitation": "人工判断为支持交付",
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(revised.status_code, 200, revised.content)
        changed = revised.json()["evidence"][0]
        self.assertEqual(changed["status"], "proposed")
        self.assertTrue(changed["supports"])
        self.assertEqual(changed["limitation"], "人工判断为支持交付")
        again = self.client.post(
            f"/api/v1/evidence/{changed['id']}/confirm/",
            data={"record_version": changed["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(again.status_code, 200, again.content)
        self.assertEqual(again.json()["evidence"][0]["status"], "recorded")
        removed = self.client.post(
            f"/api/v1/evidence/{changed['id']}/unlink/",
            data={"record_version": again.json()["evidence"][0]["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(removed.status_code, 200, removed.content)
        self.assertEqual([item["page_number"] for item in removed.json()["evidence"]], [9])
        ninth_row = EvidenceLink.objects.get(issue_id=issue.json()["id"], page_number=9)
        ninth_blocked = self.client.post(
            f"/api/v1/evidence/{ninth_row.id}/confirm/",
            data={"record_version": ninth_row.record_version},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(ninth_blocked.status_code, 400, ninth_blocked.content)
        self.assertEqual(ninth_blocked.json()["detail"], "这份材料没有这一页，不能确认")
        self.assertEqual(EvidenceLink.objects.get(pk=ninth_row.id).status, EvidenceLink.PROPOSED)
        moved = self.client.post(
            f"/api/v1/evidence/{ninth_row.id}/",
            data={"record_version": ninth_row.record_version, "source_page": 1, "support_scope": "payment"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(moved.status_code, 200, moved.content)
        moved_row = moved.json()["evidence"][0]
        self.assertEqual(moved_row["page_number"], 1)
        self.assertEqual(moved_row["status"], "proposed")
        moved_ok = self.client.post(
            f"/api/v1/evidence/{moved_row['id']}/confirm/",
            data={"record_version": moved_row["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(moved_ok.status_code, 200, moved_ok.content)
        self.assertEqual(moved_ok.json()["evidence"][0]["status"], "recorded")
        missing = self.client.post(
            f"/api/v1/issues/{issue.json()['id']}/evidence/",
            data={"source_material_id": material_id, "source_page": 9, "supports": True, "support_scope": "other"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(missing.status_code, 400, missing.content)

    def test_evidence_page_edit_keeps_the_existing_judgment(self):
        matter_id, headers = self.filed_matter()
        buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.add_blank_page(width=200, height=200)
        writer.write(buffer)
        uploaded = self.upload(headers, matter_id, "two.pdf", buffer.getvalue(), "request-evidence-keep")
        call_command("run_worker", "--once")
        material_id = uploaded.json()["id"]
        issue = self.client.post(
            f"/api/v1/matters/{matter_id}/issues/",
            data={"title": "质量是否被签收单证明"},
            content_type="application/json",
            **headers,
        )
        linked = self.client.post(
            f"/api/v1/issues/{issue.json()['id']}/evidence/",
            data={
                "source_material_id": material_id,
                "source_page": 1,
                "supports": False,
                "support_scope": "quality",
                "limitation": "仅证明交付",
            },
            content_type="application/json",
            **headers,
        )
        row = linked.json()["evidence"][0]
        revised = self.client.post(
            f"/api/v1/evidence/{row['id']}/",
            data={"record_version": row["record_version"], "source_page": 2},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(revised.status_code, 200, revised.content)
        saved = revised.json()["evidence"][0]
        self.assertEqual(saved["page_number"], 2)
        self.assertFalse(saved["supports"])
        self.assertEqual(saved["support_scope"], "quality")
        self.assertEqual(saved["limitation"], "仅证明交付")
        self.assertEqual(saved["status"], "proposed")

    def test_stale_evidence_edit_does_not_replace_a_confirmed_judgment(self):
        matter_id, headers = self.filed_matter()
        buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=220, height=220)
        writer.add_blank_page(width=220, height=220)
        writer.write(buffer)
        uploaded = self.upload(headers, matter_id, "judgment.pdf", buffer.getvalue(), "request-evidence-stale")
        call_command("run_worker", "--once")
        material_id = uploaded.json()["id"]
        issue = self.client.post(
            f"/api/v1/matters/{matter_id}/issues/",
            data={"title": "质量验收是否成立"},
            content_type="application/json",
            **headers,
        )
        linked = self.client.post(
            f"/api/v1/issues/{issue.json()['id']}/evidence/",
            data={
                "source_material_id": material_id,
                "source_page": 1,
                "supports": True,
                "support_scope": "delivery",
                "limitation": "",
            },
            content_type="application/json",
            **headers,
        )
        opened = linked.json()["evidence"][0]
        self.assertEqual(opened["record_version"], 1)
        lawyer = self.auth("demo-lawyer")
        changed = self.client.post(
            f"/api/v1/evidence/{opened['id']}/",
            data={
                "record_version": opened["record_version"],
                "supports": False,
                "support_scope": "quality",
                "limitation": "不支持质量验收",
            },
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(changed.status_code, 200, changed.content)
        pending = changed.json()["evidence"][0]
        confirmed = self.client.post(
            f"/api/v1/evidence/{pending['id']}/confirm/",
            data={"record_version": pending["record_version"]},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        current = confirmed.json()["evidence"][0]
        self.assertEqual(current["status"], "recorded")
        stale = {
            "record_version": opened["record_version"],
            "source_material_id": material_id,
            "source_page": 2,
            "supports": True,
            "support_scope": "delivery",
            "limitation": "",
        }
        blocked = self.client.post(
            f"/api/v1/evidence/{opened['id']}/",
            data=stale,
            content_type="application/json",
            **headers,
        )
        self.assertEqual(blocked.status_code, 409, blocked.content)
        self.assertEqual(blocked.json()["detail"], "这份记录已经有新版本，请核对差异后再确认")
        self.assertEqual(blocked.json()["current"]["status"], "recorded")
        self.assertFalse(blocked.json()["current"]["supports"])
        self.assertEqual(blocked.json()["current"]["support_scope"], "quality")
        self.assertEqual(blocked.json()["current"]["limitation"], "不支持质量验收")
        self.assertEqual(blocked.json()["current"]["page_number"], 1)
        self.assertEqual(blocked.json()["current"]["record_version"], current["record_version"])
        self.assertEqual(blocked.json()["submitted"]["record_version"], opened["record_version"])
        again = self.client.post(
            f"/api/v1/evidence/{opened['id']}/",
            data=stale,
            content_type="application/json",
            **headers,
        )
        self.assertEqual(again.status_code, 409, again.content)
        saved = EvidenceLink.objects.get(pk=opened["id"])
        self.assertEqual(saved.status, EvidenceLink.RECORDED)
        self.assertFalse(saved.supports)
        self.assertEqual(saved.support_scope, EvidenceLink.QUALITY)
        self.assertEqual(saved.limitation, "不支持质量验收")
        self.assertEqual(saved.page_number, 1)
        self.assertEqual(saved.record_version, current["record_version"])

    def test_pending_deadline_can_be_corrected_or_withdrawn(self):
        matter_id, headers = self.filed_matter()
        buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=210, height=210)
        writer.add_blank_page(width=210, height=210)
        writer.write(buffer)
        uploaded = self.upload(headers, matter_id, "pages.pdf", buffer.getvalue(), "request-deadline-fix")
        material_id = uploaded.json()["id"]
        created = self.client.post(
            f"/api/v1/matters/{matter_id}/deadlines/",
            data={"trigger_event": "错误页码期限", "source_material_id": material_id, "source_page": 9, "start_known": False},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual(created.json()["verification_status"], "unverified")
        call_command("run_worker", "--once")
        self.assertEqual(list(MaterialPage.objects.filter(material_id=material_id).values_list("page_number", flat=True)), [1, 2])
        lawyer = self.auth("demo-lawyer")
        blocked = self.client.post(
            f"/api/v1/deadlines/{created.json()['id']}/verify/",
            data={"record_version": created.json()["record_version"], "start_known": True, "official_due_date": (timezone.localdate() + timedelta(days=1)).isoformat()},
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(blocked.status_code, 400, blocked.content)
        self.assertTrue(any("错误页码期限" in item["title"] and "第9页" in item["title"] for item in self.client.get("/api/v1/workbench/", **headers).json()["pending_check"]))
        unchanged = self.client.post(
            f"/api/v1/deadlines/{created.json()['id']}/",
            data={"record_version": created.json()["record_version"], "source_page": 9},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(unchanged.status_code, 400, unchanged.content)
        self.assertEqual(Deadline.objects.get(pk=created.json()["id"]).source_page, 9)
        corrected = self.client.post(
            f"/api/v1/deadlines/{created.json()['id']}/",
            data={"record_version": created.json()["record_version"], "source_page": 2},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(corrected.status_code, 200, corrected.content)
        self.assertEqual(corrected.json()["source_page"], 2)
        self.assertEqual(corrected.json()["verification_status"], "unverified")
        self.assertEqual(corrected.json()["trigger_event"], "错误页码期限")
        self.assertIn("来源页由第 9 页改为第 2 页", corrected.json()["handlings"][0]["summary"])
        self.assertIn("第2页", WorkTask.objects.get(deadline_id=created.json()["id"]).title)
        self.assertEqual(WorkTask.objects.get(deadline_id=created.json()["id"]).status, WorkTask.OPEN)
        withdrawn = self.client.post(
            f"/api/v1/deadlines/{created.json()['id']}/withdraw/",
            data={"record_version": corrected.json()["record_version"]},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(withdrawn.status_code, 200, withdrawn.content)
        self.assertEqual(withdrawn.json()["verification_status"], "withdrawn")
        self.assertTrue(any(item["summary"] == "已撤销待核期限" for item in withdrawn.json()["handlings"]))
        self.assertEqual(WorkTask.objects.get(deadline_id=created.json()["id"]).status, WorkTask.DONE)
        pending = self.client.get("/api/v1/workbench/", **headers).json()["pending_check"]
        self.assertFalse(any("错误页码期限" in item["title"] for item in pending))
        fresh = self.client.post(
            f"/api/v1/matters/{matter_id}/deadlines/",
            data={
                "trigger_event": "正确页码期限",
                "source_material_id": material_id,
                "source_page": 2,
                "start_known": True,
                "official_due_date": (timezone.localdate() + timedelta(days=1)).isoformat(),
            },
            content_type="application/json",
            **lawyer,
        )
        self.assertEqual(fresh.status_code, 201, fresh.content)
        self.assertEqual(fresh.json()["verification_status"], "verified")
        desk = self.client.get("/api/v1/workbench/", **lawyer).json()
        self.assertTrue(any("正确页码期限" in item["title"] for item in desk["due_soon"]))
        self.assertFalse(any("错误页码期限" in item["title"] for item in desk["pending_check"]))
