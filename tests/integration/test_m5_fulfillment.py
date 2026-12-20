from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import AuditEvent
from apps.practice.models import (
    ArchiveRecord,
    FactStatement,
    HandoverRecord,
    MaterialRecord,
    MatterRestart,
    MatterStanding,
    PerformanceObligation,
    PotentialMatter,
    WorkTask,
)
from tests.integration.test_m2_materials import M2MaterialTests

User = get_user_model()


class M5FulfillmentTests(TestCase):
    def setUp(self):
        self.host = M2MaterialTests(methodName="test_import_receipt_preview_and_page_links")
        self.host.client = self.client
        self.host.setUp()
        self.matter_id, self.assistant = self.host.filed_matter()
        self.lawyer = self.host.auth("demo-lawyer")
        self.other = self.host.auth("demo-other-lawyer")
        self.admin = self.host.auth("demo-admin")

    def standing(self, headers=None):
        response = self.client.get(f"/api/v1/matters/{self.matter_id}/standing/", **(headers or self.lawyer))
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def add_obligation(self, label, amount="300000.00"):
        response = self.client.post(
            f"/api/v1/matters/{self.matter_id}/performance/",
            data={"label": label, "amount": amount, "currency": "CNY", "obligor": "对方"},
            content_type="application/json",
            **self.assistant,
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def upload_voucher(self, request_id):
        uploaded = self.host.upload(
            self.assistant,
            self.matter_id,
            f"{request_id}.txt",
            f"付款凭证：已核对入账。{request_id}".encode(),
            request_id,
        )
        self.assertEqual(uploaded.status_code, 201, uploaded.content)
        return uploaded.json()["id"]

    def attach_and_writeoff(self, obligation_id, material_id):
        current = PerformanceObligation.objects.get(pk=obligation_id)
        attached = self.client.post(
            f"/api/v1/performance/{obligation_id}/voucher/",
            data={"record_version": current.record_version, "voucher_material_id": material_id},
            content_type="application/json",
            **self.assistant,
        )
        self.assertEqual(attached.status_code, 200, attached.content)
        current = PerformanceObligation.objects.get(pk=obligation_id)
        written = self.client.post(
            f"/api/v1/performance/{obligation_id}/writeoff/",
            data={"record_version": current.record_version},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(written.status_code, 200, written.content)
        return written.json()

    def test_first_installment_leaves_second_pending(self):
        claim = self.client.post(
            f"/api/v1/matters/{self.matter_id}/facts/",
            data={"body": "对方还欠我八十万", "fact_type": "client_claim", "amount": "800000.00", "currency": "CNY"},
            content_type="application/json",
            **self.assistant,
        )
        self.assertEqual(claim.status_code, 201, claim.content)
        first = self.add_obligation("首期和解款")
        second = self.add_obligation("第二期和解款")
        self.assertEqual(second["amounts"]["settlement_amount"], "600000.00")
        voucher = self.upload_voucher("request-m5-voucher-1")
        after_first = self.attach_and_writeoff(first["created_id"], voucher)
        self.assertEqual(after_first["amounts"]["client_statement"], "800000.00")
        self.assertEqual(after_first["amounts"]["settlement_amount"], "600000.00")
        self.assertEqual(after_first["amounts"]["remaining_unverified"], "300000.00")
        self.assertEqual(after_first["remaining_label"], "和解款剩余 30 万元待核实")
        self.assertEqual(after_first["performance_status"], "pending_verify")
        self.assertNotEqual(after_first["performance_status"], "paid")
        self.assertEqual(FactStatement.objects.get(pk=claim.json()["id"]).amount, Decimal("800000.00"))
        self.assertEqual(PerformanceObligation.objects.get(pk=second["created_id"]).status, PerformanceObligation.OPEN)
        workbench = self.client.get("/api/v1/workbench/", **self.lawyer)
        titles = [item["title"] for item in workbench.json()["pending_check"]]
        self.assertIn("和解款剩余 30 万元待核实", titles)
        communications = self.client.get(f"/api/v1/matters/{self.matter_id}/communications/", **self.lawyer)
        self.assertEqual(communications.status_code, 200, communications.content)
        self.assertEqual(communications.json()["results"], [])

    def test_second_voucher_and_writeoff_required_before_paid(self):
        first = self.add_obligation("首期和解款")
        second = self.add_obligation("第二期和解款")
        voucher = self.upload_voucher("request-m5-voucher-2a")
        self.attach_and_writeoff(first["created_id"], voucher)
        blocked = self.client.post(
            f"/api/v1/performance/{second['created_id']}/writeoff/",
            data={"record_version": 1},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(blocked.status_code, 400, blocked.content)
        self.assertEqual(self.standing()["performance_status"], "pending_verify")
        assistant_writeoff = self.client.post(
            f"/api/v1/performance/{second['created_id']}/writeoff/",
            data={"record_version": 1},
            content_type="application/json",
            **self.assistant,
        )
        self.assertEqual(assistant_writeoff.status_code, 403, assistant_writeoff.content)
        second_voucher = self.upload_voucher("request-m5-voucher-2b")
        paid = self.attach_and_writeoff(second["created_id"], second_voucher)
        self.assertEqual(paid["performance_status"], "paid")
        self.assertEqual(paid["amounts"]["remaining_unverified"], "0.00")
        self.assertEqual(paid["amounts"]["settlement_amount"], "600000.00")
        again = self.client.post(
            f"/api/v1/performance/{second['created_id']}/writeoff/",
            data={"record_version": PerformanceObligation.objects.get(pk=second["created_id"]).record_version},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(again.status_code, 200, again.content)
        self.assertEqual(again.json()["performance_status"], "paid")

    def test_unclaimed_handover_keeps_reminders(self):
        today = timezone.localdate()
        PotentialMatter.objects.filter(pk=self.matter_id).update(urgent_date=today + timedelta(days=45))
        created = self.client.post(
            f"/api/v1/matters/{self.matter_id}/deadlines/",
            data={"trigger_event": "明天付款", "start_known": False},
            content_type="application/json",
            **self.assistant,
        )
        self.assertEqual(created.status_code, 201, created.content)
        verified = self.client.post(
            f"/api/v1/deadlines/{created.json()['id']}/verify/",
            data={
                "record_version": created.json()["record_version"],
                "start_known": True,
                "official_due_date": (today + timedelta(days=1)).isoformat(),
            },
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(verified.status_code, 200, verified.content)
        paused = self.client.post(
            f"/api/v1/matters/{self.matter_id}/handovers/",
            data={
                "kind": "pause",
                "reason": "客户要求暂缓内部催收",
                "pause_scope": "内部催收",
                "review_on": (today + timedelta(days=7)).isoformat(),
                "contact": "客户联系人",
            },
            content_type="application/json",
            **self.assistant,
        )
        self.assertEqual(paused.status_code, 201, paused.content)
        self.assertEqual(paused.json()["engagement_status"], "paused")
        self.assertEqual(paused.json()["handovers"][0]["status"], "unclaimed")
        workbench = self.client.get("/api/v1/workbench/", **self.lawyer).json()
        due_titles = [item["title"] for item in workbench["due_soon"]]
        self.assertTrue(any("明天付款" in title for title in due_titles))
        self.assertTrue(any(item["title"] == "移交待接收" for item in workbench["unclaimed"]))
        self.assertTrue(WorkTask.objects.filter(matter_id=self.matter_id, kind=WorkTask.HANDOVER, status=WorkTask.OPEN).exists())
        tasks = self.client.get("/api/v1/tasks/", **self.lawyer).json()["tasks"]
        self.assertTrue(any(item["kind"] == "handover" for item in tasks))
        self.assertTrue(any(item.get("kind", "").startswith("deadline_") for item in tasks))

    def test_first_instance_end_does_not_mark_win_or_paid(self):
        self.add_obligation("首期和解款")
        ended = self.client.post(
            f"/api/v1/matters/{self.matter_id}/handovers/",
            data={
                "kind": "stage_end",
                "reason": "一审委托结束",
                "receiver_name": "执行团队",
                "pending_items": "履行和生效仍待核对",
            },
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(ended.status_code, 201, ended.content)
        body = ended.json()
        self.assertEqual(body["engagement_status"], "ended")
        self.assertEqual(body["procedure_status"], "first_instance_ended")
        self.assertEqual(body["outcome"], "unknown")
        self.assertNotEqual(body["performance_status"], "paid")
        self.assertEqual(body["amounts"]["remaining_unverified"], "300000.00")
        standing = MatterStanding.objects.get(matter_id=self.matter_id)
        self.assertEqual(standing.outcome, MatterStanding.OUTCOME_UNKNOWN)
        self.assertNotEqual(standing.performance_status, MatterStanding.PERFORMANCE_PAID)

    def test_hidden_records_and_pending_voucher_stay_closed(self):
        hidden = self.client.get(f"/api/v1/matters/{self.matter_id}/standing/", **self.other)
        self.assertEqual(hidden.status_code, 404, hidden.content)
        self.assertEqual(hidden.json()["detail"], "没有可查看的记录")
        admin = self.client.get(f"/api/v1/matters/{self.matter_id}/standing/", **self.admin)
        self.assertEqual(admin.status_code, 404, admin.content)
        pending = MaterialRecord.objects.create(
            firm_id=PotentialMatter.objects.get(pk=self.matter_id).firm_id,
            matter_id=self.matter_id,
            state=MaterialRecord.PENDING_FILING,
            original_name="pending-transcript.txt",
        )
        created = self.add_obligation("首期和解款")
        refused = self.client.post(
            f"/api/v1/performance/{created['created_id']}/voucher/",
            data={"record_version": 1, "voucher_material_id": pending.id},
            content_type="application/json",
            **self.assistant,
        )
        self.assertEqual(refused.status_code, 400, refused.content)
        listed = self.client.get(f"/api/v1/matters/{self.matter_id}/materials/", **self.lawyer)
        names = [item["original_name"] for item in listed.json()["results"]]
        self.assertNotIn("pending-transcript.txt", names)

    def test_close_archive_lock_and_restart(self):
        first = self.add_obligation("首期和解款")
        second = self.add_obligation("第二期和解款")
        self.attach_and_writeoff(first["created_id"], self.upload_voucher("request-m5-close-1"))
        self.attach_and_writeoff(second["created_id"], self.upload_voucher("request-m5-close-2"))
        handover = self.client.post(
            f"/api/v1/matters/{self.matter_id}/handovers/",
            data={"kind": "terminate", "reason": "履行核对完毕", "receiver_name": "档案员"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(handover.status_code, 201, handover.content)
        self.sign(handover.json()["handovers"][0], "档案员")
        assistant_close = self.client.post(
            f"/api/v1/matters/{self.matter_id}/close/",
            data={
                "remaining_deadlines_checked": True,
                "handover_recorded": True,
                "client_notified": True,
                "materials_returned": True,
                "fees_recorded": True,
                "end_reason": "委托结束",
                "known_result": "两期已核销",
            },
            content_type="application/json",
            **self.assistant,
        )
        self.assertEqual(assistant_close.status_code, 403, assistant_close.content)
        closed = self.client.post(
            f"/api/v1/matters/{self.matter_id}/close/",
            data={
                "remaining_deadlines_checked": True,
                "handover_recorded": True,
                "client_notified": True,
                "materials_returned": True,
                "fees_recorded": True,
                "end_reason": "委托结束",
                "known_result": "两期已核销，后续未知保持未知",
            },
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(closed.status_code, 200, closed.content)
        prepared = self.client.post(
            f"/api/v1/matters/{self.matter_id}/archive/",
            data={"missing_items": ["签署版检验记录"], "summary": "客户目标与已知结果分开记录。"},
            content_type="application/json",
            **self.assistant,
        )
        self.assertEqual(prepared.status_code, 200, prepared.content)
        archive = prepared.json()["archive"]
        self.assertTrue(archive["catalog"])
        approved = self.client.post(
            f"/api/v1/matters/{self.matter_id}/archive/approve/",
            data={"record_version": archive["record_version"]},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(approved.status_code, 200, approved.content)
        self.assertTrue(approved.json()["archive_locked"])
        locked = self.host.upload(self.assistant, self.matter_id, "late.txt", "后到材料".encode(), "request-m5-late")
        self.assertEqual(locked.status_code, 403, locked.content)
        restarted = self.client.post(
            f"/api/v1/matters/{self.matter_id}/restart/",
            data={
                "scope": "继续核对履行",
                "instruction_authority": "客户本人",
                "authorization_basis": "新的书面委托",
            },
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(restarted.status_code, 201, restarted.content)
        self.assertTrue(restarted.json()["conflict_recheck"])
        self.assertEqual(restarted.json()["previous_matter_id"], self.matter_id)
        new_id = restarted.json()["matter"]["id"]
        self.assertEqual(restarted.json()["matter"]["status"], "conflict_pending")
        link = MatterRestart.objects.get(new_matter_id=new_id)
        self.assertEqual(link.previous_matter_id, self.matter_id)
        self.assertEqual((link.scope, link.instruction_authority, link.authorization_basis),
                         ("继续核对履行", "客户本人", "新的书面委托"))
        self.assertEqual(link.new_matter.scope, "")
        self.assertEqual(link.new_matter.authorization_basis, "")
        self.assertTrue(ArchiveRecord.objects.get(pk=link.previous_archive_id).locked)
        self.assertTrue(MatterStanding.objects.get(matter_id=self.matter_id).archive_locked)
        summaries = " ".join(AuditEvent.objects.values_list("summary", flat=True))
        self.assertNotIn("示例客户", summaries)
        self.assertNotIn("voucher.txt", summaries)
        self.assertNotIn("签署版检验记录", summaries)
        self.assertEqual(HandoverRecord.objects.filter(matter_id=self.matter_id).count(), 1)

    def post(self, suffix, data, status=200):
        path = suffix if suffix.startswith("/") else f"/api/v1/matters/{self.matter_id}/{suffix}/"
        result = self.client.post(path, data=data, content_type="application/json", **self.lawyer)
        self.assertEqual(result.status_code, status, result.content)
        return result.json()

    def sign(self, row, receiver, status=200):
        return self.post(f"/api/v1/handovers/{row['id']}/receive/", {
            "receiver_name": receiver, "record_version": row["record_version"],
        }, status)

    def handover(self, receiver=""):
        return self.post("handovers", {
            "kind": "transfer", "reason": "转所", "receiver_name": receiver,
        }, 201)["handovers"][-1]

    def close_data(self):
        return dict(remaining_deadlines_checked=True, handover_recorded=True, client_notified=True,
                    materials_returned=True, fees_recorded=True, end_reason="结束", known_result="尚未知晓")

    def close_case(self):
        self.sign(self.handover(), "档案员")
        self.post("close", self.close_data())

    def test_voucher_cannot_pay_two_installments(self):
        first, second = [self.add_obligation(label)["created_id"] for label in ("首期", "第二期")]
        voucher = self.upload_voucher("review-first-payment")
        self.attach_and_writeoff(first, voucher)
        self.post(f"/api/v1/performance/{second}/voucher/", {
            "record_version": 1, "voucher_material_id": voucher,
        }, 409)
        self.assertEqual(self.standing()["amounts"]["remaining_unverified"], "300000.00")
        self.assertEqual(self.standing()["performance_status"], "pending_verify")
        self.assertEqual(self.attach_and_writeoff(second, self.upload_voucher("review-second-payment"))["performance_status"], "paid")

    def test_partial_schedule_and_currency(self):
        self.post("standing", {"settlement_amount": "600000", "record_version": self.standing()["record_version"]})
        self.assertEqual(self.standing()["amounts"]["remaining_unverified"], "600000.00")
        first = self.add_obligation("首期")["created_id"]
        after = self.attach_and_writeoff(first, self.upload_voucher("review-first-voucher"))
        self.assertEqual(after["performance_status"], "pending_verify")
        self.assertEqual(after["amounts"]["remaining_unverified"], "300000.00")
        self.sign(self.handover(), "档案员")
        self.post("close", self.close_data(), 400)
        self.post("performance", {"label": "第二期", "amount": "300001"}, 400)
        self.post("performance", {"label": "美元", "amount": "100", "currency": "USD"}, 400)
        self.post("standing", {"settlement_amount": "100", "record_version": after["record_version"]}, 409)
        self.post("standing", {"settlement_amount": "100", "record_version": self.standing()["record_version"]}, 400)
        second = self.add_obligation("第二期")["created_id"]
        self.assertEqual(self.attach_and_writeoff(second, self.upload_voucher("review-final-voucher"))["performance_status"], "paid")
        self.post("standing", {"settlement_amount": "700000", "record_version": self.standing()["record_version"]})
        self.assertEqual(self.standing()["performance_status"], "pending_verify")
        self.post("close", self.close_data(), 400)

    def test_mixed_handover_reminders_and_explicit_receipt(self):
        first = self.handover()
        second = self.handover("执行组")
        self.assertEqual(second["status"], "unclaimed")
        for name in ("", "接手人"):
            self.sign(first, name, 400)
        self.sign(second, "执行组")
        self.post("close", self.close_data(), 400)
        def reminders():
            board = self.client.get("/api/v1/workbench/", **self.lawyer).json()
            return [row for row in board["unclaimed"] if row.get("kind") == "handover"]
        self.assertEqual(len(reminders()), 1)
        self.sign(first, "归档组")
        self.assertFalse(reminders())
        self.post("close", dict(self.close_data(), client_notified=False), 400)
        self.post("close", dict(self.close_data(), deadline_versions={"100": 1}), 409)
        self.post("close", dict(self.close_data(), deadline_versions={}))

    def test_archive_refresh_preserves_draft_and_requires_current_catalog(self):
        self.close_case()
        draft = self.post("archive", {"summary": "人工摘要", "missing_items": ["签章页"]})["archive"]
        version = {"record_version": draft["record_version"]}
        mid = self.upload_voucher("review-after-prepare")
        self.post("archive/approve", version, 409)
        self.post("archive", {"missing_items": []}, 409)
        refreshed = self.post("archive", version)["archive"]
        self.assertEqual(refreshed["summary"], "人工摘要")
        self.assertEqual(refreshed["missing_items"], ["签章页"])
        self.assertIn(mid, [x["id"] for x in refreshed["catalog"]])
        self.post("archive", version, 409)
        self.post("archive/approve", version, 409)
        self.post("archive/approve", {"record_version": refreshed["record_version"]})
        self.post("archive", {}, 403)

    def test_locked_archive_blocks_pending_transcript_and_existing_deadline(self):
        from tests.integration import test_m4_hearing as hearing
        hid, _ = hearing.M4HearingTests.open_hearing(self, allow_filing=True)
        url = f"/api/v1/hearings/{hid}/"
        response = self.client.post(url + "transcript/", {
            "request_id": "review-pending-transcript", "file": SimpleUploadedFile("waiting.txt", b"pending"),
        }, **self.assistant)
        self.assertEqual(response.status_code, 200)
        pending = response.json()["transcript"]
        deadline = self.post("deadlines", {"trigger_event": "交接期限", "start_known": False}, 201)
        self.sign(self.handover(), "档案员")
        self.post("close", self.close_data(), 409)
        check = self.client.get(f"/api/v1/matters/{self.matter_id}/close-check/", **self.lawyer).json()
        versions = {str(row["id"]): row["record_version"] for row in check["remaining_deadlines"]}
        self.assertIn(str(deadline["id"]), versions)
        self.post("close", dict(self.close_data(), deadline_versions=versions))
        version = self.post("archive", {})["archive"]["record_version"]
        self.post("archive/approve", {"record_version": version})
        self.post(url + "file/", {"filing_id": pending["id"]}, 403)
        self.assertEqual(MaterialRecord.objects.get(pk=pending["material_id"]).state, MaterialRecord.PENDING_FILING)
        self.post(f"/api/v1/deadlines/{deadline['id']}/verify/", {
            "record_version": deadline["record_version"], "start_known": True,
            "official_due_date": (timezone.localdate() + timedelta(days=1)).isoformat(),
        }, 403)
