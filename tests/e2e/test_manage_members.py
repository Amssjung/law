import os

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from playwright.sync_api import expect, sync_playwright

from apps.accounts.models import User


class ManageMemberBrowserTests(StaticLiveServerTestCase):
    def test_admin_registers_member_and_sees_backup_status(self):
        call_command("seed_demo")
        admin = User.objects.get(username="demo-admin")
        admin.set_password("local-test-password")
        admin.save(update_fields=["password"])
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = os.path.join(os.environ.get("LOCALAPPDATA", ""), "ms-playwright")
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(f"{self.live_server_url}/manage/login/")
            page.locator("#id_username").fill("demo-admin")
            page.locator("#id_password").fill("local-test-password")
            page.get_by_role("button", name="进入管理端").click()
            expect(page.get_by_text("最近备份")).to_be_visible()
            expect(page.get_by_text("此页只显示服务和备份状态，不展示案卷正文。")).to_be_visible()
            page.get_by_role("link", name="团队").click()
            page.locator("#name").fill("新建试点团队")
            page.locator("#slug").fill("pilot-team")
            page.get_by_role("button", name="创建团队").click()
            expect(page.get_by_role("heading", name="新建试点团队")).to_be_visible()
            page.get_by_role("link", name="成员").click()
            page.locator("#username").fill("pilot-lawyer")
            page.locator("#display_name").fill("试点律师")
            page.locator("#password").fill("local-test-password")
            page.locator("#role").select_option("承办律师")
            page.get_by_role("button", name="登记成员").click()
            expect(page.get_by_role("cell", name="pilot-lawyer")).to_be_visible()
            page.get_by_role("row", name="pilot-lawyer").get_by_role("button", name="停用").click()
            expect(page.get_by_role("row", name="pilot-lawyer").get_by_text("已停用")).to_be_visible()
            page.get_by_role("link", name="审计").click()
            expect(page.get_by_role("cell", name="登记成员")).to_be_visible()
            expect(page.get_by_role("cell", name="停用账号")).to_be_visible()
            self.assertNotIn("示例客户", page.content())
            page.close()
        finally:
            browser.close()
            playwright.stop()
