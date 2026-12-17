from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import Device, DeviceSession
from apps.practice.access import read_material_for_worker
from apps.practice.models import MaterialRecord, PotentialMatter, ReviewEvent

User = get_user_model()
PASSWORD = "local-test-password"
PARTY = "秘密主体甲"


class M1AccessTests(TestCase):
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

    def login(self, username, version="0.1.0"):
        response = self.client.post(
            "/api/v1/auth/login/",
            data={"username": username, "password": PASSWORD, "device_key": f"device-{username}"},
            content_type="application/json",
            HTTP_X_CLIENT_VERSION=version,
        )
        return response

    def auth(self, username):
        response = self.login(username)
        self.assertEqual(response.status_code, 200, response.content)
        return {
            "HTTP_AUTHORIZATION": f"Bearer {response.json()['token']}",
            "HTTP_X_CLIENT_VERSION": "0.1.0",
        }

    def intake(self, headers, party=PARTY):
        return self.client.post(
            "/api/v1/matters/",
            data={
                "client_party": party,
                "counterparty": "示例买方",
                "related_parties": "",
                "matter_type": "货款争议",
                "urgent_date": timezone.localdate().isoformat(),
            },
            content_type="application/json",
            **headers,
        )

    def test_old_client_cannot_login(self):
        before = DeviceSession.objects.count()
        response = self.login("demo-lawyer", version="0.0.1")
        self.assertEqual(response.status_code, 403)
        self.assertIn("版本过低", response.json()["detail"])
        self.assertEqual(DeviceSession.objects.count(), before)

    def test_conflict_gate_blocks_interview_filing_and_recommendation(self):
        headers = self.auth("demo-lawyer")
        rejected = self.client.post(
            "/api/v1/matters/",
            data={
                "client_party": PARTY,
                "counterparty": "示例买方",
                "matter_type": "货款争议",
                "urgent_date": timezone.localdate().isoformat(),
                "interview_notes": "详细案情",
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(PotentialMatter.objects.count(), 0)

        created = self.intake(headers)
        self.assertEqual(created.status_code, 201, created.content)
        matter_id = created.json()["id"]
        self.assertNotIn("interview_notes", created.json())
        hits = created.json()["conflict_hits"]
        self.assertEqual(hits[0]["reason"], "检索范围内未发现相同主体")
        self.assertIn("主体别名", hits[0]["scope"])
        self.assertNotIn("other_matter", hits[0])

        interview = self.client.post(
            f"/api/v1/matters/{matter_id}/interview/",
            data={"notes": "详细案情"},
            content_type="application/json",
            **headers,
        )
        filing = self.client.post(f"/api/v1/matters/{matter_id}/file/", **headers)
        analogous = self.client.post(f"/api/v1/matters/{matter_id}/analogous/", **headers)
        self.assertEqual(interview.status_code, 403)
        self.assertIn("不能深入访谈", interview.json()["detail"])
        self.assertEqual(filing.status_code, 403)
        self.assertIn("不能立案", filing.json()["detail"])
        self.assertEqual(analogous.status_code, 403)
        self.assertEqual(analogous.json()["detail"], "未受理事项不能用于类案推荐")
        self.assertEqual(PotentialMatter.objects.get(pk=matter_id).interview_notes, "")

        review = ReviewEvent.objects.get(matter_id=matter_id, kind=ReviewEvent.CONFLICT)
        approved = self.client.post(
            f"/api/v1/reviews/{review.id}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **self.auth("demo-reviewer"),
        )
        self.assertEqual(approved.status_code, 200, approved.content)
        self.assertNotIn("interview_notes", approved.json())

        self.client.post(
            f"/api/v1/matters/{matter_id}/interview/",
            data={"notes": "客户补充了交付经过"},
            content_type="application/json",
            **headers,
        )
        self.client.post(
            f"/api/v1/matters/{matter_id}/engagement/",
            data={
                "scope": "货款争议",
                "instruction_authority": "客户本人",
                "authorization_basis": "书面委托",
            },
            content_type="application/json",
            **headers,
        )
        still_blocked = self.client.post(f"/api/v1/matters/{matter_id}/analogous/", **headers)
        self.assertEqual(still_blocked.status_code, 403)
        lawyer = User.objects.get(username="demo-lawyer")
        submitted = self.client.post(
            f"/api/v1/matters/{matter_id}/file/",
            data={"responsible_lawyer_id": lawyer.id},
            content_type="application/json",
            **self.auth("demo-assistant"),
        )
        self.assertEqual(submitted.status_code, 200, submitted.content)
        self.assertEqual(submitted.json()["detail"], "已提交立案申请")
        self.assertEqual(PotentialMatter.objects.get(pk=matter_id).status, PotentialMatter.CLEARED)
        file_review = ReviewEvent.objects.get(matter_id=matter_id, kind=ReviewEvent.FILE_CASE)
        reviewer_blocked = self.client.post(
            f"/api/v1/reviews/{file_review.id}/decide/",
            data={"decision": "approve", "comment": "审核人不能立案"},
            content_type="application/json",
            **self.auth("demo-reviewer"),
        )
        self.assertEqual(reviewer_blocked.status_code, 403)
        self.assertEqual(reviewer_blocked.json()["detail"], "立案由承办律师确认")
        self.assertEqual(PotentialMatter.objects.get(pk=matter_id).status, PotentialMatter.CLEARED)
        approved_file = self.client.post(
            f"/api/v1/reviews/{file_review.id}/decide/",
            data={"decision": "approve", "comment": "同意立案"},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(approved_file.status_code, 200, approved_file.content)
        matter = PotentialMatter.objects.get(pk=matter_id)
        self.assertEqual(matter.status, PotentialMatter.FILED)
        self.assertEqual(matter.assignee_id, lawyer.id)
        self.assertNotEqual(matter.assignee.username, "demo-reviewer")
        recommended = self.client.post(f"/api/v1/matters/{matter_id}/analogous/", **headers)
        self.assertEqual(recommended.status_code, 200)
        self.assertEqual(recommended.json()["results"], [])

    def test_other_team_cannot_discover_the_matter(self):
        created = self.intake(self.auth("demo-lawyer"))
        matter_id = created.json()["id"]
        matter = PotentialMatter.objects.get(pk=matter_id)
        material = MaterialRecord.objects.create(
            firm=matter.firm,
            matter=matter,
            state=MaterialRecord.HELD,
            marker="MARKER-HELD",
        )
        for username in ("demo-other-lawyer", "demo-isolated-lawyer"):
            headers = self.auth(username)
            for path in (
                f"/api/v1/search/?q={PARTY}",
                f"/api/v1/matters/{matter_id}/",
                "/api/v1/tasks/",
                "/api/v1/workbench/",
                f"/api/v1/materials/{material.id}/",
                f"/api/v1/matters/{matter_id}/analogous/",
            ):
                method = self.client.post if path.endswith("/analogous/") else self.client.get
                response = method(path, **headers)
                self.assertNotIn(PARTY, response.content.decode())
                self.assertNotIn("MARKER-HELD", response.content.decode())
            self.assertEqual(self.client.get(f"/api/v1/matters/{matter_id}/", **headers).status_code, 404)

        owner = self.auth("demo-lawyer")
        visible = self.client.get("/api/v1/workbench/", **owner)
        found = self.client.get("/api/v1/search/", {"q": PARTY}, **owner)
        tasks = self.client.get("/api/v1/tasks/", **owner)
        self.assertIn(PARTY, visible.content.decode())
        self.assertEqual(found.status_code, 200)
        self.assertEqual(found.json()["results"][0]["client_party"], PARTY)
        self.assertIn(PARTY, tasks.content.decode())
        self.assertEqual(self.client.get(f"/api/v1/materials/{material.id}/", **owner).json()["marker"], "MARKER-HELD")

    def test_material_states_and_worker_are_denied_by_default(self):
        matter = PotentialMatter.objects.create(
            firm=User.objects.get(username="demo-lawyer").firm,
            team=User.objects.get(username="demo-lawyer").memberships.get().team,
            created_by=User.objects.get(username="demo-lawyer"),
            client_party=PARTY,
            counterparty="示例买方",
            matter_type="货款争议",
            urgent_date=timezone.localdate(),
        )
        firm = matter.firm
        unassigned = MaterialRecord.objects.create(firm=firm, state=MaterialRecord.UNASSIGNED, marker="MARKER-UNASSIGNED")
        revoked = MaterialRecord.objects.create(
            firm=firm,
            matter=matter,
            state=MaterialRecord.REVOKED,
            marker="MARKER-REVOKED",
        )
        headers = self.auth("demo-lawyer")
        for material in (unassigned, revoked):
            response = self.client.get(f"/api/v1/materials/{material.id}/", **headers)
            self.assertEqual(response.status_code, 404)
            self.assertNotIn(material.marker, response.content.decode())
            self.assertIsNone(read_material_for_worker(material))
        held = MaterialRecord.objects.create(firm=firm, matter=matter, state=MaterialRecord.HELD, marker="MARKER-HELD")
        self.assertIsNone(read_material_for_worker(held))
        self.assertEqual(self.client.get(f"/api/v1/materials/{held.id}/", **headers).status_code, 200)

    def test_assistant_cannot_approve_own_action_and_admin_cannot_bypass(self):
        created = self.intake(self.auth("demo-assistant"), party="助理登记的主体")
        review = ReviewEvent.objects.get(matter_id=created.json()["id"])
        own = self.client.post(
            f"/api/v1/reviews/{review.id}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **self.auth("demo-assistant"),
        )
        self.assertEqual(own.status_code, 403)
        self.assertEqual(own.json()["detail"], "不能批准自己提交的操作")
        self.assertEqual(PotentialMatter.objects.get(pk=created.json()["id"]).status, PotentialMatter.CONFLICT_PENDING)

        admin_headers = self.auth("demo-admin")
        admin_decision = self.client.post(
            f"/api/v1/reviews/{review.id}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **admin_headers,
        )
        self.assertEqual(admin_decision.status_code, 404)
        self.assertNotIn("助理登记的主体", admin_decision.content.decode())
        self.client.force_login(User.objects.get(username="demo-admin"))
        browser_api = self.client.get("/api/v1/matters/", HTTP_X_CLIENT_VERSION="0.1.0")
        self.assertIn(browser_api.status_code, {401, 403})
        self.assertEqual(self.client.post(f"/manage/reviews/{review.id}/decide/").status_code, 404)
        self.assertEqual(self.client.get("/manage/devices/").status_code, 200)
        self.assertNotContains(self.client.get("/manage/audit/"), "助理登记的主体")
        self.client.force_login(User.objects.get(username="demo-lawyer"))
        self.assertEqual(self.client.get("/manage/devices/").status_code, 403)

    def test_disabling_a_device_and_locking_end_the_session(self):
        headers = self.auth("demo-lawyer")
        self.client.post("/api/v1/auth/lock/", content_type="application/json", **headers)
        locked = self.client.get("/api/v1/workbench/", **headers)
        self.assertEqual(locked.status_code, 401)

        headers = self.auth("demo-lawyer")
        self.client.force_login(User.objects.get(username="demo-admin"))
        device = Device.objects.get(device_key="device-demo-lawyer")
        self.assertEqual(self.client.post(f"/manage/devices/{device.id}/", {"action": "disable"}).status_code, 302)
        self.client.logout()
        disabled = self.client.get("/api/v1/workbench/", **headers)
        self.assertEqual(disabled.status_code, 401)
        self.assertIn("设备已停用", disabled.content.decode())
        again = self.login("demo-lawyer")
        self.assertEqual(again.status_code, 403)
        self.assertEqual(again.json()["detail"], "设备已停用")

    def test_admin_pages_register_devices_without_case_text(self):
        self.intake(self.auth("demo-lawyer"))
        self.client.force_login(User.objects.get(username="demo-admin"))
        lawyer = User.objects.get(username="demo-lawyer")
        registered = self.client.post(
            "/manage/devices/register/",
            {"user_id": lawyer.id, "label": "办公电脑", "device_key": "lawyer-office-1"},
        )
        self.assertEqual(registered.status_code, 302)
        page = self.client.get("/manage/devices/")
        self.assertContains(page, "办公电脑")
        self.assertContains(page, "lawyer-office-1")
        self.assertNotContains(page, PARTY)
        isolated = Device.objects.get(user__username="demo-isolated-lawyer")
        missing = self.client.post(f"/manage/devices/{isolated.id}/", {"action": "disable"})
        self.assertEqual(missing.status_code, 404)
        self.assertTrue(Device.objects.get(pk=isolated.id).enabled)
        audit = self.client.get("/manage/audit/")
        self.assertContains(audit, "登记设备")
        self.assertNotContains(audit, PARTY)
