from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import AuditEvent, Device, TeamMembership
from apps.practice.access import read_material_for_worker
from apps.practice.models import (
    AuthorizationScope,
    CaseMember,
    ConflictHit,
    MaterialRecord,
    PartyAlias,
    PotentialMatter,
    ReviewEvent,
)

User = get_user_model()
PASSWORD = "local-test-password"
NOTES = "交付经过只留在案件里"
RETURN_REASON = "委托范围还要补授权链条"


class M1FlowTests(TestCase):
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

    def auth(self, username):
        response = self.client.post(
            "/api/v1/auth/login/",
            data={"username": username, "password": PASSWORD, "device_key": f"device-{username}"},
            content_type="application/json",
            HTTP_X_CLIENT_VERSION="0.1.0",
        )
        self.assertEqual(response.status_code, 200, response.content)
        return {
            "HTTP_AUTHORIZATION": f"Bearer {response.json()['token']}",
            "HTTP_X_CLIENT_VERSION": "0.1.0",
        }

    def intake(self, headers, client, counterparty, related=""):
        return self.client.post(
            "/api/v1/matters/",
            data={
                "client_party": client,
                "counterparty": counterparty,
                "related_parties": related,
                "matter_type": "货款争议",
                "urgent_date": timezone.localdate().isoformat(),
            },
            content_type="application/json",
            **headers,
        )

    def clear_conflict(self, matter_id):
        review = ReviewEvent.objects.get(matter_id=matter_id, kind=ReviewEvent.CONFLICT)
        response = self.client.post(
            f"/api/v1/reviews/{review.id}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **self.auth("demo-reviewer"),
        )
        self.assertEqual(response.status_code, 200, response.content)
        return review

    def engage(self, headers, matter_id, scope="货款争议"):
        interviewed = self.client.post(
            f"/api/v1/matters/{matter_id}/interview/",
            data={"notes": NOTES},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(interviewed.status_code, 200, interviewed.content)
        confirmed = self.client.post(
            f"/api/v1/matters/{matter_id}/engagement/",
            data={
                "scope": scope,
                "instruction_authority": "客户本人",
                "authorization_basis": "书面委托",
            },
            content_type="application/json",
            **headers,
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)

    def add_peer(self):
        lawyer = User.objects.get(username="demo-lawyer")
        peer = User.objects.create_user(
            username="demo-peer",
            password=PASSWORD,
            firm=lawyer.firm,
            display_name="同团队另一律师",
        )
        peer.groups.add(Group.objects.get(name="承办律师"))
        TeamMembership.objects.create(team=lawyer.memberships.get().team, user=peer)
        Device.objects.create(firm=lawyer.firm, user=peer, label="peer", device_key="device-demo-peer")
        return peer

    def test_conflict_screen_uses_existing_parties_and_aliases(self):
        lawyer = User.objects.get(username="demo-lawyer")
        PotentialMatter.objects.create(
            firm=lawyer.firm,
            team=lawyer.memberships.get().team,
            created_by=lawyer,
            status=PotentialMatter.DECLINED,
            client_party="历史客户甲",
            counterparty="对方丙",
            related_parties="关联公司乙",
            matter_type="历史事项",
            urgent_date=timezone.localdate(),
            interview_notes="历史访谈不应出现",
        )
        isolated = User.objects.get(username="demo-isolated-lawyer")
        PotentialMatter.objects.create(
            firm=isolated.firm,
            team=isolated.memberships.get().team,
            created_by=isolated,
            client_party="历史客户甲",
            counterparty="隔离对方",
            matter_type="隔离事项",
            urgent_date=timezone.localdate(),
        )
        PartyAlias.objects.create(firm=lawyer.firm, canonical_name="示例买方", alias="买方甲")
        PartyAlias.objects.create(firm=isolated.firm, canonical_name="历史客户甲", alias="别所别名")
        headers = self.auth("demo-assistant")

        client_hit = self.intake(headers, "历史 客户甲", "全新对方")
        self.assertEqual(client_hit.status_code, 201, client_hit.content)
        self.assertNotIn("历史访谈不应出现", client_hit.content.decode())
        matched = client_hit.json()["conflict_hits"][0]
        self.assertEqual(matched["reason"], "与现有或历史客户相同")
        self.assertEqual(matched["matched_name"], "历史客户甲")
        self.assertEqual(matched["matched_role"], "客户")
        self.assertEqual(matched["source_role"], "客户")
        self.assertIn("本所现有及历史事项", matched["scope"])
        self.assertIn("主体别名", matched["scope"])
        self.assertNotIn("other_matter", matched)

        related_hit = self.intake(headers, "另一客户", "关联公司乙")
        related = related_hit.json()["conflict_hits"][0]
        self.assertEqual(related["reason"], "与已登记关联方相同")
        self.assertEqual(related["source_role"], "对方主体")
        self.assertEqual(related["matched_name"], "关联公司乙")

        counter_hit = self.intake(headers, "第三客户", "全新对方二", "对方丙，另一个名字")
        counter = counter_hit.json()["conflict_hits"][0]
        self.assertEqual(counter["reason"], "与已登记对方主体相同")
        self.assertEqual(counter["source_role"], "关联方")
        self.assertEqual(counter["matched_name"], "对方丙")

        alias_hit = self.intake(headers, "第四客户", "买方甲")
        alias = alias_hit.json()["conflict_hits"][0]
        self.assertEqual(alias["reason"], "与主体别名相同")
        self.assertEqual(alias["matched_name"], "示例买方")
        self.assertEqual(alias["matched_role"], "别名")
        self.assertEqual(alias["source_role"], "对方主体")

        untouched = self.intake(headers, "别所别名", "没有的对方")
        self.assertEqual(untouched.json()["conflict_hits"][0]["reason"], "检索范围内未发现相同主体")
        self.assertNotIn("待指定人员初筛", untouched.content.decode())

        historical = PotentialMatter.objects.create(
            firm=User.objects.get(username="demo-lawyer").firm,
            team=User.objects.get(username="demo-lawyer").memberships.get().team,
            created_by=User.objects.get(username="demo-lawyer"),
            status=PotentialMatter.DECLINED,
            client_party="别名甲",
            counterparty="无关对方",
            matter_type="历史事项",
            urgent_date=timezone.localdate(),
        )
        firm = historical.firm
        PartyAlias.objects.create(firm=firm, canonical_name="标准公司", alias="别名甲")
        PartyAlias.objects.create(firm=firm, canonical_name="标准公司", alias="别名乙")
        PartyAlias.objects.create(firm=firm, canonical_name="标准公司", alias="中间名")
        PartyAlias.objects.create(firm=firm, canonical_name="中间名", alias="别名丙")
        sibling = self.intake(headers, "别名客户", "别名乙")
        sibling_hit = sibling.json()["conflict_hits"][0]
        self.assertEqual(sibling_hit["reason"], "与主体别名相同")
        self.assertIn("标准公司", sibling_hit["matched_name"])
        self.assertIn("别名甲", sibling_hit["matched_name"])
        self.assertEqual(
            ConflictHit.objects.get(matter_id=sibling.json()["id"]).other_matter_id,
            historical.id,
        )
        chained = self.intake(headers, "链式客户", "别名丙")
        chained_ids = set(
            ConflictHit.objects.filter(matter_id=chained.json()["id"]).values_list("other_matter_id", flat=True)
        )
        self.assertIn(historical.id, chained_ids)
        self.assertTrue(any("标准公司" in hit["matched_name"] and "别名甲" in hit["matched_name"] for hit in chained.json()["conflict_hits"]))

    def test_desktop_flow_from_intake_through_filing(self):
        lawyer = User.objects.get(username="demo-lawyer")
        reviewer = User.objects.get(username="demo-reviewer")
        historical = PotentialMatter.objects.create(
            firm=lawyer.firm,
            team=lawyer.memberships.get().team,
            created_by=lawyer,
            status=PotentialMatter.DECLINED,
            client_party="示例供应商",
            counterparty="旧对方",
            related_parties="旧关联",
            matter_type="历史事项",
            urgent_date=timezone.localdate(),
            interview_notes="历史访谈不应出现",
        )
        PartyAlias.objects.create(firm=lawyer.firm, canonical_name="示例供应商", alias="供应商甲")
        self.add_peer()
        assistant = self.auth("demo-assistant")
        created = self.intake(assistant, "新客户丙", "买方甲", "供应商甲")
        self.assertEqual(created.status_code, 201, created.content)
        matter_id = created.json()["id"]
        hit = created.json()["conflict_hits"][0]
        self.assertEqual(hit["reason"], "与主体别名相同")
        self.assertEqual(hit["matched_name"], "示例供应商")
        self.assertEqual(hit["source_role"], "关联方")
        self.assertIn("主体别名", hit["scope"])
        self.assertNotIn("历史访谈不应出现", created.content.decode())
        self.assertEqual(ConflictHit.objects.get(matter_id=matter_id).other_matter_id, historical.id)

        reviewer_headers = self.auth("demo-reviewer")
        listed = self.client.get("/api/v1/reviews/", **reviewer_headers)
        conflict = ReviewEvent.objects.get(matter_id=matter_id, kind=ReviewEvent.CONFLICT)
        row = next(item for item in listed.json()["results"] if item["id"] == conflict.id)
        self.assertEqual(row["status"], "pending")
        self.assertTrue(row["can_decide"])
        self.assertEqual(row["decision_label"], "放行")
        self.assertEqual(row["conflict_hits"][0]["reason"], "与主体别名相同")
        lawyer_early = self.auth("demo-lawyer")
        lawyer_conflict = self.client.post(
            f"/api/v1/reviews/{conflict.id}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **lawyer_early,
        )
        self.assertEqual(lawyer_conflict.status_code, 404)
        self.clear_conflict(matter_id)
        self.engage(assistant, matter_id)

        reviewer_again = self.client.get("/api/v1/reviews/", **reviewer_headers)
        self.assertNotIn(NOTES, reviewer_again.content.decode())
        peer = self.auth("demo-peer")
        material = MaterialRecord.objects.create(
            firm=lawyer.firm,
            matter_id=matter_id,
            state=MaterialRecord.HELD,
            marker="MARKER-CASE",
        )
        self.assertEqual(self.client.get(f"/api/v1/matters/{matter_id}/", **peer).status_code, 200)
        self.assertEqual(self.client.get(f"/api/v1/materials/{material.id}/", **peer).status_code, 200)

        submitted = self.client.post(
            f"/api/v1/matters/{matter_id}/file/",
            data={"responsible_lawyer_id": lawyer.id},
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(submitted.status_code, 200, submitted.content)
        self.assertEqual(submitted.json()["detail"], "已提交立案申请")
        self.assertNotEqual(submitted.json()["detail"], "当前身份不能立案")
        self.assertEqual(submitted.json()["status"], ReviewEvent.PENDING)
        self.assertEqual(submitted.json()["engagement_snapshot"]["scope"], "货款争议")
        self.assertEqual(submitted.json()["responsible_lawyer_id"], lawyer.id)
        self.assertFalse(submitted.json()["can_decide"])
        self.assertEqual(PotentialMatter.objects.get(pk=matter_id).status, PotentialMatter.CLEARED)
        file_review = ReviewEvent.objects.get(matter_id=matter_id, kind=ReviewEvent.FILE_CASE)
        duplicate = self.client.post(
            f"/api/v1/matters/{matter_id}/file/",
            data={"responsible_lawyer_id": lawyer.id},
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(duplicate.status_code, 200, duplicate.content)
        self.assertEqual(ReviewEvent.objects.filter(matter_id=matter_id, kind=ReviewEvent.FILE_CASE).count(), 1)

        lawyer_headers = self.auth("demo-lawyer")
        waiting = self.client.get("/api/v1/reviews/", **lawyer_headers)
        file_row = next(item for item in waiting.json()["results"] if item["id"] == file_review.id)
        self.assertEqual(file_row["status"], "pending")
        self.assertTrue(file_row["can_decide"])
        self.assertTrue(file_row["is_responsible_lawyer"])
        self.assertEqual(file_row["decision_label"], "确认立案")
        self.assertEqual(file_row["responsible_lawyer_name"], "演示承办律师")
        own = self.client.post(
            f"/api/v1/reviews/{file_review.id}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(own.status_code, 403)
        self.assertEqual(own.json()["detail"], "不能批准自己提交的操作")
        before = self.client.get("/api/v1/workbench/", **lawyer_headers)
        self.assertIn(file_review.id, [item["id"] for item in before.json()["pending_review"]])
        reviewer_desk = self.client.get("/api/v1/workbench/", **reviewer_headers)
        self.assertNotIn(file_review.id, [item["id"] for item in reviewer_desk.json()["pending_review"]])
        reviewer_blocked = self.client.post(
            f"/api/v1/reviews/{file_review.id}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **reviewer_headers,
        )
        self.assertEqual(reviewer_blocked.status_code, 403)
        self.assertEqual(reviewer_blocked.json()["detail"], "立案由承办律师确认")
        self.assertEqual(PotentialMatter.objects.get(pk=matter_id).status, PotentialMatter.CLEARED)

        confirmed = self.client.post(
            f"/api/v1/reviews/{file_review.id}/decide/",
            data={"decision": "approve", "comment": "同意由承办律师立案"},
            content_type="application/json",
            **lawyer_headers,
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        self.assertEqual(confirmed.json()["status"], ReviewEvent.APPROVED)
        self.assertEqual(confirmed.json()["comment"], "同意由承办律师立案")
        matter = PotentialMatter.objects.get(pk=matter_id)
        self.assertEqual(matter.status, PotentialMatter.FILED)
        self.assertEqual(matter.assignee_id, lawyer.id)
        self.assertNotEqual(matter.assignee_id, reviewer.id)
        self.assertEqual(
            set(CaseMember.objects.filter(matter=matter).values_list("user__username", flat=True)),
            {"demo-lawyer", "demo-assistant"},
        )
        self.assertFalse(CaseMember.objects.filter(matter=matter, user=reviewer).exists())

        refreshed = self.client.get(f"/api/v1/matters/{matter_id}/", **assistant)
        self.assertEqual(refreshed.status_code, 200, refreshed.content)
        self.assertEqual(refreshed.json()["status"], PotentialMatter.FILED)
        self.assertEqual(refreshed.json()["assignee_name"], "演示承办律师")
        assistant_desk = self.client.get("/api/v1/workbench/", **assistant)
        self.assertIn("新客户丙", assistant_desk.content.decode())
        lawyer_desk = self.client.get("/api/v1/workbench/", **lawyer_headers)
        self.assertIn("新客户丙", lawyer_desk.content.decode())
        self.assertNotIn(file_review.id, [item["id"] for item in lawyer_desk.json()["pending_review"]])

        for headers in (reviewer_headers, peer):
            hidden = self.client.get(f"/api/v1/matters/{matter_id}/", **headers)
            desk = self.client.get("/api/v1/workbench/", **headers)
            tasks = self.client.get("/api/v1/tasks/", **headers)
            found = self.client.get("/api/v1/search/", {"q": "新客户丙"}, **headers)
            blocked = self.client.get(f"/api/v1/materials/{material.id}/", **headers)
            self.assertEqual(hidden.status_code, 404)
            self.assertNotIn("新客户丙", hidden.content.decode())
            self.assertNotIn("新客户丙", desk.content.decode())
            self.assertNotIn("新客户丙", tasks.content.decode())
            self.assertNotIn("新客户丙", found.content.decode())
            self.assertNotIn(NOTES, hidden.content.decode())
            self.assertEqual(blocked.status_code, 404)
            self.assertNotIn("MARKER-CASE", blocked.content.decode())
        self.assertEqual(self.client.get(f"/api/v1/materials/{material.id}/", **assistant).json()["marker"], "MARKER-CASE")
        self.assertEqual(self.client.get(f"/api/v1/materials/{material.id}/", **lawyer_headers).json()["marker"], "MARKER-CASE")
        self.assertIsNone(read_material_for_worker(material))

        scope = AuthorizationScope.objects.get(matter=matter, user=lawyer, purpose="办案")
        scope.revoked_at = timezone.now()
        scope.save(update_fields=["revoked_at"])
        self.assertTrue(CaseMember.objects.filter(matter=matter, user=lawyer).exists())
        revoked = self.client.get(f"/api/v1/matters/{matter_id}/", **lawyer_headers)
        self.assertEqual(revoked.status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/materials/{material.id}/", **lawyer_headers).status_code, 404)
        scope.revoked_at = None
        scope.save(update_fields=["revoked_at"])
        CaseMember.objects.filter(matter=matter, user=lawyer).delete()
        self.assertEqual(self.client.get(f"/api/v1/matters/{matter_id}/", **lawyer_headers).status_code, 404)
        CaseMember.objects.create(matter=matter, user=lawyer, role_name="承办律师")
        self.assertEqual(self.client.get(f"/api/v1/matters/{matter_id}/", **lawyer_headers).status_code, 200)

        event = AuditEvent.objects.get(action="review.file_case", target_id=file_review.id)
        self.assertEqual(event.target_type, "review")
        self.assertEqual(event.summary, "已决定审核事项")
        self.assertNotIn("新客户丙", event.summary)
        self.assertNotIn(NOTES, event.summary)
        self.client.force_login(User.objects.get(username="demo-admin"))
        page = self.client.get("/manage/audit/")
        self.assertContains(page, f"review {file_review.id}")
        self.assertNotContains(page, "新客户丙")
        self.assertNotContains(page, NOTES)
        self.assertNotContains(page, "货款争议")

    def test_returned_filing_records_the_version_and_resubmits(self):
        lawyer = User.objects.get(username="demo-lawyer")
        assistant = self.auth("demo-assistant")
        created = self.intake(assistant, "退回主体丁", "全新对方")
        matter_id = created.json()["id"]
        self.clear_conflict(matter_id)
        self.engage(assistant, matter_id, scope="第一版委托范围")
        submitted = self.client.post(
            f"/api/v1/matters/{matter_id}/file/",
            data={"responsible_lawyer_id": lawyer.id},
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(submitted.status_code, 200, submitted.content)
        first = ReviewEvent.objects.get(matter_id=matter_id, kind=ReviewEvent.FILE_CASE)
        lawyer_headers = self.auth("demo-lawyer")
        missing = self.client.post(
            f"/api/v1/reviews/{first.id}/decide/",
            data={"decision": "return", "comment": "先退回"},
            content_type="application/json",
            **lawyer_headers,
        )
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(missing.json()["detail"], "请填写退回原因")
        self.assertEqual(ReviewEvent.objects.get(pk=first.id).status, ReviewEvent.PENDING)

        returned = self.client.post(
            f"/api/v1/reviews/{first.id}/decide/",
            data={"decision": "return", "comment": "先退回", "return_reason": RETURN_REASON},
            content_type="application/json",
            **lawyer_headers,
        )
        self.assertEqual(returned.status_code, 200, returned.content)
        self.assertEqual(returned.json()["status"], ReviewEvent.RETURNED)
        self.assertEqual(returned.json()["return_reason"], RETURN_REASON)
        self.assertEqual(PotentialMatter.objects.get(pk=matter_id).status, PotentialMatter.CLEARED)
        assistant_reviews = self.client.get("/api/v1/reviews/", **assistant)
        visible = next(item for item in assistant_reviews.json()["results"] if item["id"] == first.id)
        self.assertEqual(visible["status"], "returned")
        self.assertEqual(visible["return_reason"], RETURN_REASON)
        self.assertEqual(visible["engagement_snapshot"]["scope"], "第一版委托范围")

        self.engage(assistant, matter_id, scope="第二版委托范围")
        again = self.client.post(
            f"/api/v1/matters/{matter_id}/file/",
            data={"responsible_lawyer_id": lawyer.id},
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(again.status_code, 200, again.content)
        self.assertEqual(again.json()["detail"], "已提交立案申请")
        self.assertEqual(again.json()["resubmitted_from_id"], first.id)
        self.assertEqual(again.json()["engagement_snapshot"]["scope"], "第二版委托范围")
        self.assertEqual(ReviewEvent.objects.get(pk=first.id).engagement_snapshot["scope"], "第一版委托范围")
        second = ReviewEvent.objects.get(pk=again.json()["id"])
        approved = self.client.post(
            f"/api/v1/reviews/{second.id}/decide/",
            data={"decision": "approve", "comment": "按第二版确认"},
            content_type="application/json",
            **lawyer_headers,
        )
        self.assertEqual(approved.status_code, 200, approved.content)
        matter = PotentialMatter.objects.get(pk=matter_id)
        self.assertEqual(matter.status, PotentialMatter.FILED)
        self.assertEqual(matter.scope, "第二版委托范围")
        self.assertEqual(matter.assignee_id, lawyer.id)
        event = AuditEvent.objects.get(action="review.file_case", target_id=second.id)
        self.assertEqual(event.target_type, "review")
        self.assertNotIn("第二版委托范围", event.summary)
        self.assertNotIn(RETURN_REASON, event.summary)
        self.client.force_login(User.objects.get(username="demo-admin"))
        page = self.client.get("/manage/audit/")
        self.assertContains(page, f"review {second.id}")
        self.assertNotContains(page, "第二版委托范围")
        self.assertNotContains(page, RETURN_REASON)
        self.assertNotContains(page, "退回主体丁")
        self.assertNotContains(page, NOTES)

    def test_pending_filing_does_not_keep_an_older_engagement(self):
        lawyer = User.objects.get(username="demo-lawyer")
        assistant = self.auth("demo-assistant")
        created = self.intake(assistant, "版本客户", "全新对方")
        matter_id = created.json()["id"]
        self.clear_conflict(matter_id)
        self.engage(assistant, matter_id, scope="第一版委托范围")
        submitted = self.client.post(
            f"/api/v1/matters/{matter_id}/file/",
            data={"responsible_lawyer_id": lawyer.id},
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(submitted.status_code, 200, submitted.content)
        self.assertEqual(submitted.json()["engagement_snapshot"]["scope"], "第一版委托范围")
        blocked = self.client.post(
            f"/api/v1/matters/{matter_id}/engagement/",
            data={
                "scope": "第二版委托范围",
                "instruction_authority": "客户本人",
                "authorization_basis": "书面委托",
            },
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(blocked.status_code, 403)
        self.assertIn("不能修改委托内容", blocked.json()["detail"])
        self.assertEqual(PotentialMatter.objects.get(pk=matter_id).scope, "第一版委托范围")
        same = self.client.post(
            f"/api/v1/matters/{matter_id}/file/",
            data={"responsible_lawyer_id": lawyer.id},
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(same.json()["id"], submitted.json()["id"])
        self.assertEqual(same.json()["engagement_snapshot"]["scope"], "第一版委托范围")

        matter = PotentialMatter.objects.get(pk=matter_id)
        matter.scope = "第二版委托范围"
        matter.save(update_fields=["scope", "updated_at"])
        lawyer_headers = self.auth("demo-lawyer")
        stale = self.client.post(
            f"/api/v1/reviews/{submitted.json()['id']}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **lawyer_headers,
        )
        self.assertEqual(stale.status_code, 400)
        self.assertIn("已经变化", stale.json()["detail"])
        matter.refresh_from_db()
        self.assertEqual(matter.scope, "第二版委托范围")
        self.assertEqual(matter.status, PotentialMatter.CLEARED)
        self.assertEqual(ReviewEvent.objects.get(pk=submitted.json()["id"]).status, ReviewEvent.PENDING)

        again = self.client.post(
            f"/api/v1/matters/{matter_id}/file/",
            data={"responsible_lawyer_id": lawyer.id},
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(again.status_code, 200, again.content)
        self.assertEqual(again.json()["engagement_snapshot"]["scope"], "第二版委托范围")
        self.assertEqual(again.json()["resubmitted_from_id"], submitted.json()["id"])
        retired = ReviewEvent.objects.get(pk=submitted.json()["id"])
        self.assertEqual(retired.status, ReviewEvent.RETURNED)
        self.assertEqual(retired.return_reason, "委托内容已变化，原申请失效")
        reviewer_blocked = self.client.post(
            f"/api/v1/reviews/{again.json()['id']}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **self.auth("demo-reviewer"),
        )
        self.assertEqual(reviewer_blocked.status_code, 403)
        self.assertEqual(reviewer_blocked.json()["detail"], "立案由承办律师确认")
        approved = self.client.post(
            f"/api/v1/reviews/{again.json()['id']}/decide/",
            data={"decision": "approve", "comment": "按第二版确认"},
            content_type="application/json",
            **lawyer_headers,
        )
        self.assertEqual(approved.status_code, 200, approved.content)
        matter.refresh_from_db()
        self.assertEqual(matter.status, PotentialMatter.FILED)
        self.assertEqual(matter.scope, "第二版委托范围")
        self.assertEqual(matter.assignee_id, lawyer.id)

    def test_self_filing_can_be_reassigned_or_withdrawn(self):
        lawyer = User.objects.get(username="demo-lawyer")
        peer = self.add_peer()
        lawyer_headers = self.auth("demo-lawyer")
        assistant = self.auth("demo-assistant")
        reviewer = self.auth("demo-reviewer")
        created = self.intake(lawyer_headers, "自办客户", "全新对方")
        matter_id = created.json()["id"]
        self.clear_conflict(matter_id)
        self.engage(lawyer_headers, matter_id, scope="委托范围甲")

        own_detail = self.client.get(f"/api/v1/matters/{matter_id}/", **lawyer_headers)
        own_ids = [item["id"] for item in own_detail.json()["candidate_lawyers"]]
        self.assertIn(peer.id, own_ids)
        self.assertNotIn(lawyer.id, own_ids)
        assistant_detail = self.client.get(f"/api/v1/matters/{matter_id}/", **assistant)
        assistant_ids = [item["id"] for item in assistant_detail.json()["candidate_lawyers"]]
        self.assertIn(lawyer.id, assistant_ids)
        self.assertIn(peer.id, assistant_ids)

        blocked = self.client.post(
            f"/api/v1/matters/{matter_id}/file/",
            data={"responsible_lawyer_id": lawyer.id},
            content_type="application/json",
            **lawyer_headers,
        )
        self.assertEqual(blocked.status_code, 400)
        self.assertIn("不能把自己指定为承办律师", blocked.json()["detail"])
        self.assertFalse(ReviewEvent.objects.filter(matter_id=matter_id, kind=ReviewEvent.FILE_CASE).exists())

        matter = PotentialMatter.objects.get(pk=matter_id)
        stuck = ReviewEvent.objects.create(
            firm_id=matter.firm_id,
            matter=matter,
            kind=ReviewEvent.FILE_CASE,
            requested_by=lawyer,
            summary="立案申请",
            responsible_lawyer=lawyer,
            engagement_snapshot={
                "scope": matter.scope,
                "instruction_authority": matter.instruction_authority,
                "authorization_basis": matter.authorization_basis,
            },
        )

        def pending_ids(headers):
            desk = self.client.get("/api/v1/workbench/", **headers)
            self.assertEqual(desk.status_code, 200, desk.content)
            return [item["id"] for item in desk.json()["pending_review"]]

        self.assertNotIn(stuck.id, pending_ids(lawyer_headers))
        self.assertNotIn(stuck.id, pending_ids(reviewer))
        self.assertNotIn(stuck.id, pending_ids(assistant))
        own = self.client.post(
            f"/api/v1/reviews/{stuck.id}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **lawyer_headers,
        )
        self.assertEqual(own.status_code, 403)
        self.assertEqual(own.json()["detail"], "不能批准自己提交的操作")
        reviewer_blocked = self.client.post(
            f"/api/v1/reviews/{stuck.id}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **reviewer,
        )
        self.assertEqual(reviewer_blocked.status_code, 403)
        self.assertEqual(reviewer_blocked.json()["detail"], "立案由承办律师确认")
        still_self = self.client.post(
            f"/api/v1/matters/{matter_id}/file/",
            data={"responsible_lawyer_id": lawyer.id},
            content_type="application/json",
            **lawyer_headers,
        )
        self.assertEqual(still_self.status_code, 400)
        self.assertEqual(ReviewEvent.objects.get(pk=stuck.id).status, ReviewEvent.PENDING)

        visible = self.client.get("/api/v1/reviews/", **lawyer_headers)
        stuck_row = next(item for item in visible.json()["results"] if item["id"] == stuck.id)
        self.assertFalse(stuck_row["can_decide"])
        self.assertTrue(stuck_row["can_withdraw"])

        moved = self.client.post(
            f"/api/v1/matters/{matter_id}/file/",
            data={"responsible_lawyer_id": peer.id},
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(moved.status_code, 200, moved.content)
        self.assertNotEqual(moved.json()["id"], stuck.id)
        self.assertEqual(moved.json()["detail"], "已提交立案申请")
        self.assertEqual(moved.json()["responsible_lawyer_id"], peer.id)
        self.assertEqual(moved.json()["resubmitted_from_id"], stuck.id)
        self.assertEqual(moved.json()["engagement_snapshot"]["scope"], "委托范围甲")
        retired = ReviewEvent.objects.get(pk=stuck.id)
        self.assertEqual(retired.status, ReviewEvent.RETURNED)
        self.assertEqual(retired.return_reason, "承办律师已变更，原申请失效")
        self.assertEqual(PotentialMatter.objects.get(pk=matter_id).status, PotentialMatter.CLEARED)
        peer_headers = self.auth("demo-peer")
        self.assertIn(moved.json()["id"], pending_ids(peer_headers))
        self.assertNotIn(moved.json()["id"], pending_ids(lawyer_headers))
        self.assertNotIn(moved.json()["id"], pending_ids(reviewer))
        peer_withdraw = self.client.post(f"/api/v1/reviews/{moved.json()['id']}/withdraw/", **peer_headers)
        self.assertEqual(peer_withdraw.status_code, 403)
        self.assertEqual(peer_withdraw.json()["detail"], "只有提交人可以撤回立案申请")
        reviewer_withdraw = self.client.post(f"/api/v1/reviews/{moved.json()['id']}/withdraw/", **reviewer)
        self.assertEqual(reviewer_withdraw.status_code, 403)
        self.assertEqual(reviewer_withdraw.json()["detail"], "只有提交人可以撤回立案申请")
        hidden_withdraw = self.client.post(f"/api/v1/reviews/{moved.json()['id']}/withdraw/", **lawyer_headers)
        self.assertEqual(hidden_withdraw.status_code, 404)
        approved = self.client.post(
            f"/api/v1/reviews/{moved.json()['id']}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **peer_headers,
        )
        self.assertEqual(approved.status_code, 200, approved.content)
        filed = PotentialMatter.objects.get(pk=matter_id)
        self.assertEqual(filed.status, PotentialMatter.FILED)
        self.assertEqual(filed.scope, "委托范围甲")
        self.assertEqual(filed.assignee_id, peer.id)
        members = set(CaseMember.objects.filter(matter=filed).values_list("user__username", flat=True))
        self.assertEqual(members, {"demo-assistant", "demo-peer"})

        second = self.intake(lawyer_headers, "撤回客户", "另一对方")
        second_id = second.json()["id"]
        self.clear_conflict(second_id)
        self.engage(lawyer_headers, second_id, scope="委托范围乙")
        second_matter = PotentialMatter.objects.get(pk=second_id)
        waiting = ReviewEvent.objects.create(
            firm_id=second_matter.firm_id,
            matter=second_matter,
            kind=ReviewEvent.FILE_CASE,
            requested_by=lawyer,
            summary="立案申请",
            responsible_lawyer=lawyer,
            engagement_snapshot={
                "scope": second_matter.scope,
                "instruction_authority": second_matter.instruction_authority,
                "authorization_basis": second_matter.authorization_basis,
            },
        )
        conflict = ReviewEvent.objects.get(matter_id=second_id, kind=ReviewEvent.CONFLICT)
        conflict_withdraw = self.client.post(f"/api/v1/reviews/{conflict.id}/withdraw/", **lawyer_headers)
        self.assertEqual(conflict_withdraw.status_code, 400)
        self.assertEqual(conflict_withdraw.json()["detail"], "这项审核不能撤回")
        outsider = self.client.post(
            f"/api/v1/reviews/{waiting.id}/withdraw/",
            **self.auth("demo-other-lawyer"),
        )
        self.assertEqual(outsider.status_code, 404)
        withdrawn = self.client.post(f"/api/v1/reviews/{waiting.id}/withdraw/", **lawyer_headers)
        self.assertEqual(withdrawn.status_code, 200, withdrawn.content)
        self.assertEqual(withdrawn.json()["detail"], "已撤回立案申请")
        self.assertEqual(withdrawn.json()["status"], ReviewEvent.RETURNED)
        self.assertEqual(withdrawn.json()["return_reason"], "申请人撤回")
        self.assertFalse(withdrawn.json()["can_withdraw"])
        edited = self.client.post(
            f"/api/v1/matters/{second_id}/engagement/",
            data={
                "scope": "撤回后的委托范围",
                "instruction_authority": "客户本人",
                "authorization_basis": "书面委托",
            },
            content_type="application/json",
            **lawyer_headers,
        )
        self.assertEqual(edited.status_code, 200, edited.content)
        resubmitted = self.client.post(
            f"/api/v1/matters/{second_id}/file/",
            data={"responsible_lawyer_id": peer.id},
            content_type="application/json",
            **lawyer_headers,
        )
        self.assertEqual(resubmitted.status_code, 200, resubmitted.content)
        self.assertEqual(resubmitted.json()["responsible_lawyer_id"], peer.id)
        self.assertEqual(resubmitted.json()["resubmitted_from_id"], waiting.id)
        self.assertIn(resubmitted.json()["id"], pending_ids(peer_headers))
        finished = self.client.post(
            f"/api/v1/reviews/{resubmitted.json()['id']}/decide/",
            data={"decision": "approve"},
            content_type="application/json",
            **peer_headers,
        )
        self.assertEqual(finished.status_code, 200, finished.content)
        reopened = PotentialMatter.objects.get(pk=second_id)
        self.assertEqual(reopened.status, PotentialMatter.FILED)
        self.assertEqual(reopened.scope, "撤回后的委托范围")
        self.assertEqual(reopened.assignee_id, peer.id)
        event = AuditEvent.objects.get(action="review.file_case.withdraw", target_id=waiting.id)
        self.assertEqual(event.summary, "撤回立案申请")
        self.assertNotIn("撤回客户", event.summary)
        self.assertNotIn("委托范围乙", event.summary)

        third = self.intake(lawyer_headers, "改派客户", "第三个对方")
        third_id = third.json()["id"]
        self.clear_conflict(third_id)
        self.engage(lawyer_headers, third_id, scope="委托范围丙")
        third_matter = PotentialMatter.objects.get(pk=third_id)
        deadlocked = ReviewEvent.objects.create(
            firm_id=third_matter.firm_id,
            matter=third_matter,
            kind=ReviewEvent.FILE_CASE,
            requested_by=lawyer,
            summary="立案申请",
            responsible_lawyer=lawyer,
            engagement_snapshot={
                "scope": third_matter.scope,
                "instruction_authority": third_matter.instruction_authority,
                "authorization_basis": third_matter.authorization_basis,
            },
        )
        replaced = self.client.post(
            f"/api/v1/matters/{third_id}/file/",
            data={"responsible_lawyer_id": lawyer.id},
            content_type="application/json",
            **assistant,
        )
        self.assertEqual(replaced.status_code, 200, replaced.content)
        self.assertNotEqual(replaced.json()["id"], deadlocked.id)
        self.assertEqual(replaced.json()["responsible_lawyer_id"], lawyer.id)
        self.assertEqual(ReviewEvent.objects.get(pk=deadlocked.id).return_reason, "立案申请已重新提交，原申请失效")
        self.assertIn(replaced.json()["id"], pending_ids(lawyer_headers))
        self.assertTrue(replaced.json()["can_decide"] is False)
        lawyer_can = self.client.get("/api/v1/reviews/", **lawyer_headers)
        row = next(item for item in lawyer_can.json()["results"] if item["id"] == replaced.json()["id"])
        self.assertTrue(row["can_decide"])
        self.assertEqual(row["decision_label"], "确认立案")

    def test_admin_registers_alias_for_screening(self):
        self.client.force_login(User.objects.get(username="demo-lawyer"))
        self.assertEqual(self.client.get("/manage/aliases/").status_code, 403)
        self.client.force_login(User.objects.get(username="demo-admin"))
        created = self.client.post(
            "/manage/aliases/change/",
            {"canonical_name": "示例买方", "alias": "买方甲"},
        )
        self.assertEqual(created.status_code, 302)
        page = self.client.get("/manage/aliases/")
        self.assertContains(page, "示例买方")
        self.assertContains(page, "买方甲")
        duplicate = self.client.post(
            "/manage/aliases/change/",
            {"canonical_name": "另一个主体", "alias": "买方甲"},
        )
        self.assertContains(duplicate, "这个别名已经登记", status_code=400)
        audit = self.client.get("/manage/audit/")
        self.assertContains(audit, "登记主体别名")
        self.assertNotContains(audit, "买方甲")
        self.assertNotContains(audit, "示例买方")
        isolated = User.objects.get(username="demo-isolated-lawyer")
        foreign = PartyAlias.objects.create(firm=isolated.firm, canonical_name="隔离主体", alias="隔离别名")
        missing = self.client.post("/manage/aliases/change/", {"action": "delete", "alias_id": foreign.id})
        self.assertEqual(missing.status_code, 404)
        self.assertTrue(PartyAlias.objects.filter(pk=foreign.id).exists())
        self.client.logout()
        hit = self.intake(self.auth("demo-assistant"), "新客户", "买方甲")
        self.assertEqual(hit.status_code, 201, hit.content)
        self.assertEqual(hit.json()["conflict_hits"][0]["reason"], "与主体别名相同")
        self.assertEqual(hit.json()["conflict_hits"][0]["matched_name"], "示例买方")
