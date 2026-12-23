"""AI-14 交接前后，旧申请不能代替当前身份与权限。"""
from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import User
from apps.practice.models import AuthorizationScope, CaseMember, PotentialMatter, ReviewEvent
from tests.integration import test_m1_flow as flow


def intake(test, username="demo-assistant"):
    host = flow.M1FlowTests(methodName="test_desktop_flow_from_intake_through_filing")
    host.client = test.client
    host.setUp()
    headers = host.auth(username)
    result = host.intake(headers, "虚构交接甲方", "虚构交接乙方")
    test.assertEqual(result.status_code, 201)
    mid = result.json()["id"]
    host.clear_conflict(mid)
    host.engage(headers, mid)
    return host, headers, mid


class FilingChanges(TestCase):
    def setUp(self):
        self.host, self.assistant, self.mid = intake(self)
        self.user = User.objects.get(username="demo-lawyer")
        self.lawyer = self.host.auth(self.user.username)
        self.path = f"/api/v1/matters/{self.mid}/"

    def submit(self):
        return self.client.post(self.path + "file/", {"responsible_lawyer_id": self.user.pk},
                                content_type="application/json", **self.assistant)

    def decide(self, rid, action="approve"):
        return self.client.post(f"/api/v1/reviews/{rid}/decide/", {"decision": action, "return_reason": "核对"},
                                content_type="application/json", **self.lawyer)

    def assert_hidden(self, headers):
        for path in ("/api/v1/reviews/", "/api/v1/workbench/"):
            response = self.client.get(path, **headers)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("虚构交接甲方", response.content.decode())
            self.assertNotIn(self.mid, [row.get("matter_id") for row in response.json().get("pending_review", [])])

    def test_disabled_lawyer_is_not_a_candidate_even_with_old_id(self):
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.path, **self.assistant).json()["candidate_lawyers"], [])
        self.assertEqual(self.submit().status_code, 400)
        self.assertFalse(ReviewEvent.objects.filter(matter_id=self.mid, kind=ReviewEvent.FILE_CASE).exists())

    def test_removed_lawyer_cannot_act_on_waiting_review(self):
        rid = self.submit().json()["id"]
        self.user.memberships.all().delete()
        self.assert_hidden(self.lawyer)
        for action in ("approve", "return"):
            self.assertEqual(self.decide(rid, action).status_code, 403)
        self.assertEqual(ReviewEvent.objects.get(pk=rid).status, ReviewEvent.PENDING)
        self.assertEqual(PotentialMatter.objects.get(pk=self.mid).status, PotentialMatter.CLEARED)

    def test_departed_requester_not_regranted_and_old_reviews_hidden(self):
        rid = self.submit().json()["id"]
        User.objects.get(username="demo-assistant").memberships.all().delete()
        self.assert_hidden(self.assistant)
        self.assertEqual(self.client.post(f"/api/v1/reviews/{rid}/withdraw/", **self.assistant).status_code, 404)
        self.assertEqual(self.decide(rid).status_code, 200)
        self.assertEqual(list(CaseMember.objects.filter(matter_id=self.mid).values_list("user_id", flat=True)),
                         [self.user.pk])
        self.assert_hidden(self.assistant)
        self.assert_hidden(self.host.auth("demo-reviewer"))
        AuthorizationScope.objects.filter(matter_id=self.mid).update(revoked_at=timezone.now())
        self.assert_hidden(self.lawyer)
