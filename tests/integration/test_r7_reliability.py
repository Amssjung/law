"""虚构材料与授权边界回归，包含实际设备会话和并发清场。"""
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.sessions.models import Session as WebSession
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings

from apps.accounts.models import DeviceSession, User
from apps.core.backup import create_backup
from apps.practice import draft_checks, hearing_live, hearing_search, parse
from apps.practice.models import DecisionRecord, HearingRecord, LegalEdition, MaterialPage
from tests.integration import test_m4_hearing as m4
from tests.integration.test_ai7_legal import PATH, Setup
from tests.integration.test_ai12_hearing import QUERY, Session
from tests.integration.test_m7_ops import isolated_restore
from tests.integration.test_r6_legal import encoded, volume


class ReliabilityTests(SimpleTestCase):
    def test_order_amount_currency_and_original_offset(self):
        first = "订单 KP-108 已付款10元。"
        second = "订单 KP-109 已付款20万美元。"
        pages = [dict(material_id=1, version=1, page_number=1, name="订单", locator="第1页", text=first + second)]
        for query in ("KP-108 付款20万美元", "KP-108 付款10万元", "KP-109 付款20万欧元"):
            with self.subTest(query=query):
                self.assertFalse(hearing_search.matches(query, pages))
        result = hearing_search.matches("KP-109 付款20万美元", pages)
        self.assertEqual([(r["offset"], r["quote"]) for r in result], [(len(first), second)])

    def test_currency_codes_are_not_order_numbers(self):
        for prefix, suffix in (("USD", "美元"), ("EUR", "欧元"), ("人民币", "元"), ("HKD", "港元")):
            text = f"订单 KP-108 已付款 {prefix} 10,000.00。"
            page = dict(material_id=1, version=1, page_number=1, name="表", locator="1", text=text)
            for query in (f"KP-108 付款1万{suffix}", f"KP-108 {prefix} 10000"):
                with self.subTest(prefix=prefix, query=query):
                    hits = hearing_search.matches(query, [page])
                    self.assertEqual([row["quote"] for row in hits], [text])
            self.assertFalse(hearing_search.matches(f"KP-109 付款10000{suffix}", [page]))

    def test_distinct_orders_never_share_a_quote(self):
        clause = "KP-108 未付款。"
        page = dict(material_id=1, version=1, page_number=1, name="表", locator="1",
                    text=clause + "KP-109 已付款。")
        row, = hearing_search.matches("KP-108 付款", [page])
        self.assertTrue(row["caution"])
        self.assertEqual(row["quote"], clause)
        page["text"] = "KP-108 已付款，KP-109 未付款10元。"
        self.assertFalse(hearing_search.matches("KP-108 付款10元", [page]))

    def test_instruction_amount_and_authority(self):
        body = "分十二期支付USD 100。"

        def errors(instruction, text=body):
            decision = SimpleNamespace(status=DecisionRecord.APPROVED, approved_body=text,
                                       client_instruction=instruction, lawyer_opinion="")
            return draft_checks.inspect_terms(decision, text, None)[0]

        for instruction in ("分12期支付EUR 100。", "分十二期支付USD 101。", "暂缓签署", "无权代签"):
            with self.subTest(instruction=instruction):
                self.assertTrue(errors(instruction))
        self.assertTrue(errors("支付100元", "支付100元，另付100美元。"))
        self.assertTrue(errors("支付10万", "支付10元。"))
        self.assertTrue(errors("支付100美元", "支付USD 100元。"))
        self.assertTrue(errors("支付10元", "支付10元，再付10元。"))
        self.assertEqual(errors("支付人民币1.5万元", "支付15,000.00元。"), [])
        self.assertEqual(errors("分12期支付100美元。"), [])
        self.assertFalse(draft_checks.periods("第十二期付款"))

    def test_ocr_protocol_fails_closed(self):
        key = "apps.practice.parse.subprocess.run"
        for item in ({"text": "A", "score": True}, {"text": "A", "score": 0.98, "other": "x"},
                     {"text": "x" * 50001, "score": 1}, {"text": "\ud800", "score": 0.99}):
            page = parse._page(1, reason="scan", ocr={"text": "old"})
            with patch.dict("os.environ", LAW_OCR_PYTHON=str(Path(__file__).resolve())), patch(key) as run:
                run.return_value.stdout = json.dumps({"1": item}).encode()
                parse._recognize(b"", [page])
            self.assertEqual(page.inspection.get("reason"), "ocr_error")
            self.assertNotIn("ocr", page.inspection)

    def test_ocr_duplicate_or_unsolicited_page_is_not_a_candidate(self):
        valid = b'{"text":"x","score":1}'
        for response in (b'{"1":' + valid + b',"1":' + valid + b'}',
                         b'{"1":' + valid + b',"2":' + valid + b'}',
                         b'{"1":{"text":"x","score":1,"score":0}}'):
            page = parse._page(1, reason="scan")
            with patch.dict("os.environ", LAW_OCR_PYTHON=str(Path(__file__).resolve())), patch(
                    "apps.practice.parse.subprocess.run") as run:
                run.return_value.stdout = response
                parse._recognize(b"", [page])
            self.assertEqual(page.inspection, {"reason": "ocr_error"})

    def test_ambiguous_units_stay_unverified(self):
        for table in ("单元 | 金额\n甲 | 100", "金额 USD | 金额 CNY\n100 | 700", "金额（万元） | 金额（元）\n1 | 20"):
            with self.subTest(table=table):
                page, = parse.extract_pages(table.encode(), "text/plain")
                self.assertEqual(page.inspection["reason"], "unit")
                self.assertEqual(page.status, MaterialPage.NEEDS_CHECK)

    def test_concurrent_wipe_cannot_resurrect_old_notes(self):
        hid = -123
        self.addCleanup(hearing_live.wipe, hid)
        with ThreadPoolExecutor(max_workers=2) as pool:
            for _ in range(20):
                old = hearing_live.epoch(hid)
                barrier = Barrier(2, timeout=5)
                def write():
                    barrier.wait()
                    return hearing_live.append_live(hid, 1, "notes", {"body": "临时"}, expected=old)
                future = pool.submit(write)
                barrier.wait()
                hearing_live.wipe(hid)
                future.result(timeout=5)
                self.assertFalse(hearing_live.snapshot(hid)["notes"])
                self.assertNotEqual(hearing_live.epoch(hid), old)


class HearingScopeTests(Session, TestCase):
    def test_missing_scope_cannot_write_retained_or_temporary_rows(self):
        self.change(allow_retention=True)
        for kind in ("notes", "utterances"):
            for fields in ({}, {"epoch": self.params["epoch"]}, {"record_version": self.params["record_version"]}):
                result = self.client.post(self.url + kind + "/", {"body": QUERY, **fields},
                                          content_type="application/json", **self.lawyer)
                self.assertEqual(result.status_code, 409)
        self.assertFalse(HearingRecord.objects.filter(hearing_id=self.hid).exists())
        self.assertFalse(hearing_live.live_text_blob(self.hid))

    def test_empty_result_expires_and_new_generation_does_not_inherit_queue(self):
        self.pack()
        self.post("utterances", body="订单 KP-810 是否付款", **self.params)
        self.assertFalse(self.state()["prompt"]["sources"])
        MaterialPage.objects.filter(material_id=self.ids[2]).update(text="订单 KP-810 付款。")
        self.assertIsNone(self.state()["prompt"])
        self.post("utterances", body=QUERY, **self.params)
        MaterialPage.objects.filter(material_id=self.ids[2]).update(text="订单 KP-810 未付款。")
        state = self.post("utterances", body=QUERY, **self.params)
        self.assertEqual(len(state["queue"]), 1)

    def test_changed_unquoted_page_clears_previous_prompt_and_queue(self):
        self.pack()
        data = self.post("utterances", body=QUERY, **self.params)
        self.assertTrue(data["prompt"]["sources"])
        self.assertNotIn("_pack", data["prompt"])
        self.assertNotIn("_pack", self.search())
        MaterialPage.objects.filter(material_id=self.ids[2]).update(text="订单 KP-108，撤销付款。")
        state = self.state()
        self.assertIsNone(state["prompt"])
        self.assertEqual(state["queue"], [])


class RecoveryScopeTests(Session, TransactionTestCase):
    def test_restore_drops_sessions_and_demands_fresh_hearing_permission(self):
        self.client.force_login(User.objects.get(username="demo-admin"))
        self.assertTrue(WebSession.objects.exists())
        old_lawyer = self.lawyer
        previous = self.params.copy()
        with tempfile.TemporaryDirectory() as root, override_settings(BACKUP_ROOT=root):
            backup = create_backup("r7")
            with isolated_restore(backup) as (database, _):
                self.assertEqual(self.client.get(self.url, **old_lawyer).status_code, 401)
                self.assertFalse(WebSession.objects.exists())
                self.assertFalse(DeviceSession.objects.filter(revoked_at=None).exists())
                self.lawyer = self.host.host.auth("demo-lawyer")
                self.assertTrue(self.state()["needs_reconfirm"])
                self.post("notes", 403, body=QUERY, **previous)
                self.post("permissions", 409, **m4.permission_body(record_version=self.version))
                self.bind(self.state())
                self.change()
                self.bind(self.post("resume"))
                self.post("notes", 409, body=QUERY, **previous)
                self.search(status=503)
                call_command("confirm_retrieval_review", reviewed_database=database.settings_dict["NAME"])
                self.search()
                self.assertEqual(self.client.get(self.url, **old_lawyer).status_code, 401)
        self.assertEqual(self.client.get(self.url, **old_lawyer).status_code, 200)
        self.assertTrue(WebSession.objects.exists())


class LibraryRecoveryTests(Setup, TransactionTestCase):
    def test_old_catalog_cannot_be_used_during_replay_or_after_retirement(self):
        self.prepare()
        pack = volume(5000)
        response = self.web.post(PATH, {"action": "submit", "pack": SimpleUploadedFile("r7.json", encoded(pack))})
        self.assertEqual(response.status_code, 302)
        self.edition = LegalEdition.objects.get(label=pack["label"])
        self.action(self.edition)
        self.assertTrue(self.verify(locator="第5000条", quote="交付及验收记录")["checked_quote"])
        with tempfile.TemporaryDirectory() as root, override_settings(BACKUP_ROOT=root):
            backup = create_backup("r7-library")
            self.action(self.edition, "retire")
            with isolated_restore(backup) as (database, _):
                self.assertEqual(self.checker.get(PATH).status_code, 302)
                self.headers = self.host.auth("demo-assistant")
                self.verify(503)
                self.checker.force_login(self.reviewer)
                self.edition.refresh_from_db()
                self.assertEqual(len(self.edition.entries), 5000)
                # 模拟操作员根据独立撤回记录重放，确认命令不能代替此步骤。
                self.action(self.edition, "retire")
                call_command("confirm_retrieval_review", reviewed_database=database.settings_dict["NAME"])
                self.verify(409)
                self.assertIsNone(self.report()["legal"]["catalog"])
        self.edition.refresh_from_db()
        self.assertEqual(self.edition.status, LegalEdition.RETIRED)
