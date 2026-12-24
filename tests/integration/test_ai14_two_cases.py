"""同一合成业务链贯穿两案。通过现有接口推进，单独保留人工独立验收。"""
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.accounts.models import User
from apps.practice.models import CaseCard, SigningAuthorization, WorkTask
from tests.integration import test_m4_hearing as hearing, test_m5_fulfillment as payment, test_m6_cards as cards
from tests.integration.test_ai11_documents import Work


@override_settings(MODEL_BACKEND="fixture")
class TwoCases(Work, TestCase):
    def test_receipt_hearing_settlement_archive_reuse_and_withdrawal(self):
        self.prepare()
        self.addCleanup(hearing.reset_live_sessions)
        self.post(f"{self.base}/reconcile", 400, **self.amounts)
        balance = self.reconcile()
        self.assertEqual(balance["amount"], "700000.00")
        self.act(self.start(instruction="可以谈"), purpose="sign")
        self.post(self.route + "/approve", 400, record_version=self.plan["record_version"])
        self.assertFalse(SigningAuthorization.objects.exists())

        court = hearing.M4HearingTests(methodName="test_six_permission_modes")
        court.client, court.host, court.matter_id = self.client, self.host, self.mid
        court.assistant, court.lawyer = self.headers, self.lawyer
        sources = court.upload_pack()
        hid, opened = court.open_hearing(allow_filing=True)
        self.assertEqual(opened.status_code, 200)
        court.add_pack(hid, sources["email-damage.txt"], 2)
        court.add_pack(hid, sources["delivery-receipt.txt"], 3)
        url = f"/api/v1/hearings/{hid}/"
        prompt = self.client.post(url + "utterances/", {**hearing.live_fields(opened), "speaker": "买方代理人", "body": "第二批货我们从来没收到。"},
                                  content_type="application/json", **self.lawyer)
        self.assertEqual(prompt.json()["prompt"]["citations"], ["证据 7 第 2 页", "证据 4 第 3 页"])
        transcript = self.client.post(url + "transcript/", {
            "request_id": "synthetic-ai14-transcript", "file": SimpleUploadedFile("review.txt", b"reviewed sample"),
        }, **self.headers).json()["transcript"]
        self.assertEqual(self.client.get(f"/api/v1/materials/{transcript['material_id']}/", **self.lawyer).status_code, 404)
        self.assertEqual(self.client.post(url + "file/", {"filing_id": transcript["id"]},
                                          content_type="application/json", **self.lawyer).status_code, 200)
        self.assertEqual(self.client.post(url + "close/", content_type="application/json", **self.lawyer).status_code, 200)
        print("首案归属未定不抵扣，确认后余额 70 万。协商未授予签约权。庭审命中两处，笔录经审核入卷。")

        self.approve(self.act(self.start("尚欠70万元。协商分两期支付60万元。", balance["id"])))
        work = payment.M5FulfillmentTests(methodName="test_first_installment_leaves_second_pending")
        work.client, work.host, work.matter_id = self.client, self.host, self.mid
        work.assistant, work.lawyer = self.headers, self.lawyer
        first, second = [work.add_obligation(name)["created_id"] for name in ("首期", "第二期")]
        partial = work.attach_and_writeoff(first, work.upload_voucher("ai14-payment-first"))
        self.assertEqual(partial["amounts"]["remaining_unverified"], "300000.00")
        self.assertEqual(partial["amounts"]["settlement_amount"], "600000.00")
        paid = work.attach_and_writeoff(second, work.upload_voucher("ai14-payment-second"))
        self.assertEqual(paid["performance_status"], "paid")
        signed = self.host.upload(self.headers, self.mid, "inspection-signed.txt",
                                  (cards.FIXTURES / "inspection-signed.txt").read_bytes(), "ai14-inspection-copy")
        self.assertEqual(signed.status_code, 201)
        call_command("run_worker", "--once")
        self.post(f"{self.base}/issues", 201, title="检验报告是否对应批次")
        work.close_case()
        archive = self.post(f"{self.base}/archive", missing_items=[], summary="核对签署版和批次。")["archive"]
        approved = work.post("archive/approve", {"record_version": archive["record_version"]})
        self.assertTrue(approved["archive_locked"])
        print("首案两期独立凭证，首期后 30 万待核，第二期后付清，移交签收、结案及归档锁定。")

        reuse = cards.M6CardTests(methodName="test_archive_without_publish_stays_closed_to_other_team")
        reuse.client, reuse.host, reuse.old_id = self.client, self.host, self.mid
        reuse.lawyer, reuse.reviewer = self.lawyer, self.host.auth("demo-reviewer")
        reuse.other = self.host.auth("demo-other-lawyer")
        reuse.colleague = User.objects.get(username="demo-other-colleague")
        new = reuse.file_other_matter()
        self.assertEqual(self.client.get(f"/api/v1/{self.base}/", **reuse.other).status_code, 404)

        def search():
            result = self.client.post(f"/api/v1/matters/{new}/analogous/", {}, content_type="application/json", **reuse.other)
            self.assertEqual(result.status_code, 200)
            self.assertNotIn("示例客户", result.content.decode())
            return result.json()["results"]

        self.assertEqual(search(), [])
        question = "请核对完整签署页与批次号。"
        card = reuse.publish_card(suggested_questions=[question])
        self.assertEqual(len(search()), 1)
        path = f"/api/v1/cards/{card['id']}/"
        for status in (201, 200):
            result = self.client.post(path + "adopt/", {"matter_id": new, "card_version": card["version"],
                                                       "question": question}, content_type="application/json", **reuse.other)
            self.assertEqual(result.status_code, status)
        self.assertEqual(WorkTask.objects.filter(matter_id=new, kind=WorkTask.CARD_FOLLOWUP).count(), 1)
        current = CaseCard.objects.get(pk=card["id"])
        self.assertEqual(self.client.post(path + "withdraw/", {"record_version": current.record_version},
                                          content_type="application/json", **reuse.reviewer).status_code, 200)
        self.assertEqual(search(), [])
        self.assertEqual(self.client.get(path, **reuse.other).status_code, 404)
        desk = self.client.get("/api/v1/workbench/", **reuse.other).json()["followups"]
        self.assertTrue(any(i["matter_id"] == new and "card_review" in i["reasons"] for i in desk["items"]))
        print("第二案无旧卷权限，发布前无匹配，重复采用只建一条任务，撤卡后旧链接失效并提示复核。")
