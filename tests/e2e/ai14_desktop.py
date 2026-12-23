"""在重建桌面上补验 M1 立案候选、改派与撤回。"""
import os
from unittest import skipUnless

from django.conf import settings
from django.test import TransactionTestCase
from playwright.sync_api import expect

from apps.accounts.models import TeamMembership, User
from apps.practice.models import ReviewEvent
from tests.e2e.m3_desktop import database_call, desktop_window
from tests.e2e.m4_desktop import local_asgi
from tests.integration.test_ai14_filing import intake
from tests.integration.test_m1_flow import PASSWORD


@skipUnless(os.environ.get("LAW_AI14_LIVE") == "1", "显式启用交接前桌面复验")
class FilingDesktop(TransactionTestCase):
    def test_no_peer_reassign_and_withdraw(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        host, _, mid = intake(self, "demo-lawyer")

        def add_candidates():
            peer = host.add_peer()
            other = User.objects.get(username="demo-other-colleague")
            TeamMembership.objects.create(team=peer.memberships.get().team, user=other)
            return str(peer.pk), str(other.pk)

        def history():
            return list(ReviewEvent.objects.filter(matter_id=mid, kind=ReviewEvent.FILE_CASE)
                        .order_by("pk").values_list("status", "return_reason"))

        with local_asgi() as base, desktop_window() as (page, _, _playwright):
            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            page.get_by_placeholder("https://firm.example", exact=True).fill(base)
            button("连接本所服务").click()
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(PASSWORD)
            button("进入工作台").click()
            button("接谈").click()
            button("虚构交接甲方 · 冲突已放行").click()
            expect(page.get_by_text("本团队没有其他承办律师", exact=False)).to_be_visible()
            expect(button("提交立案申请")).to_have_count(0)
            first, second = database_call(add_candidates)
            button("刷新").click()
            choice = page.get_by_role("combobox", name="承办律师", exact=False)
            choice.select_option(first)
            button("提交立案申请").click()
            expect(page.get_by_text("拟承办律师：同团队另一律师", exact=True)).to_be_visible()
            choice.select_option(second)
            button("重新指定承办律师").click()
            expect(page.get_by_text("拟承办律师：其他团队承办律师", exact=True)).to_be_visible()
            button("撤回申请").click()
            expect(button("提交立案申请")).to_be_visible()
            self.assertEqual(database_call(history), [
                (ReviewEvent.RETURNED, "承办律师已变更，原申请失效"),
                (ReviewEvent.RETURNED, "申请人撤回"),
            ])
            print("无候选时禁止提交，新增同团队律师后改派使旧申请失效，撤回后两份申请均已退回")
