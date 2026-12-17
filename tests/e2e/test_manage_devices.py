import os

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from playwright.sync_api import expect, sync_playwright

from apps.accounts.models import User


class ManageDeviceBrowserTests(StaticLiveServerTestCase):
    def test_admin_registers_and_disables_a_device_in_the_browser(self):
        call_command("seed_demo")
        admin = User.objects.get(username="demo-admin")
        admin.set_password("local-test-password")
        admin.save(update_fields=["password"])
        lawyer = User.objects.get(username="demo-lawyer")
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = os.path.join(os.environ.get("LOCALAPPDATA", ""), "ms-playwright")
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(f"{self.live_server_url}/manage/login/")
            page.locator("#id_username").fill("demo-admin")
            page.locator("#id_password").fill("local-test-password")
            page.get_by_role("button", name="进入管理端").click()
            page.get_by_role("link", name="设备").click()
            page.locator("#user_id").select_option(str(lawyer.id))
            page.locator("#label").fill("前台电脑")
            page.locator("#device_key").fill("front-desk-01")
            page.get_by_role("button", name="登记设备").click()
            expect(page.get_by_role("cell", name="前台电脑")).to_be_visible()
            page.get_by_role("button", name="停用").click()
            expect(page.get_by_role("cell", name="已停用")).to_be_visible()
            page.get_by_role("link", name="审计").click()
            expect(page.get_by_role("cell", name="停用设备")).to_be_visible()
            self.assertNotIn("秘密主体甲", page.content())
            page.close()
        finally:
            browser.close()
            playwright.stop()
