import json
from importlib import import_module
from pathlib import Path
from urllib.parse import unquote, urlparse

from asgiref.sync import async_to_sync, sync_to_async
from asgiref.testing import ApplicationCommunicator
from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, TransactionTestCase

from apps.accounts.models import AuditEvent, Device
from apps.accounts.session import revoke_device_sessions
from apps.practice.hearing import build_prompt
from apps.practice.hearing_live import live_text_blob, reset_live_sessions, snapshot
from apps.practice.models import (
    HearingFiling,
    HearingRecord,
    MaterialPage,
    MaterialRecord,
    ParseJob,
    SkillRun,
    SkillSuggestion,
    WorkTask,
)
from config.asgi import application
from tests.integration.test_m2_materials import FIXTURES, PASSWORD, M2MaterialTests

User = get_user_model()
ROOT = Path(__file__).resolve().parents[2]


class WebsocketCommunicator(ApplicationCommunicator):
    def __init__(self, application, path):
        parsed = urlparse(path)
        super().__init__(
            application,
            {
                "type": "websocket",
                "path": unquote(parsed.path),
                "query_string": parsed.query.encode("utf-8"),
                "headers": [],
                "subprotocols": [],
            },
        )

    async def connect(self, timeout=1):
        await self.send_input({"type": "websocket.connect"})
        response = await self.receive_output(timeout)
        if response["type"] == "websocket.close":
            return False, response.get("code", 1000)
        return True, response.get("subprotocol")

    async def send_json_to(self, data):
        await self.send_input({"type": "websocket.receive", "text": json.dumps(data)})

    async def receive_json_from(self, timeout=1):
        response = await self.receive_output(timeout)
        if response["type"] == "websocket.close":
            return {"type": "closed", "code": response.get("code")}
        return json.loads(response["text"])

    async def disconnect(self, timeout=1):
        await self.send_input({"type": "websocket.disconnect", "code": 1000})
        await self.wait(timeout)


def live_fields(opened):
    state = opened.json()
    return {key: state[key] for key in ("epoch", "record_version")}


def permission_body(**overrides):
    body = {
        "record_version": 1,
        "basis": "庭前书面许可",
        "allow_device": True,
        "allow_input": True,
        "allow_analysis": True,
        "allow_temporary": True,
        "allow_retention": False,
        "allow_filing": False,
        "allow_transfer": True,
    }
    body.update(overrides)
    return body


class HearingPromptTests(TestCase):
    def test_pack_lookup_uses_document_locators(self):
        pages = [
            {"text": (FIXTURES / "email-damage.txt").read_text(encoding="utf-8"), "locator": "证据 7 第 2 页"},
            {"text": (FIXTURES / "delivery-receipt.txt").read_text(encoding="utf-8"), "locator": "证据 4 第 3 页"},
            {"text": (FIXTURES / "inspection-draft.txt").read_text(encoding="utf-8"), "locator": "第 1 页"},
        ]
        first = build_prompt("第二批货我们从来没收到。", pages)
        self.assertEqual(first["citations"], ["证据 7 第 2 页", "证据 4 第 3 页"])
        self.assertIn("不能自动认定为自认", first["detail"])
        reordered = [pages[2], pages[1], pages[0]]
        for words in ("从未收到第二批货", "第二批货我们从来没有收到", "未收到第二批货物"):
            self.assertEqual(build_prompt(words, reordered)["citations"], first["citations"])
        for words in ("请再核对", "没有收到第一批货", "尚未收到付款"):
            self.assertEqual(build_prompt(words, reordered)["citations"], [])
        self.assertEqual(build_prompt("从未收到第二批货", [pages[2]])["citations"], [])
        second = build_prompt("即使签收了，为什么就代表质量验收合格？", pages)
        self.assertIn("质量验收", second["headline"])
        self.assertIn("缺少签署版", second["detail"])
        source = (ROOT / "apps" / "practice" / "hearing.py").read_text(encoding="utf-8")
        self.assertNotIn("synthetic_v1", source)


class M4HearingTests(TestCase):
    def setUp(self):
        reset_live_sessions()
        self.host = M2MaterialTests(methodName="test_import_receipt_preview_and_page_links")
        self.host.client = self.client
        self.host.setUp()
        self.matter_id, self.assistant = self.host.filed_matter()
        self.lawyer = self.host.auth("demo-lawyer")
        self.other = self.host.auth("demo-other-lawyer")

    def upload_pack(self):
        uploaded = {}
        for name in ("email-damage.txt", "delivery-receipt.txt", "inspection-draft.txt", "contract.txt"):
            response = self.host.upload(
                self.assistant,
                self.matter_id,
                name,
                (FIXTURES / name).read_bytes(),
                f"request-m4-{name}",
            )
            self.assertEqual(response.status_code, 201, response.content)
            uploaded[name] = response.json()["id"]
        call_command("run_worker", "--once")
        return uploaded

    def open_hearing(self, **permission):
        created = self.client.post(
            f"/api/v1/matters/{self.matter_id}/hearings/",
            data={"title": "本次开庭"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(created.status_code, 201, created.content)
        hearing_id = created.json()["id"]
        self.assertFalse(created.json()["permission"]["allow_device"])
        confirmed = self.client.post(
            f"/api/v1/hearings/{hearing_id}/permissions/",
            data=permission_body(**permission),
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        opened = self.client.post(f"/api/v1/hearings/{hearing_id}/open/", content_type="application/json", **self.lawyer)
        return hearing_id, opened

    def add_pack(self, hearing_id, material_id, page=1):
        response = self.client.post(
            f"/api/v1/hearings/{hearing_id}/pack/",
            data={"material_id": material_id, "page_number": page},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(response.status_code, 200, response.content)

    def surfaces(self, marker: str) -> list[str]:
        hits = []
        if HearingRecord.objects.filter(body__contains=marker).exists():
            hits.append("hearing_record")
        if AuditEvent.objects.filter(summary__contains=marker).exists():
            hits.append("audit")
        if WorkTask.objects.filter(title__contains=marker).exists():
            hits.append("task")
        if ParseJob.objects.filter(last_error__contains=marker).exists():
            hits.append("parse_job")
        if MaterialPage.objects.filter(text__contains=marker).exists():
            hits.append("page")
        if SkillSuggestion.objects.filter(candidate__contains=marker).exists():
            hits.append("suggestion")
        if SkillRun.objects.filter(skill__contains=marker).exists():
            hits.append("skill_run")
        search = self.client.get("/api/v1/search/", {"q": marker}, **self.lawyer)
        if marker in json.dumps(search.json(), ensure_ascii=False):
            hits.append("search")
        tasks = self.client.get("/api/v1/tasks/", **self.lawyer)
        if marker in json.dumps(tasks.json(), ensure_ascii=False):
            hits.append("task_api")
        workbench = self.client.get("/api/v1/workbench/", **self.lawyer)
        if marker in json.dumps(workbench.json(), ensure_ascii=False):
            hits.append("workbench")
        media = Path(self.settings_media())
        if media.exists():
            for path in media.rglob("*"):
                if path.is_file() and marker.encode("utf-8") in path.read_bytes():
                    hits.append("file")
                    break
        return hits

    def settings_media(self):
        from django.conf import settings

        return settings.PRIVATE_MEDIA_ROOT

    def test_replay_locates_email_receipt_and_missing_signed_copy(self):
        uploaded = self.upload_pack()
        hearing_id, opened = self.open_hearing()
        self.assertEqual(opened.status_code, 200, opened.content)
        self.add_pack(hearing_id, uploaded["email-damage.txt"], 2)
        self.add_pack(hearing_id, uploaded["delivery-receipt.txt"], 3)
        self.add_pack(hearing_id, uploaded["inspection-draft.txt"], 1)
        first = self.client.post(
            f"/api/v1/hearings/{hearing_id}/utterances/",
            data={**live_fields(opened), "speaker": "买方代理人", "body": "第二批货我们从来没收到。"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(first.json()["prompt"]["citations"], ["证据 7 第 2 页", "证据 4 第 3 页"])
        assistant_view = self.client.get(f"/api/v1/hearings/{hearing_id}/", **self.assistant)
        self.assertIsNone(assistant_view.json()["prompt"])
        self.assertTrue(assistant_view.json()["queue"])
        second = self.client.post(
            f"/api/v1/hearings/{hearing_id}/utterances/",
            data={**live_fields(opened), "speaker": "仲裁员", "body": "即使签收了，为什么就代表质量验收合格？"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(second.status_code, 200, second.content)
        self.assertIn("缺少签署版", second.json()["prompt"]["detail"])
        self.assertIn("质量验收", second.json()["prompt"]["headline"])

    def test_device_allowed_but_transfer_forbidden_creates_no_stream(self):
        marker = "M4MARK-NO-TRANSFER"
        hearing_id, opened = self.open_hearing(allow_transfer=False)
        self.assertEqual(opened.status_code, 200, opened.content)
        refused = self.client.post(
            f"/api/v1/hearings/{hearing_id}/utterances/",
            data={"body": marker, "speaker": "买方代理人"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(refused.status_code, 403)
        self.assertIn("不建立内容流", refused.json()["detail"])
        self.assertEqual(self.surfaces(marker), [])
        self.assertNotIn(marker, live_text_blob(hearing_id))

    def test_six_permission_modes(self):
        # 1. device or AI forbidden
        hearing_id, opened = self.open_hearing(allow_device=False)
        self.assertEqual(opened.status_code, 403)
        refused = self.client.post(
            f"/api/v1/hearings/{hearing_id}/utterances/",
            data={"body": "M4MARK-DEVICE-OFF"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(self.surfaces("M4MARK-DEVICE-OFF"), [])

        hearing_id, opened = self.open_hearing(allow_analysis=False, allow_retention=True)
        self.assertEqual(opened.status_code, 200, opened.content)
        noted = self.client.post(
            f"/api/v1/hearings/{hearing_id}/notes/",
            data={**live_fields(opened), "body": "M4MARK-NOTES-ONLY"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(noted.status_code, 200, noted.content)
        spoken = self.client.post(
            f"/api/v1/hearings/{hearing_id}/utterances/",
            data={**live_fields(opened), "body": "只允许电子手记时的发言"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(spoken.status_code, 200, spoken.content)
        self.assertIsNone(spoken.json()["prompt"])
        audio = self.client.post(
            f"/api/v1/hearings/{hearing_id}/utterances/",
            data={"body": "录音", "kind": "audio", "content_type": "audio/wav"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(audio.status_code, 403)
        self.assertIn("不采集音频", audio.json()["detail"])

        # 3. court-only analysis
        hearing_id, opened = self.open_hearing(allow_retention=False, allow_temporary=True)
        self.assertEqual(opened.status_code, 200)
        live = self.client.post(
            f"/api/v1/hearings/{hearing_id}/utterances/",
            data={**live_fields(opened), "body": "M4MARK-COURT-ONLY"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(live.status_code, 200, live.content)
        self.assertIn("M4MARK-COURT-ONLY", live_text_blob(hearing_id))
        closed = self.client.post(f"/api/v1/hearings/{hearing_id}/close/", content_type="application/json", **self.lawyer)
        self.assertEqual(closed.status_code, 200)
        lookup = self.client.get(f"/api/v1/hearings/{hearing_id}/records/", **self.lawyer)
        self.assertEqual(lookup.status_code, 403)
        self.assertEqual(self.surfaces("M4MARK-COURT-ONLY"), [])
        self.assertNotIn("M4MARK-COURT-ONLY", live_text_blob(hearing_id))

        # 4. keep text, forbid audio
        hearing_id, opened = self.open_hearing(allow_retention=True, allow_filing=False)
        kept = self.client.post(
            f"/api/v1/hearings/{hearing_id}/utterances/",
            data={**live_fields(opened), "body": "M4MARK-TEXT-KEEP"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(kept.status_code, 200)
        records = self.client.get(f"/api/v1/hearings/{hearing_id}/records/", **self.lawyer)
        self.assertEqual(records.status_code, 200)
        self.assertIn("M4MARK-TEXT-KEEP", json.dumps(records.json(), ensure_ascii=False))

        # 5. retain but forbid filing
        export = self.client.get(f"/api/v1/hearings/{hearing_id}/export/", **self.lawyer)
        self.assertEqual(export.status_code, 403)
        transcript = self.client.post(
            f"/api/v1/hearings/{hearing_id}/transcript/",
            data={
                "request_id": "request-m4-no-file",
                "file": SimpleUploadedFile("note.txt", "M4MARK-NO-FILE".encode(), content_type="text/plain"),
            },
            **self.lawyer,
        )
        self.assertEqual(transcript.status_code, 403)

        # 6. formal filing after lawyer review
        hearing_id, opened = self.open_hearing(allow_retention=True, allow_filing=True)
        uploaded = self.client.post(
            f"/api/v1/hearings/{hearing_id}/transcript/",
            data={
                "request_id": "request-m4-transcript",
                "file": SimpleUploadedFile(
                    "transcript.txt",
                    "正式笔录：签收是否代表验收。".encode(),
                    content_type="text/plain",
                ),
            },
            **self.assistant,
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.content)
        filing_id = uploaded.json()["transcript"]["id"]
        assistant_file = self.client.post(
            f"/api/v1/hearings/{hearing_id}/file/",
            data={"filing_id": filing_id},
            content_type="application/json",
            **self.assistant,
        )
        self.assertEqual(assistant_file.status_code, 403)
        lawyer_file = self.client.post(
            f"/api/v1/hearings/{hearing_id}/file/",
            data={"filing_id": filing_id},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(lawyer_file.status_code, 200, lawyer_file.content)
        exported = self.client.get(f"/api/v1/hearings/{hearing_id}/export/", **self.lawyer)
        self.assertEqual(exported.status_code, 200)
        self.assertEqual(len(exported.json()["results"]), 1)
        analogous = self.client.post(f"/api/v1/matters/{self.matter_id}/analogous/", content_type="application/json", **self.lawyer)
        self.assertEqual(analogous.json()["results"], [])

    def test_recess_resume_and_hidden_access(self):
        hearing_id, opened = self.open_hearing()
        self.assertEqual(opened.status_code, 200)
        recessed = self.client.post(f"/api/v1/hearings/{hearing_id}/recess/", content_type="application/json", **self.lawyer)
        self.assertEqual(recessed.status_code, 200)
        paused = self.client.post(
            f"/api/v1/hearings/{hearing_id}/utterances/",
            data={"body": "休庭期间不应采集"},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(paused.status_code, 403)
        resumed = self.client.post(f"/api/v1/hearings/{hearing_id}/resume/", content_type="application/json", **self.lawyer)
        self.assertEqual(resumed.status_code, 403)
        self.assertIn("重新核对", resumed.json()["detail"])
        hidden = self.client.get(f"/api/v1/hearings/{hearing_id}/", **self.other)
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(hidden.json()["detail"], "没有可查看的记录")

    def test_permission_reduction_discards_all_live_content(self):
        hid, opened = self.open_hearing()
        url = f"/api/v1/hearings/{hid}/"
        for kind in ("notes", "utterances"):
            response = self.client.post(url + kind + "/", {**live_fields(opened), "body": "当庭临时核对"},
                                        content_type="application/json", **self.lawyer)
            self.assertEqual(response.status_code, 200)
        self.assertTrue(live_text_blob(hid))
        version = opened.json()["permission"]["record_version"]
        changed = self.client.post(url + "permissions/", permission_body(record_version=version, allow_transfer=False),
                                   content_type="application/json", **self.lawyer)
        self.assertEqual(changed.status_code, 200)
        self.assertFalse(any(snapshot(hid).values()))
        self.assertEqual(self.client.get(url + "records/", **self.lawyer).status_code, 403)
        stale = self.client.post(url + "permissions/", permission_body(record_version=version),
                                 content_type="application/json", **self.lawyer)
        self.assertEqual(stale.status_code, 409)
        restored = self.client.post(url + "permissions/", permission_body(record_version=version + 1),
                                    content_type="application/json", **self.lawyer)
        self.assertEqual(restored.status_code, 200)
        for field in ("utterances", "notes", "prompt", "queue"):
            self.assertFalse(restored.json()[field])

    def test_device_revocation_is_scoped_to_affected_hearings(self):
        first, first_opened = self.open_hearing()
        second, second_opened = self.open_hearing()
        for hid, user, opened in ((first, self.lawyer, first_opened), (second, self.assistant, second_opened)):
            result = self.client.post(f"/api/v1/hearings/{hid}/notes/", {**live_fields(opened), "body": "当庭手记"},
                                      content_type="application/json", **user)
            self.assertEqual(result.status_code, 200)
        revoke_device_sessions(Device.objects.get(device_key="device-demo-lawyer"))
        self.assertFalse(any(snapshot(first).values()))
        self.assertIn("当庭手记", live_text_blob(second))

    def test_pending_transcript_is_separate_until_approval(self):
        hid, _ = self.open_hearing(allow_filing=True)
        url = f"/api/v1/hearings/{hid}/"
        def upload():
            result = self.client.post(url + "transcript/", {
                "request_id": "pending-m4-transcript", "file": SimpleUploadedFile("review.txt", b"review"),
            }, **self.assistant)
            self.assertEqual(result.status_code, 200)
            return result.json()["transcript"]

        filing = upload()
        self.assertEqual(filing, upload())
        mid = filing["material_id"]
        def listed():
            response = self.client.get(f"/api/v1/matters/{self.matter_id}/materials/", **self.lawyer)
            return mid in [row["id"] for row in response.json()["results"]]

        self.assertFalse(listed())
        self.assertFalse(ParseJob.objects.filter(material_id=mid).exists())
        for suffix in ("", "original/"):
            self.assertEqual(self.client.get(f"/api/v1/materials/{mid}/{suffix}", **self.lawyer).status_code, 404)
        for status in (200, 409):
            response = self.client.post(url + "file/", {"filing_id": filing["id"]},
                                        content_type="application/json", **self.lawyer)
            self.assertEqual(response.status_code, status)
        self.assertTrue(listed())
        self.assertEqual(ParseJob.objects.filter(material_id=mid).count(), 1)
        call_command("run_worker", "--once")
        self.assertTrue(MaterialPage.objects.filter(material_id=mid).exists())

    def test_existing_pending_filings_are_quarantined_without_hiding_filed_sources(self):
        first, _ = self.open_hearing(allow_filing=True)
        second, _ = self.open_hearing(allow_filing=True)
        docs = []
        for i in range(2):
            receipt = self.host.upload(self.assistant, self.matter_id, f"legacy{i}.txt",
                                       f"original-{i}".encode(), f"legacy-import-{i}")
            mid = receipt.json()["id"]
            docs.append(mid)
            HearingFiling.objects.create(hearing_id=first, material_id=mid)
        HearingFiling.objects.create(hearing_id=second, material_id=docs[1], status=HearingFiling.FILED)
        migration = import_module("apps.practice.migrations.0015_m4_pending_filings")
        with connection.schema_editor(atomic=False) as editor:
            migration.separate_pending(apps, editor)
        self.assertEqual(MaterialRecord.objects.get(pk=docs[1]).state, MaterialRecord.HELD)
        self.assertEqual(ParseJob.objects.get(material_id=docs[0]).status, ParseJob.CANCELLED)
        for filing in HearingFiling.objects.filter(hearing_id=first):
            self.assertEqual(filing.material.state, MaterialRecord.PENDING_FILING)
            self.assertNotEqual(filing.material_id, docs[1])
            approved = self.client.post(f"/api/v1/hearings/{first}/file/", {"filing_id": filing.id},
                                        content_type="application/json", **self.lawyer)
            self.assertEqual(approved.status_code, 200)
            self.assertEqual(ParseJob.objects.get(material_id=filing.material_id).status, ParseJob.PENDING)

    def test_missing_permission_fields_stay_closed(self):
        created = self.client.post(
            f"/api/v1/matters/{self.matter_id}/hearings/",
            data={"title": "本次开庭"},
            content_type="application/json",
            **self.lawyer,
        )
        hearing_id = created.json()["id"]
        incomplete = self.client.post(
            f"/api/v1/hearings/{hearing_id}/permissions/",
            data={"basis": "庭前书面许可", "allow_device": True},
            content_type="application/json",
            **self.lawyer,
        )
        self.assertEqual(incomplete.status_code, 400)


class M4HearingSocketTests(TransactionTestCase):
    def setUp(self):
        reset_live_sessions()
        call_command("seed_demo")
        for user in User.objects.all():
            user.set_password(PASSWORD)
            user.save(update_fields=["password"])
        for user in User.objects.select_related("firm"):
            Device.objects.create(firm=user.firm, user=user, label=user.username, device_key=f"device-{user.username}")
        self.host = M2MaterialTests(methodName="test_import_receipt_preview_and_page_links")
        self.host.client = self.client
        self.matter_id, self.assistant = self.host.filed_matter()
        self.lawyer = self.host.auth("demo-lawyer")

    def _token(self, headers):
        return headers["HTTP_AUTHORIZATION"].split(" ", 1)[1]

    def test_device_disable_disconnects_its_active_socket(self):
        hid, opened = M4HearingTests.open_hearing(self)
        self.assertEqual(opened.status_code, 200)
        device = Device.objects.get(device_key="device-demo-lawyer")

        async def disable():
            socket = WebsocketCommunicator(application, f"/ws/v1/hearings/{hid}/")
            self.assertTrue((await socket.connect())[0])
            await socket.send_json_to({"type": "auth", "token": self._token(self.lawyer), "client_version": "0.1.0"})
            self.assertEqual((await socket.receive_json_from())["type"], "ready")
            await sync_to_async(revoke_device_sessions)(device)
            self.assertEqual(await socket.receive_json_from(), {"type": "closed", "code": 4403})
            await socket.disconnect()

        async_to_sync(disable)()

    def test_transfer_gate_and_two_sessions(self):
        created = self.client.post(
            f"/api/v1/matters/{self.matter_id}/hearings/",
            data={"title": "本次开庭"},
            content_type="application/json",
            **self.lawyer,
        )
        hearing_id = created.json()["id"]
        self.client.post(
            f"/api/v1/hearings/{hearing_id}/permissions/",
            data=permission_body(allow_transfer=False),
            content_type="application/json",
            **self.lawyer,
        )

        async def refused_stream():
            refused = WebsocketCommunicator(application, f"/ws/v1/hearings/{hearing_id}/")
            connected, _code = await refused.connect()
            self.assertTrue(connected)
            await refused.send_json_to(
                {"type": "auth", "token": self._token(self.lawyer), "client_version": "0.1.0"}
            )
            error = await refused.receive_json_from()
            await refused.disconnect()
            return error

        error = async_to_sync(refused_stream)()
        self.assertIn("不建立内容流", error["detail"])

        self.client.post(
            f"/api/v1/hearings/{hearing_id}/permissions/",
            data=permission_body(record_version=2, allow_transfer=True),
            content_type="application/json",
            **self.lawyer,
        )
        opened = self.client.post(f"/api/v1/hearings/{hearing_id}/open/", content_type="application/json", **self.lawyer)

        async def collaborate():
            lawyer_ws = WebsocketCommunicator(application, f"/ws/v1/hearings/{hearing_id}/")
            assistant_ws = WebsocketCommunicator(application, f"/ws/v1/hearings/{hearing_id}/")
            self.assertTrue((await lawyer_ws.connect())[0])
            self.assertTrue((await assistant_ws.connect())[0])
            await lawyer_ws.send_json_to(
                {"type": "auth", "token": self._token(self.lawyer), "client_version": "0.1.0"}
            )
            await assistant_ws.send_json_to(
                {"type": "auth", "token": self._token(self.assistant), "client_version": "0.1.0"}
            )
            self.assertEqual((await lawyer_ws.receive_json_from())["type"], "ready")
            self.assertEqual((await assistant_ws.receive_json_from())["type"], "ready")
            spoken = await sync_to_async(self.client.post)(
                f"/api/v1/hearings/{hearing_id}/utterances/",
                data={**live_fields(opened), "body": "两台会话协同", "speaker": "买方代理人"},
                content_type="application/json",
                **self.lawyer,
            )
            self.assertEqual(spoken.status_code, 200, spoken.content)
            lawyer_event = await lawyer_ws.receive_json_from()
            assistant_event = await assistant_ws.receive_json_from()
            await lawyer_ws.disconnect()
            self.assertIn("两台会话协同", live_text_blob(hearing_id))
            await assistant_ws.disconnect()
            self.assertFalse(any(snapshot(hearing_id).values()))
            return lawyer_event, assistant_event

        lawyer_event, assistant_event = async_to_sync(collaborate)()
        self.assertEqual(lawyer_event, {"type": "hearing_changed", "hearing_id": hearing_id})
        self.assertEqual(assistant_event, {"type": "hearing_changed", "hearing_id": hearing_id})
        self.assertNotIn("两台会话协同", json.dumps(lawyer_event, ensure_ascii=False))
