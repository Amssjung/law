"""V05/V06。首轮阅卷不依赖模型、向量排名或历史报告。"""
import os
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import Device
from apps.practice import reading_rules, volume_review, worker
from apps.practice.models import AuthorizationScope, FactStatement, MaterialPage, MaterialRecord, SkillRun
from scripts.ai0.corpus import snapshot
from tests.integration.test_ai3_coverage import volume
from tests.integration.test_ai4_provenance import Scenario
from tests.integration.test_m7_ops import material_host


class VolumeTests(TestCase):
    def setUp(self):
        self.host = material_host(self)
        self.mid, self.headers = self.host.filed_matter()
        self.path = f"/api/v1/matters/{self.mid}/volume-review/"

    def read(self, status=200):
        response = self.client.get(self.path, **self.headers)
        self.assertEqual(response.status_code, status, response.content[:240])
        self.assertEqual(response["Cache-Control"], "no-store")
        if status != 200:
            self.assertEqual(set(response.json()), {"detail"})
        return response.json()

    def upload(self, name, data, previous=None):
        result = self.host.upload(self.headers, self.mid, name, data, f"ai6-{name}-{previous}", previous)
        self.assertEqual(result.status_code, 201)
        with patch.dict(os.environ, LAW_OCR_PYTHON=""):
            worker.process_pending()
        return MaterialRecord.objects.get(pk=result.json()["id"])

    def test_real_pdf_repair_and_missing(self):
        original = self.upload("volume.pdf", volume())
        result = self.read()
        self.assertFalse(result["complete"])
        self.assertEqual(result["scanned"], 97)
        self.assertEqual([p["page"] for p in result["pages"] if p["reason"]], [17, 41, 66])
        self.assertEqual(result["pages"][65]["continuation"], 65)
        fixed = self.upload("volume.pdf", volume(repaired=True), original.pk)
        result = self.read()
        self.assertTrue(result["complete"])
        self.assertEqual(result["scanned"], 100)
        self.assertEqual(sum(p["reused"] for p in result["pages"]), 97)
        self.assertEqual({p["version"] for p in result["pages"]}, {2})
        fixed.pages.filter(page_number=3).delete()
        result = self.read()
        self.assertEqual(result["pages"][2]["reason"], "缺页")
        self.assertFalse(result["complete"])

    def test_last_page_opposite_and_two_page_ones(self):
        pages, gaps = snapshot()
        # 独立的解析层样本。真实 PDF 与修复路径由上一用例覆盖。
        from apps.practice.models import PotentialMatter
        matter = PotentialMatter.objects.get(pk=self.mid)
        docs = {letter: MaterialRecord.objects.create(
            firm=matter.firm, matter=matter, original_name=letter + ".pdf", content_type="application/pdf",
            state=MaterialRecord.HELD, parse_status=MaterialRecord.PARSE_PARSED, expected_pages=50,
        ) for letter in "AB"}
        for letter, doc in docs.items():
            rows = [MaterialPage(material=doc, page_number=n) for n in range(1, 51)]
            for page in rows:
                key = f"{letter}{page.page_number:02}-v1"
                page.text = pages.get(key, "")
                if key in gaps or not page.text:
                    page.status = MaterialPage.NEEDS_CHECK
                    page.inspection = {"reason": "scan", "ocr": {"text": "不可用的候选文本"}}
            MaterialPage.objects.bulk_create(rows)
        report = self.read()
        self.assertEqual(report["scanned"], 97)
        self.assertNotIn("不可用的候选文本", str(report))
        pairs = {row["kind"]: [(report["excerpts"][v["index"]]["material_id"],
                               report["excerpts"][v["index"]]["page"]) for v in row["variants"]]
                 for row in report["differences"]}
        for kind, a, b in [("送达日期", 1, 1), ("付款表述", 17, 50), ("收货数量", 30, 32)]:
            self.assertEqual(pairs[kind], [(docs["A"].pk, a), (docs["B"].pk, b)])
        self.assertEqual(len(pairs), 3)
        for row in report["excerpts"]:
            text = MaterialPage.objects.get(material_id=row["material_id"], page_number=row["page"]).text
            self.assertTrue(text[row["offset"]:].startswith(row["quote"]))
        self.assertFalse(SkillRun.objects.exists())
        self.assertFalse(FactStatement.objects.exists())

    def test_same_name_roles_contracts_partial_dates_and_invalid_dates(self):
        self.upload("one.txt", "合同号：HT-01，签约方：示例客户。2026-06-08 签约。2月29日付款。".encode())
        self.upload("two.txt", "合同号：HT-01，收款方：乙公司。合同号：HT-01，开票方：丙公司。".encode())
        self.upload("three.txt", "合同号：HT-02，收款方：示例客户。2026年2月30日。2025年1月5日交货。".encode())
        report = self.read()
        gap, = report["differences"]
        self.assertEqual(gap["anchor"], "合同号：HT-01")
        self.assertEqual(len(gap["variants"]), 3)
        self.assertIn("委托收款", gap["question"])
        self.assertEqual([e["iso"] for e in report["timeline"]], ["2025-01-05", "2026-06-08", None, None])
        self.assertIn("日期无效", report["timeline"][-1]["label"])
        self.assertTrue(report["complete"])

    def test_unreadable_pending_and_restricted(self):
        self.assertFalse(self.read()["complete"])
        doc = self.upload("one.txt", "签约方：甲方。".encode())
        doc.parse_status = MaterialRecord.PARSE_PENDING
        doc.save()
        report = self.read()
        self.assertFalse(report["excerpts"])
        self.assertFalse(report["complete"])
        doc.state = MaterialRecord.REVOKED
        doc.save()
        self.assertFalse(self.read()["files"])
        self.headers = self.host.auth("demo-reviewer")
        self.read(404)

    def test_change_during_scan_discards_entire_report(self):
        doc = self.upload("one.txt", "云舟项目尾款已经付清。".encode())
        original = reading_rules.scan

        def race(action, status):
            def scan(*args):
                report = original(*args)
                action()
                return report
            with patch.object(reading_rules, "scan", side_effect=scan):
                self.read(status)

        race(lambda: doc.pages.update(text="云舟未到账。"), 409)
        race(lambda: Device.objects.filter(user__username="demo-assistant").update(enabled=False), 404)
        Device.objects.filter(user__username="demo-assistant").update(enabled=True)
        race(lambda: AuthorizationScope.objects.filter(matter_id=self.mid).update(revoked_at=timezone.now()), 404)

    def test_limits_and_legacy_pdf(self):
        doc = self.upload("four.pdf", volume(4))
        with patch.object(volume_review, "MAX_PAGES", 3):
            self.read(422)
        with patch.object(volume_review, "MAX_CHARS", 1):
            self.read(422)
        doc.expected_pages = None
        doc.save()
        self.assertEqual(self.read()["scanned"], 0)
        doc.expected_pages = 4
        doc.save()
        doc.pages.update(text="签约方：甲公司。")
        with patch.object(reading_rules, "MAX_EXCERPTS", 2):
            report = self.read()
            self.assertFalse(report["complete"])
            self.assertEqual(report["scanned"], 2)
            self.assertIn("超限", report["pages"][3]["reason"])


@override_settings(MODEL_BACKEND="fixture")
class AmountTests(Scenario, TestCase):
    def test_statement_receipt_balance_and_independent_settlement(self):
        self.prepare()

        def amounts():
            return {r["label"]: r["amount"] for r in self.get("volume-review")["amounts"]}

        self.assertEqual(amounts(), {"客户陈述": "800000.00", "收入归属待核": "100000.00"})
        self.reconcile()
        self.assertEqual(amounts()["有效核算余额"], "700000.00")
        from tests.integration.test_m5_fulfillment import M5FulfillmentTests
        host = M5FulfillmentTests(methodName="test_first_installment_leaves_second_pending")
        host.host, host.matter_id, host.client = self.host, self.mid, self.client
        host.assistant, host.lawyer = self.headers, self.host.auth("demo-lawyer")
        self.post(f"{self.base}/standing", record_version=self.get("standing")["record_version"],
                  settlement_amount="600000.00")
        first = host.add_obligation("首期")
        host.add_obligation("次期")
        host.attach_and_writeoff(first["created_id"], host.upload_voucher("ai6-voucher-01"))
        self.attribute(self.receipt, "unverified")
        self.assertEqual(amounts(), {"客户陈述": "800000.00", "收入归属待核": "100000.00",
                                     "和解金额": "600000.00", "剩余待核款": "300000.00"})


class RuleTests(SimpleTestCase):
    def test_uncertain_template_and_different_currency(self):
        text = "北浦项目是否已付清？北浦项目尚未付清。北浦项目尾款为12万元。北浦项目尾款为12万美元。"
        report = reading_rules.scan([dict(material_id=2, version=3, page=9, reason="", text=text)], ())
        gap, = report["differences"]
        self.assertEqual(gap["kind"], "金额")
        self.assertEqual([r["value"] for r in gap["variants"]], ["120000.00 CNY", "120000.00 USD"])
        self.assertTrue(report["excerpts"][0]["uncertain"])

    def test_long_line_and_template_are_never_structured_as_proof(self):
        text = "甲" * 598 + "未付清80000元。" + "北浦项目已付清，仅供参考。北浦项目未付清。"
        pages = [dict(material_id=4, version=1, page=8, reason="", text=text)]
        report = reading_rules.scan(pages, ())
        self.assertTrue(pages[0]["long_line"])
        self.assertTrue(any("未付清80000元" in row["quote"] for row in report["excerpts"]))
        self.assertFalse(report["differences"])
        self.assertFalse(any(f["kind"] == "金额" for row in report["excerpts"] for f in row["fields"]))

    def test_named_roles_in_prose_require_verification(self):
        row = reading_rules.extract("合同由甲公司签订，乙公司收款，丙公司开票。", ())
        self.assertEqual([r["name"] for r in row["roles"]], ["甲公司", "乙公司", "丙公司"])
        self.assertEqual(len(reading_rules.compare([row])[0]), 1)

    def test_beyond_retrieval_window_and_exact_offsets(self):
        text = "无关内容。" * 14000 + "北浦项目已经付清。\n   北浦项目尚未付清。"
        report = reading_rules.scan([dict(material_id=4, version=1, page=5, reason="", text=text)], ())
        self.assertEqual(len(report["differences"]), 1)
        self.assertEqual(len(report["excerpts"]), 2)
        for row in report["excerpts"]:
            self.assertTrue(text[row["offset"]:].startswith(row["quote"]))
