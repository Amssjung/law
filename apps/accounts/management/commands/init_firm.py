"""Provision the first firm without enabling demo data or creating a superuser."""

import getpass
import sys

from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from apps.accounts.audit import record_audit
from apps.accounts.models import LawFirm, User
from apps.accounts.roles import ADMIN


class Command(BaseCommand):
    help = "初始化空库的首个律所与管理员。不会重置已有账号。"

    def add_arguments(self, parser):
        parser.add_argument("--name", required=True)
        parser.add_argument("--slug", required=True)
        parser.add_argument("--admin", required=True)
        parser.add_argument("--password-stdin", action="store_true")

    def handle(self, *args, **options):
        firm = LawFirm(name=options["name"].strip(), slug=options["slug"].strip())
        admin = User(username=options["admin"].strip())
        if LawFirm.objects.exists() or User.objects.exists():
            raise CommandError("仅可初始化空库")
        if options["password_stdin"]:
            password = sys.stdin.readline().rstrip("\r\n")
        else:
            password = getpass.getpass("管理员初始密码：")
            if password != getpass.getpass("再次输入："):
                raise CommandError("两次密码不一致")
        try:
            firm.full_clean()
            admin.full_clean(exclude=["password"])
            validate_password(password, admin)
        except ValidationError as exc:
            raise CommandError("，".join(exc.messages)) from exc
        admin.set_password(password)
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("LOCK TABLE accounts_lawfirm, accounts_user IN SHARE ROW EXCLUSIVE MODE")
            if LawFirm.objects.exists() or User.objects.exists():
                raise CommandError("仅可初始化空库")
            firm.save()
            admin.firm = firm
            admin.save()
            admin.groups.add(Group.objects.get_or_create(name=ADMIN)[0])
            record_audit(admin, "firm.initialize", "初始化律所")
        self.stdout.write("律所和管理员已建立，请登录管理端创建团队。")
