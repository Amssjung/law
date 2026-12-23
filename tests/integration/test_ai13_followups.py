from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.conf import settings
from django.db import transaction
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from apps.accounts.models import Device, TeamMembership, User
from apps.accounts.roles import LAWYER
from apps.practice import followups
from apps.practice.access import _grant_case
from apps.practice.models import (
    AuthorizationScope, Deadline, HandoverRecord, MatterStanding, PotentialMatter, WorkTask,
)
from config.asgi import application
from tests.integration.test_m4_hearing import WebsocketCommunicator
from tests.integration.test_m7_ops import material_host

URL = "/api/v1/workbench/"


class FollowupTests(TestCase):
    def setUp(self):
        self.host = material_host(self)
        self.mid, self.assistant = self.host.filed_matter()
        self.headers = self.host.auth("demo-lawyer")
        self.case = PotentialMatter.objects.get(pk=self.mid)
        self.owner = self.case.assignee

    def followups(self, headers):
        response = self.client.get(URL, **headers)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response["Cache-Control"], "no-store")
        return response.json()["followups"]

    def test_repeated_events_one_matter_no_details_or_formal_writes(self):
        for _ in range(2):
            WorkTask.objects.create(matter=self.case, title="虚构余款细节", kind=WorkTask.PERFORMANCE)
        pending = Deadline.objects.create(matter=self.case, trigger_event="起算日存疑")
        today = timezone.localdate()
        due = Deadline.objects.create(matter=self.case, trigger_event="保密细节",
                                      verification_status=Deadline.VERIFIED, official_due_date=today + timedelta(days=8))
        first = self.followups(self.headers)
        self.assertEqual(first, {"items": [{"matter_id": self.mid, "mine": True,
                                             "reasons": ["verify", "performance"]}], "risks": None})
        self.assertEqual(self.followups(self.headers), first)
        self.assertEqual(WorkTask.objects.count(), 2)
        pending.refresh_from_db()
        self.assertIsNone(pending.official_due_date)
        for days, reason in ((7, "soon"), (0, "today"), (-1, "overdue")):
            due.official_due_date = today + timedelta(days=days)
            due.save()
            self.assertEqual(self.followups(self.headers)["items"][0]["reasons"][0], reason)
        Deadline.objects.create(matter=self.case, trigger_event="另一期", verification_status=Deadline.VERIFIED,
                                official_due_date=today)
        self.assertEqual(self.followups(self.headers)["items"][0]["reasons"][:2], ["overdue", "today"])
        Deadline.objects.update(verification_status=Deadline.WITHDRAWN)
        WorkTask.objects.update(status=WorkTask.DONE)
        self.assertEqual(self.followups(self.headers)["items"], [])

    def test_unsigned_transfer_keeps_gap_after_reassignment_until_received(self):
        row = HandoverRecord.objects.create(matter=self.case, kind=HandoverRecord.TRANSFER,
                                            receiver_name="虚构接收人", created_by=self.owner)
        self.assertEqual(self.followups(self.assistant)["items"][0]["reasons"], ["handover"])
        new = User.objects.get(username="demo-other-colleague")
        TeamMembership.objects.create(user=new, team=self.case.team)
        PotentialMatter.objects.filter(pk=self.mid).update(assignee=new)
        self.assertEqual(self.followups(self.headers)["items"][0],
                         {"matter_id": self.mid, "mine": False, "reasons": ["handover", "owner"]})
        new_headers = self.host.auth(new.username)
        self.assertEqual(self.followups(new_headers)["items"], [])
        _grant_case(self.case, new, LAWYER)
        self.assertEqual(self.followups(new_headers)["items"][0]["reasons"], ["handover"])
        self.assertFalse(self.followups(self.headers)["items"][0]["mine"])
        row.status = HandoverRecord.RECEIVED
        row.save()
        Deadline.objects.create(matter=self.case, trigger_event="待核")
        self.assertEqual(self.followups(self.headers)["items"], [])
        self.assertTrue(self.followups(new_headers)["items"][0]["mine"])
        new.is_active = False
        new.save()
        self.assertEqual(self.followups(self.assistant)["items"][0]["reasons"], ["owner", "verify"])
        self.assertEqual(self.client.get(URL, **new_headers).status_code, 401)
        self.assertEqual(PotentialMatter.objects.get(pk=self.mid).assignee_id, new.pk)

    def test_management_counts_only_granted_distinct_open_cases_in_fixed_bands(self):
        admin = User.objects.get(username="demo-admin")
        auth = self.host.auth(admin.username)
        empty = self.followups(auth)
        self.assertEqual(empty["risks"], dict.fromkeys(("gap", "deadline", "card", "performance"), "hidden"))
        after = empty
        for i in range(4):
            case = PotentialMatter.objects.get(pk=self.mid)
            case.pk = None
            case.save()
            _grant_case(case, self.owner, LAWYER)
            for _ in range(4):
                Deadline.objects.create(matter=case, trigger_event="示例客户")
            self.assertEqual(self.followups(auth), after)
            if i < 3:
                _grant_case(case, admin, "成员")
                after = self.followups(auth)
                self.assertEqual(after["items"], [])
                self.assertEqual(after["risks"]["deadline"], "hidden" if i < 2 else "3–9")
                last = case
        self.assertEqual(self.client.get(f"/api/v1/matters/{case.pk}/", **auth).status_code, 404)
        self.assertEqual(self.client.get(URL + "?team=other&firm=all", **auth).json()["followups"], after)
        MatterStanding.objects.create(matter=last, closed=True)
        self.assertEqual(self.followups(auth), empty)
        self.assertEqual(self.followups(self.host.auth("demo-isolated-lawyer")), {"items": [], "risks": None})

    def test_owner_role_team_and_grant_each_required(self):
        for relation in (self.owner.groups, self.owner.memberships, self.owner.case_memberships,
                         self.owner.authorization_scopes):
            with self.subTest(relation=relation.model.__name__):
                with transaction.atomic():
                    if relation.model == self.owner.groups.model:
                        relation.clear()
                    else:
                        relation.all().delete()
                    self.assertEqual(self.followups(self.assistant)["items"][0]["reasons"], ["owner"])
                    transaction.set_rollback(True)

    def test_revocation_during_summary_discards_entire_response(self):
        original = followups.summarize

        def revoke(*args):
            AuthorizationScope.objects.filter(user=self.owner).update(revoked_at=timezone.now())
            return original(*args)

        with patch.object(followups, "summarize", side_effect=revoke):
            response = self.client.get(URL, **self.headers)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("示例客户", response.content.decode())
        self.assertEqual(self.followups(self.headers)["items"], [])
        self.assertEqual(self.client.get(f"/api/v1/matters/{self.mid}/", **self.headers).status_code, 404)

    def test_device_disabled_during_summary_and_restore_pending(self):
        original = followups.summarize

        def disable(*args):
            Device.objects.filter(user=self.owner).update(enabled=False)
            return original(*args)

        with patch.object(followups, "summarize", side_effect=disable):
            self.assertEqual(self.client.get(URL, **self.headers).status_code, 403)
        marker = Path(settings.PRIVATE_MEDIA_ROOT) / "materials" / ".retrieval-review"
        marker.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(marker.unlink, missing_ok=True)
        marker.write_bytes(b"pending")
        self.assertEqual(self.client.get(URL, **self.assistant).status_code, 503)
        marker.write_bytes(b"reviewed")
        self.assertEqual(self.followups(self.assistant)["items"], [])


class FollowupSocketTests(TransactionTestCase):
    def test_owner_departure_one_generic_invalidation_for_authorized_reader(self):
        host = material_host(self)
        mid, assistant = host.filed_matter()
        admin = host.auth("demo-admin")

        async def exercise():
            reader, observer = [WebsocketCommunicator(application, "/ws/v1/desk/") for _ in range(2)]
            for ws, headers in ((reader, assistant), (observer, admin)):
                await ws.connect()
                await ws.send_json_to({"type": "auth", "client_version": "0.1.2",
                                       "token": headers["HTTP_AUTHORIZATION"].split()[1]})
                self.assertEqual(await ws.receive_json_from(5), {"type": "ready"})
            await User.objects.filter(assigned_matters__pk=mid).aupdate(is_active=False)
            await reader.send_json_to({"type": "check"})
            self.assertEqual(await reader.receive_json_from(5), {"type": "desk_changed"})
            self.assertEqual(await reader.receive_json_from(5), {"type": "alive"})
            for ws in (reader, observer):
                await ws.send_json_to({"type": "check"})
                self.assertEqual(await ws.receive_json_from(5), {"type": "alive"})
                await ws.disconnect()

        async_to_sync(exercise)()
