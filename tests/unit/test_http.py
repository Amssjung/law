from django.contrib.auth.models import Group
from django.test import TestCase

from apps.accounts.models import User
from config.version import MIN_CLIENT_VERSION, SERVICE_VERSION


class HttpSkeletonTests(TestCase):
    def test_login_page_opens(self):
        response = self.client.get("/manage/login/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "律所管理端")

    def test_health_reports_database_and_version(self):
        response = self.client.get("/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["database"], "ok")
        self.assertEqual(response.json()["service_version"], SERVICE_VERSION)
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_old_client_cannot_write(self):
        response = self.client.get("/api/v1/compatibility/", {"client_version": "0.0.1"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["compatible"])
        self.assertFalse(response.json()["write_allowed"])
        self.assertEqual(response.json()["min_client_version"], MIN_CLIENT_VERSION)

    def test_case_account_cannot_open_manage_home(self):
        user = User.objects.create_user(username="lawyer", password="local-test-password")
        user.groups.add(Group.objects.create(name="承办律师"))
        self.client.force_login(user)
        response = self.client.get("/manage/")
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "不能进入管理端", status_code=403)
