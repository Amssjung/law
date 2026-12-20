from django.conf import settings
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import LawFirm, Team, TeamMembership, User

FIRMS = (
    {"slug": "demo", "name": "演示律所"},
    {"slug": "isolated", "name": "隔离律所"},
)

DEMO_USERS = (
    {"username": "demo-admin", "display_name": "演示管理员", "firm": "demo", "group": "律所管理员"},
    {"username": "demo-lawyer", "display_name": "演示承办律师", "firm": "demo", "group": "承办律师"},
    {"username": "demo-assistant", "display_name": "演示助理", "firm": "demo", "group": "律师助理"},
    {"username": "demo-reviewer", "display_name": "演示审核人", "firm": "demo", "group": "指定审核人"},
    {"username": "demo-other-lawyer", "display_name": "演示其他团队律师", "firm": "demo", "group": "其他团队律师"},
    {"username": "demo-other-colleague", "display_name": "其他团队承办律师", "firm": "demo", "group": "承办律师"},
    {
        "username": "demo-isolated-lawyer",
        "display_name": "隔离律所律师",
        "firm": "isolated",
        "group": "承办律师",
    },
)

TEAMS = (
    {
        "firm": "demo",
        "slug": "lead",
        "name": "承办团队",
        "members": ("demo-lawyer", "demo-assistant", "demo-reviewer"),
    },
    {
        "firm": "demo",
        "slug": "other",
        "name": "其他团队",
        "members": ("demo-other-lawyer", "demo-other-colleague"),
    },
    {
        "firm": "isolated",
        "slug": "lead",
        "name": "隔离团队",
        "members": ("demo-isolated-lawyer",),
    },
)


class Command(BaseCommand):
    help = "Create fictional demo firms and accounts. Safe to run more than once."

    def handle(self, *args, **options):
        if settings.APP_ENV not in {"development", "test"}:
            raise CommandError("seed_demo only runs when APP_ENV is development or test")

        created_firms = 0
        firms = {}
        for spec in FIRMS:
            firm, created = LawFirm.objects.get_or_create(
                slug=spec["slug"],
                defaults={"name": spec["name"]},
            )
            firms[spec["slug"]] = firm
            created_firms += int(created)

        created_users = 0
        unset_passwords = 0
        for spec in DEMO_USERS:
            group, _group_created = Group.objects.get_or_create(name=spec["group"])
            user, created = User.objects.get_or_create(
                username=spec["username"],
                defaults={
                    "firm": firms[spec["firm"]],
                    "display_name": spec["display_name"],
                    "email": f"{spec['username']}@example.invalid",
                    "is_staff": False,
                    "is_superuser": False,
                },
            )
            if created:
                user.set_unusable_password()
                user.save(update_fields=["password"])
                created_users += 1
            user.groups.add(group)
            if not user.has_usable_password():
                unset_passwords += 1

        users = {user.username: user for user in User.objects.filter(username__in=[spec["username"] for spec in DEMO_USERS])}
        for spec in TEAMS:
            team, _created = Team.objects.get_or_create(
                firm=firms[spec["firm"]],
                slug=spec["slug"],
                defaults={"name": spec["name"]},
            )
            for username in spec["members"]:
                TeamMembership.objects.get_or_create(team=team, user=users[username])

        self.stdout.write(
            f"firms_created={created_firms} firms_total={LawFirm.objects.count()} "
            f"users_created={created_users} users_total={User.objects.count()}"
        )
        if unset_passwords:
            self.stdout.write(
                "演示账号已生成，密码尚未设置。"
                "请只在本机 .env 填写 DEMO_USER_PASSWORD，然后执行 set_demo_passwords。"
                "不要把密码写入仓库、日志或验收报告。"
            )
