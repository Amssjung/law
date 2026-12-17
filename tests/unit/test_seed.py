import os
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.accounts.models import LawFirm, Team, TeamMembership, User


class SeedDemoTests(TestCase):
    def test_second_run_does_not_duplicate_rows(self):
        call_command("seed_demo")
        firms = LawFirm.objects.count()
        users = User.objects.count()
        groups = Group.objects.count()
        teams = Team.objects.count()
        memberships = TeamMembership.objects.count()
        call_command("seed_demo")
        self.assertEqual(LawFirm.objects.count(), firms)
        self.assertEqual(User.objects.count(), users)
        self.assertEqual(Group.objects.count(), groups)
        self.assertEqual(Team.objects.count(), teams)
        self.assertEqual(TeamMembership.objects.count(), memberships)
        self.assertGreaterEqual(teams, 3)
        self.assertFalse(TeamMembership.objects.filter(user__username="demo-admin").exists())
        self.assertGreaterEqual(firms, 2)
        self.assertGreaterEqual(users, 6)
        admin = User.objects.get(username="demo-admin")
        self.assertFalse(admin.has_usable_password())
        self.assertFalse(admin.is_staff)
        self.assertFalse(admin.is_superuser)

    def test_password_command_does_not_reset_an_existing_password(self):
        call_command("seed_demo")
        with patch.dict(os.environ, {"DEMO_USER_PASSWORD": "first-local-password"}):
            call_command("set_demo_passwords")
        admin = User.objects.get(username="demo-admin")
        admin.set_password("chosen-by-operator")
        admin.save(update_fields=["password"])
        with patch.dict(os.environ, {"DEMO_USER_PASSWORD": "later-local-password"}):
            call_command("set_demo_passwords")
        admin.refresh_from_db()
        self.assertTrue(admin.check_password("chosen-by-operator"))

    def test_password_command_requires_a_local_value(self):
        call_command("seed_demo")
        with patch.dict(os.environ, {"DEMO_USER_PASSWORD": ""}, clear=False):
            os.environ.pop("DEMO_USER_PASSWORD", None)
            with self.assertRaises(CommandError):
                call_command("set_demo_passwords")
