"""AI-12。仅使用虚构庭次。测试路径经过设备认证，不将测试发言输出到日志。"""
import hashlib
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from psycopg import sql

from apps.accounts.models import AuditEvent
from apps.core.backup import create_backup
from apps.practice import hearing, hearing_live, hearing_search, model_gateway
from apps.practice.models import (
    AnalysisRun, AuthorizationScope, HearingPackItem, HearingPermission, HearingRecord, MaterialPage, SkillRun,
)
from tests.integration import test_m4_hearing as m4
from tests.integration.test_m7_ops import isolated_restore

QUERY = "核对订单 KP-108 的付款记录"
LINES = ["订单 KP-108，确认收到付款。", "订单 KP-108，尾款尚未付清。", "订单 KP-1088，已付款。"]


class Session:
    def setUp(self):
        self.host = m4.M4HearingTests(methodName="test_six_permission_modes")
        self.host.client = self.client
        self.host.setUp()
        self.addCleanup(hearing_live.reset_live_sessions)
        self.lawyer, self.assistant = self.host.lawyer, self.host.assistant
        self.hid, opened = self.host.open_hearing()
        self.url = f"/api/v1/hearings/{self.hid}/"
        self.bind(opened.json())

    def bind(self, state):
        self.params = dict(epoch=state["epoch"], record_version=state["record_version"])
        self.version = state["permission"]["record_version"]

    def change(self, **changes):
        self.bind(self.post("permissions", **m4.permission_body(record_version=self.version, **changes)))

    def post(self, endpoint, status=200, headers=None, **data):
        if endpoint in ("notes", "utterances"):
            data = {**self.params, **data}
        result = self.client.post(self.url + endpoint + "/", data, content_type="application/json",
                                  **(headers or self.lawyer))
        self.assertEqual(result.status_code, status, endpoint)
        self.assertEqual(result["Cache-Control"], "no-store")
        return result.json()

    def search(self, text=QUERY, status=200, headers=None):
        return self.post("lookup", status, headers, body=text, **self.params)

    def state(self, headers=None):
        return self.client.get(self.url, **(headers or self.lawyer)).json()

    def pack(self):
        self.ids = []
        for index, line in enumerate(LINES):
            result = self.host.host.upload(self.assistant, self.host.matter_id, f"order{index}.txt",
                                           line.encode(), f"test-ai12-pack-{index}")
            self.assertEqual(result.status_code, 201)
            self.ids.append(result.json()["id"])
        call_command("run_worker", "--once")
        for mid in self.ids:
            self.host.add_pack(self.hid, mid)


class HearingLookup(Session, TestCase):
    def test_only_approved_current_exact_order_both_wordings(self):
        self.pack()
        before = AuditEvent.objects.count()
        with patch.object(model_gateway, "invoke") as invoke, patch.object(model_gateway, "embed") as embed:
            found = self.search()
            invoke.assert_not_called()
            embed.assert_not_called()
        self.assertEqual({r["id"] for r in found["sources"]}, set(self.ids[:2]))
        self.assertEqual({r["caution"] for r in found["sources"]}, {False, True})
        for row in found["sources"]:
            self.assertEqual(row["page"], 1)
            self.assertEqual(row["version"], 1)
            self.assertEqual(row["quote"], LINES[self.ids.index(row["id"])])
        self.assertEqual(AuditEvent.objects.count(), before)
        self.assertFalse(any(hearing_live.snapshot(self.hid).values()))
        self.assertFalse(HearingRecord.objects.exists() or AnalysisRun.objects.exists() or SkillRun.objects.exists())
        HearingPackItem.objects.filter(material_id=self.ids[0]).update(approved=False)
        self.assertEqual([r["id"] for r in self.search()["sources"]], [self.ids[1]])
        MaterialPage.objects.filter(material_id=self.ids[1]).update(status=MaterialPage.NEEDS_CHECK)
        self.assertEqual(self.search()["sources"], [])

    def test_no_match_no_fabricated_evidence_or_overflow(self):
        self.pack()
        for query in ("订单 KP-10 的付款", "货物第三批是否已付款", "海洋污染鉴定", "？", "KP-10888"):
            result = self.search(query)
            self.assertEqual((result["sources"], result["citations"]), ([], []))
        with patch.object(hearing_search, "MAX_PAGES", 2):
            result = self.search()
            self.assertTrue(result["limited"])
            self.assertFalse(result["sources"])
        self.search("甲" * 2001, 400)
        self.post("lookup", 400, body=QUERY, **self.params, material_id=self.ids[0])

    def test_assistant_queue_and_other_matter(self):
        self.pack()
        self.search(status=403, headers=self.assistant)
        self.search(status=404, headers=self.host.other)
        data = self.post("utterances", headers=self.assistant, body=QUERY, **self.params)
        self.assertIsNone(data["prompt"])
        self.assertTrue(data["queue"])
        self.assertTrue(self.state()["prompt"]["sources"])

    def test_input_analysis_device_transfer_and_no_processing(self):
        for denied in (dict(allow_device=False), dict(allow_input=False), dict(allow_transfer=False),
                       dict(allow_temporary=False, allow_retention=False)):
            self.change(**denied)
            self.search(status=403)
            self.post("utterances", 403, body=QUERY)
            self.post("notes", 403, body=QUERY)
        self.change(allow_analysis=False)
        self.search(status=403)
        with patch.object(hearing_search, "review") as review:
            self.assertIsNone(self.post("utterances", body=QUERY)["prompt"])
            self.post("notes", body="人工手记")
            review.assert_not_called()
        self.assertFalse(self.state()["queue"])

    def test_no_transfer_blocks_formal_upload_and_readback(self):
        self.change(allow_retention=True, allow_filing=True)
        self.post("utterances", body="已许可的工作记录")
        self.change(allow_transfer=False, allow_retention=True, allow_filing=True)
        self.assertFalse(self.state()["records"])
        result = self.client.post(self.url + "transcript/", {
            "request_id": "ai12-upload-denied", "file": SimpleUploadedFile("transcript.txt", b"test"),
        }, **self.assistant)
        self.assertEqual(result.status_code, 403)
        self.assertFalse(self.state()["can_file"])
        for name in ("records", "export"):
            self.assertEqual(self.client.get(self.url + name + "/", **self.lawyer).status_code, 403)

    def test_restriction_hides_historical_prompts(self):
        self.change(allow_retention=True)
        self.post("utterances", body=QUERY)
        self.change(allow_analysis=False, allow_retention=True)
        self.assertEqual([item["kind"] for item in self.state()["records"]], ["utterance"])
        self.assertFalse(self.state()["queue"])

    def test_recess_and_reauthorisation_do_not_replay(self):
        old = self.params
        self.post("utterances", body=QUERY, **old)
        self.post("recess")
        self.assertFalse(any(hearing_live.snapshot(self.hid).values()))
        self.search(status=403)
        self.change()
        self.bind(self.post("resume"))
        self.post("utterances", 409, body=QUERY, **old)
        self.post("notes", 409, body=QUERY, **old)
        self.assertIsNone(self.state()["prompt"])

    def test_lock_relogin_and_expiry_clear_content(self):
        self.post("utterances", body=QUERY)
        self.client.post("/api/v1/auth/lock/", content_type="application/json", **self.lawyer)
        self.assertFalse(hearing_live.live_text_blob(self.hid))
        self.lawyer = self.host.host.auth("demo-lawyer")
        self.assertIsNone(self.state()["prompt"])
        self.post("notes", body=QUERY, epoch=self.state()["epoch"])
        hearing_live._expire(self.hid, self.params["epoch"])
        self.assertTrue(hearing_live.live_text_blob(self.hid))
        hearing_live._expire(self.hid, self.state()["epoch"])
        self.assertFalse(hearing_live.live_text_blob(self.hid))

    def test_fresh_login_clears_orphaned_http_input(self):
        self.post("notes", body=QUERY, **self.params)
        self.lawyer = self.host.host.auth("demo-lawyer")
        self.assertFalse(hearing_live.live_text_blob(self.hid))
        self.post("notes", 409, body=QUERY, **self.params)
        self.assertFalse(self.state()["notes"])

    def test_disconnect_during_audit_rolls_back_record(self):
        self.change(allow_retention=True)
        original = hearing.record_audit

        def disconnect(*args, **kwargs):
            original(*args, **kwargs)
            hearing_live.wipe(self.hid)

        for endpoint in ("notes", "utterances"):
            self.bind(self.state())
            with patch.object(hearing, "record_audit", side_effect=disconnect):
                self.post(endpoint, 409, body=QUERY, **self.params)
            self.assertFalse(HearingRecord.objects.exists())
            self.assertFalse(AuditEvent.objects.filter(action__in=["hearing.note", "hearing.utterance"]).exists())
            self.assertFalse(hearing_live.live_text_blob(self.hid))

    def test_source_replacement_removes_previous_excerpt(self):
        self.pack()
        self.post("utterances", body=QUERY)
        self.assertTrue(self.state()["prompt"]["sources"])
        item = self.host.host.upload(self.assistant, self.host.matter_id, "new.txt", b"updated",
                                     "ai12-replacement", supersedes_id=self.ids[0])
        self.assertEqual(item.status_code, 201)
        self.assertIsNone(self.state()["prompt"])
        self.assertFalse(self.state()["queue"])
        self.assertIsNone(hearing_live.snapshot(self.hid)["prompt"])
        self.assertEqual([r["id"] for r in self.search()["sources"]], [self.ids[1]])

    def test_changed_during_retrieval_or_last_disconnect(self):
        self.pack()
        original = hearing_search.matches

        def update(query, pages):
            MaterialPage.objects.filter(material_id=self.ids[0]).update(text="新内容")
            return original(query, pages)

        with patch.object(hearing_search, "matches", side_effect=update):
            self.post("utterances", 409, body=QUERY)
        hearing_live.remember_connection(self.hid, "test", 998)

        def drop(query, pages):
            hearing_live.forget_connection(self.hid, "test")
            return original(query, pages)

        with patch.object(hearing_search, "matches", side_effect=drop):
            self.post("utterances", 409, body=QUERY)
        self.assertFalse(hearing_live.live_text_blob(self.hid))

    def test_revoked_grant_and_permission_cannot_publish(self):
        original = hearing_search.matches

        def restrict(query, pages):
            HearingPermission.objects.filter(hearing_id=self.hid).update(allow_analysis=False)
            return original(query, pages)

        with patch.object(hearing_search, "matches", side_effect=restrict):
            self.post("utterances", 409, body=QUERY)
        self.change()

        def revoke(query, pages):
            AuthorizationScope.objects.filter(matter_id=self.host.matter_id,
                                              user__username="demo-lawyer").update(revoked_at=timezone.now())
            return original(query, pages)

        with patch.object(hearing_search, "matches", side_effect=revoke):
            self.search(status=404)
        self.assertFalse(hearing_live.live_text_blob(self.hid))

    def test_restore_guard_and_lookup_only_never_retained(self):
        self.change(allow_retention=True)
        self.search()
        self.assertFalse(HearingRecord.objects.exists())
        with patch.object(hearing_search, "check_restore", side_effect=hearing_search.AccessChanged(503, "恢复待核")):
            self.search(status=503)
            self.post("utterances", 503, body=QUERY)
        self.assertFalse(HearingRecord.objects.exists())


class HearingBackup(Session, TransactionTestCase):
    def test_ephemeral_lookup_and_positive_control_in_restored_database(self):
        forbidden = ["AI12" + suffix for suffix in ("-PRIVATE-SEARCH", "-TEMPORARY-INPUT")]
        self.search(forbidden[0])
        self.post("utterances", body=forbidden[1])
        self.assertTrue(hearing_live.live_text_blob(self.hid))
        keep, opened = self.host.open_hearing(allow_retention=True)
        saved = self.client.post(f"/api/v1/hearings/{keep}/notes/", {**m4.live_fields(opened), "body": "AI12-POSITIVE-CONTROL"},
                                 content_type="application/json", **self.lawyer)
        self.assertEqual(saved.status_code, 200)
        forbidden += [hashlib.sha256(s.encode()).hexdigest() for s in forbidden]
        backup = create_backup("ai12")
        with isolated_restore(backup) as (database, root):
            positive = False
            with database.cursor() as cursor:
                for table in database.introspection.table_names():
                    cursor.execute(sql.SQL("SELECT row_to_json(t)::text FROM {} t").format(sql.Identifier(table)))
                    for (text,) in cursor:
                        positive |= "AI12-POSITIVE-CONTROL" in text
                        self.assertFalse(any(value in text for value in forbidden), table)
            self.assertTrue(positive)
            for path in root.rglob("*"):
                if path.is_file():
                    self.assertFalse(any(value.encode() in path.read_bytes() for value in forbidden))
