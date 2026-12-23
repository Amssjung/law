from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from django.db import connections
from django.test import Client, TransactionTestCase
from django.utils import timezone

from apps.accounts.models import Device
from apps.practice.models import AuthorizationScope, EvidenceLink, MaterialRecord
from config.asgi import application
from tests.integration.test_m4_hearing import WebsocketCommunicator
from tests.integration.test_m7_ops import material_host


class DeskTests(TransactionTestCase):
    def setUp(self):
        self.host = material_host(self)
        self.mid, self.assistant = self.host.filed_matter()
        self.lawyer = self.host.auth("demo-lawyer")

    def test_invalidation_is_generic_and_only_for_current_readers(self):
        admin = self.host.auth("demo-admin")

        async def exercise():
            reader, observer = [WebsocketCommunicator(application, "/ws/v1/desk/") for _ in range(2)]
            for socket, headers in ((reader, self.lawyer), (observer, admin)):
                await socket.connect()
                await socket.send_json_to({
                    "type": "auth", "client_version": "0.1.2",
                    "token": headers["HTTP_AUTHORIZATION"].split()[1],
                })
                self.assertEqual(await socket.receive_json_from(5), {"type": "ready"})
            result = await database_sync_to_async(self.host.upload)(
                self.assistant, self.mid, "private.txt", b"private", "request-desk-01",
            )
            self.assertEqual(result.status_code, 201)
            self.assertEqual(await reader.receive_json_from(5), {"type": "desk_changed"})
            await observer.send_json_to({"type": "check"})
            self.assertEqual(await observer.receive_json_from(5), {"type": "alive"})
            await AuthorizationScope.objects.filter(
                user__username="demo-lawyer", matter_id=self.mid,
            ).aupdate(revoked_at=timezone.now())
            await reader.send_json_to({"type": "check"})
            self.assertEqual(await reader.receive_json_from(5), {"type": "access_changed"})
            self.assertEqual(await reader.receive_json_from(5), {"type": "alive"})
            await Device.objects.filter(user__username="demo-lawyer").aupdate(enabled=False)
            await reader.send_json_to({"type": "check"})
            self.assertEqual(await reader.receive_json_from(5), {"type": "closed", "code": 4401})
            await reader.disconnect()
            await observer.disconnect()

        async_to_sync(exercise)()

    def test_invalid_session_or_version_cannot_subscribe(self):
        async def exercise():
            for token, version in (("invalid", "0.1.2"), (self.lawyer["HTTP_AUTHORIZATION"].split()[1], "0.0.1")):
                socket = WebsocketCommunicator(application, "/ws/v1/desk/")
                await socket.connect()
                await socket.send_json_to({"type": "auth", "token": token, "client_version": version})
                self.assertEqual(await socket.receive_json_from(5), {"type": "closed", "code": 4401})
                await socket.disconnect()

        async_to_sync(exercise)()

    def race(self, action):
        barrier = Barrier(2, timeout=10)

        def submit(headers):
            try:
                client = Client()
                barrier.wait()
                return action(client, headers)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return sorted(pool.map(submit, [self.assistant, self.lawyer]), key=lambda r: r.status_code)

    def test_concurrent_revisions_have_one_winner(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        original = self.host.upload(self.assistant, self.mid, "v1.txt", b"original", "request-desk-v1").json()

        def revise(client, headers):
            name = "first" if headers is self.assistant else "second"
            return client.post(f"/api/v1/matters/{self.mid}/materials/", data={
                "file": SimpleUploadedFile("v2.txt", name.encode(), content_type="text/plain"),
                "request_id": f"request-desk-{name}", "supersedes_id": original["id"],
            }, **headers)

        saved, conflict = self.race(revise)
        self.assertEqual([saved.status_code, conflict.status_code], [201, 409])
        self.assertEqual(conflict.json()["current"]["id"], saved.json()["id"])
        self.assertEqual(MaterialRecord.objects.get(matter_id=self.mid, version_number=2).pk, saved.json()["id"])

    def test_concurrent_evidence_edits_have_one_winner(self):
        original = self.host.upload(self.assistant, self.mid, "v1.txt", b"original", "request-desk-v1").json()
        issue = self.client.post(f"/api/v1/matters/{self.mid}/issues/", data={"title": "核对页码"},
                                 content_type="application/json", **self.assistant).json()
        link = self.client.post(f"/api/v1/issues/{issue['id']}/evidence/", data={
            "source_material_id": original["id"], "source_page": 1, "supports": True, "support_scope": "delivery",
        }, content_type="application/json", **self.assistant).json()["evidence"][0]

        def edit(client, headers):
            return client.post(f"/api/v1/evidence/{link['id']}/", data={
                "record_version": link["record_version"], "limitation": "甲" if headers is self.assistant else "乙",
                "supports": False,
            }, content_type="application/json", **headers)

        saved, conflict = self.race(edit)
        self.assertEqual([saved.status_code, conflict.status_code], [200, 409])
        current = EvidenceLink.objects.get(pk=link["id"])
        self.assertEqual(current.record_version, link["record_version"] + 1)
        self.assertEqual(current.limitation, saved.json()["evidence"][0]["limitation"])
