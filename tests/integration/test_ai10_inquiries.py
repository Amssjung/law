"""V09、V11。验证原文、转述、人工复验和正式业务记录之间的边界。"""
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import AuditEvent, Device
from apps.practice import inquiries, worker
from apps.practice.models import (
    AuthorizationScope, DecisionRecord, FactStatement, InquiryEvent, MaterialPage, MatterStanding,
    ReviewMemory, SkillRun,
)
from tests.integration.test_m7_ops import material_host

SOURCE = "合同号：HT-10，付款方尚未付款。"
PROOF = "合同号：HT-10，银行回单记载已到账。"


@override_settings(MODEL_BACKEND="off")
class InquiryTests(TestCase):
    def setUp(self):
        self.host = material_host(self)
        self.mid, self.headers = self.host.filed_matter()
        self.lawyer = self.host.auth("demo-lawyer")
        self.base = f"/api/v1/matters/{self.mid}/"

    def upload(self, text, previous=None):
        response = self.host.upload(self.headers, self.mid, "虚构材料.txt", text.encode(),
                                    str(uuid4()), supersedes_id=previous)
        self.assertEqual(response.status_code, 201, response.content[:180])
        worker.process_pending()
        return response.json()["id"]

    def read(self, headers=None):
        response = self.client.get(self.base + "volume-review/", **(headers or self.headers))
        self.assertEqual(response.status_code, 200, response.content[:180])
        return response.json()["inquiries"]

    def post(self, view, kind, *, headers=None, status=200, index=0, **data):
        item = view["items"][index]
        body = dict(key=item["key"], revision=item["revision"], basis=view["basis"], kind=kind, **data)
        res = self.client.post(self.base + "inquiries/", data=body, content_type="application/json",
                               **(headers or self.headers))
        self.assertEqual(res.status_code, status, res.content[:180])
        self.assertEqual(res["Cache-Control"], "no-store")
        if status != 200:
            self.assertEqual(set(res.json()), {"detail"})
            return
        return res.json()["inquiries"]

    def proof(self, text=PROOF, *, kind="other", confirm=True, body=None):
        mid = self.upload(text)
        res = self.client.post(self.base + "facts/", data=dict(fact_type=kind, body=body or text,
                               source_material_id=mid, source_page=1), content_type="application/json", **self.headers)
        self.assertEqual(res.status_code, 201, res.content[:180])
        fact = res.json()
        if confirm:
            res = self.client.post(f"/api/v1/facts/{fact['id']}/confirm/", data={"record_version": fact["record_version"]},
                                   content_type="application/json", **self.lawyer)
            self.assertEqual(res.status_code, 200, res.content[:180])
        return mid, fact["id"]

    def test_no_clue_no_question_or_motive(self):
        self.upload("合同号：HT-10，是否未付款？\n合同号：HT-11，已付款。")
        self.assertFalse(self.read()["items"])
        self.assertFalse(InquiryEvent.objects.exists())

    def test_hypothesis_stays_hypothesis_across_roles_and_new_lead(self):
        self.upload(SOURCE)
        view = self.read()
        item = view["items"][0]
        self.assertIn("资金周转", item["hypothesis"])
        self.assertEqual(item["sources"][0]["quote"], SOURCE)
        self.assertTrue(item["missing"] and item["alternate"] and item["impact"])
        first = self.post(view, "relay", parent=0)
        parent = first["items"][0]["events"][0]["id"]
        second = self.post(first, "relay", parent=parent, headers=self.lawyer)
        events = second["items"][0]["events"]
        self.assertNotEqual(events[0]["actor"], events[1]["actor"])
        self.assertEqual(events[1]["parent"], parent)
        self.assertTrue(all(e["body"].startswith("推测") and "仍是假设" in e["label"] for e in events))
        third = self.post(second, "client", body="客户说对方资金紧张", headers=self.lawyer)
        self.assertIn("由谁", third["items"][0]["question"])
        self.assertIn("待核", third["items"][0]["events"][-1]["label"])
        self.assertFalse(FactStatement.objects.exists() or ReviewMemory.objects.exists() or SkillRun.objects.exists())
        self.assertFalse(AuditEvent.objects.filter(summary__contains="资金紧张").exists())

    def test_conflict_cannot_be_dismissed_and_mild_hint_can(self):
        self.upload(SOURCE + "\n合同号：HT-10，已付款。\n合同号：HT-20，，已签署。")
        view = self.read()
        conflict, mild = view["items"][0], view["items"][-1]
        self.assertEqual(conflict["level"], "反对直接采信")
        self.assertEqual(len(conflict["sources"]), 2)
        self.assertFalse(conflict["hypothesis"])
        self.post(view, "defer", status=400)
        self.assertEqual(mild["level"], "轻微提示")
        updated = self.post(view, "defer", index=-1)
        self.assertEqual(updated["items"][0]["revision"], 0)
        self.assertIn("暂缓", updated["items"][-1]["change"])

    def test_party_divergence_asks_about_authority(self):
        self.upload("合同号：HT-11，签约方：甲公司。合同号：HT-11，收款方：乙公司。")
        view = self.read()
        self.assertEqual(view["items"][0]["level"], "争议意见")
        self.assertIn("受托", view["items"][0]["hypothesis"])
        after = self.post(view, "client", body="客户转述双方受同一人控制")
        self.assertIn("谁授权谁", after["items"][0]["question"])
        self.assertFalse(FactStatement.objects.exists())

    def test_recheck_requires_independent_current_record_and_lawyer(self):
        self.upload(SOURCE)
        before = self.post(self.read(), "lead", body="有补充回单，待查")
        material, fid = self.proof()
        data = dict(body="回单仅支持该笔到账，其他问题未定", fact=fid, fact_version=2)
        self.post(before, "verify", headers=self.lawyer, status=409, **data)
        current = self.read()
        self.assertEqual(current["items"][0]["level"], "反对直接采信")
        self.assertEqual(current["items"][1]["key"], before["items"][0]["key"])
        self.assertEqual(current["items"][1]["proofs"][0]["id"], fid)
        data["index"] = 1
        self.post(current, "verify", status=403, **data)
        self.post(current, "verify", headers=self.lawyer, status=409, **dict(data, fact_version=1))
        result = self.post(current, "verify", headers=self.lawyer, **data)["items"][1]
        self.assertIn("已复验", result["change"])
        self.assertEqual(result["current_proof"]["quote"], PROOF)
        self.assertIn("余额", result["unchanged"])
        self.assertTrue(result["hypothesis"].startswith("推测"))
        self.assertEqual(FactStatement.objects.get().body, PROOF)
        self.assertFalse(DecisionRecord.objects.exists())
        MaterialPage.objects.filter(material_id=material).update(text="该回单已更正。")
        changed = self.read()["items"][0]
        self.assertIn("重新核实", changed["change"])
        self.assertFalse(changed["proofs"])

    def test_unconfirmed_claim_partial_wrong_trade_or_question_is_not_proof(self):
        self.upload(SOURCE)
        self.proof(confirm=False)
        self.proof("合同号：HT-10，客户提供的收据上记载已到账。", kind="client_claim")
        self.proof("合同号：HT-10，律师转述已到账。")
        self.proof(PROOF.replace("HT-10", "HT-99"))
        self.proof("合同号：HT-10，是否已到账？")
        self.proof("合同号：HT-10，已到账但随即退回。", body="合同号：HT-10，已到账")
        self.assertFalse(any(item["proofs"] for item in self.read()["items"]))

    def test_repeated_sentence_on_another_document_is_not_an_independent_basis(self):
        self.upload(SOURCE)
        self.proof(SOURCE + "附件标题。", body=SOURCE)
        self.assertTrue(self.read()["items"])
        self.assertFalse(any(item["proofs"] for item in self.read()["items"]))

    def test_relay_cannot_point_at_another_question(self):
        self.upload(SOURCE + "合同号：HT-20，付款方尚未付款。")
        view = self.post(self.read(), "relay", parent=0)
        self.post(view, "relay", index=1, parent=view["items"][0]["events"][0]["id"], status=409)
        self.assertEqual(InquiryEvent.objects.count(), 1)

    def test_later_statement_reopens_verified_opinion_without_changing_fact(self):
        self.upload(SOURCE)
        self.post(self.read(), "lead", body="已找到回单")
        _, fid = self.proof()
        view = self.post(self.read(), "verify", index=1, headers=self.lawyer, fact=fid,
                         fact_version=2, body="只证明回单记载")
        updated = self.post(view, "client", index=1, body="客户称系受托代付")["items"][1]
        self.assertIsNone(updated["current_proof"])
        self.assertIn("重新核实", updated["change"])
        self.assertIn("授权", updated["question"])
        self.assertEqual(FactStatement.objects.get().record_version, 2)

    def test_source_change_rejects_old_topic_and_removes_history(self):
        mid = self.upload(SOURCE)
        view = self.post(self.read(), "client", body="私人测试陈述")
        self.upload("合同号：HT-10，已付款。", mid)
        self.post(view, "relay", parent=0, status=409)
        self.assertFalse(self.read()["items"])

    def test_stale_reply_and_forged_promotion_rejected(self):
        self.upload(SOURCE)
        initial = self.read()
        updated = self.post(initial, "lead", body="查原件")
        self.post(initial, "lead", body="重复", status=409)
        self.post(updated, "relay", parent=0, body="变成事实", status=400)
        self.post(updated, "verify", fact=1, fact_version=1, body="已确认", headers=self.lawyer, status=409)
        self.post(updated, "relay", parent=updated["items"][0]["events"][0]["id"], status=409)
        self.post(updated, "client", body="  ", status=400)
        self.assertEqual(InquiryEvent.objects.count(), 1)

    def test_revocation_and_archive_block_writes(self):
        self.upload(SOURCE)
        view = self.read()
        other = self.host.auth("demo-other-lawyer")
        self.post(view, "lead", body="越权", headers=other, status=404)
        MatterStanding.objects.update_or_create(matter_id=self.mid, defaults={"archive_locked": True})
        self.post(view, "lead", body="锁定", status=403)
        AuthorizationScope.objects.filter(matter_id=self.mid, user__username="demo-assistant").update(revoked_at=timezone.now())
        self.post(view, "lead", body="无权", status=404)
        self.assertFalse(InquiryEvent.objects.exists())

    def test_two_dates_preserve_both_roles_originals(self):
        self.upload("2026-03-02 第二批货物发出。")
        self.upload("2026-03-05 第二批货物发出。")
        item, = self.read()["items"]
        self.assertEqual(item["kind"], "同批次动作日期不一")
        self.assertEqual(len(item["sources"]), 2)
        self.assertFalse(item["hypothesis"])

    def test_mid_submit_change_rolls_back_reply_and_audit(self):
        mid = self.upload(SOURCE)
        view = self.read()
        original = inquiries.submit

        def changed(*args):
            original(*args)
            MaterialPage.objects.filter(material_id=mid).update(text="原文已变化")

        with patch.object(inquiries, "submit", side_effect=changed):
            self.post(view, "client", body="不应保留", status=409)
        self.assertFalse(InquiryEvent.objects.exists())
        self.assertFalse(AuditEvent.objects.filter(action="inquiry.client").exists())

    def test_final_auth_failure_rolls_back_reply(self):
        self.upload(SOURCE)
        view = self.read()
        original = inquiries.submit

        def revoked(*args):
            original(*args)
            Device.objects.filter(user__username="demo-assistant").update(enabled=False)

        with patch.object(inquiries, "submit", side_effect=revoked):
            self.post(view, "lead", body="不应保留", status=404)
        self.assertFalse(InquiryEvent.objects.exists())
        self.assertFalse(AuditEvent.objects.filter(action="inquiry.lead").exists())
