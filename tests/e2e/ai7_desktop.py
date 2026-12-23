"""V08。隔离管理浏览器及桌面联动，不调用外部服务。"""
import os
from unittest import skipUnless

from django.conf import settings
from django.test import LiveServerTestCase, override_settings
from playwright.sync_api import expect

from tests.e2e.m3_desktop import desktop_window
from tests.integration.test_ai7_legal import PATH, SAMPLE
from tests.integration.test_m2_materials import PASSWORD
from tests.integration.test_m7_ops import material_host


@skipUnless(os.environ.get("LAW_AI7_LIVE") == "1", "需要显式启用 AI-7 桌面测试")
@override_settings(MODEL_BACKEND="off")
class LegalDesktop(LiveServerTestCase):
    host = "127.0.0.1"

    def test_admin_review_then_verify(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        material_host(self).filed_matter()
        with desktop_window() as (page, _, playwright), playwright.chromium.launch(headless=True) as browser:
            def login(username):
                site = browser.new_page()
                site.goto(self.live_server_url + PATH)
                site.locator("#id_username").fill(username)
                site.locator("#id_password").fill(PASSWORD)
                site.get_by_role("button", name="进入管理端").click()
                expect(site.get_by_role("heading", name="本地法源库")).to_be_visible()
                return site

            admin = login("demo-admin")
            admin.locator("input[type=file]").set_input_files(
                {"name": "demo.json", "mimeType": "application/json", "buffer": SAMPLE})
            admin.get_by_role("button", name="提交复核").click()
            expect(admin.locator("article")).to_contain_text("待复核")
            reviewer = login("demo-reviewer")
            reviewer.locator("summary").click()
            expect(reviewer.locator("blockquote").first).to_contain_text("纸质签收单")
            self.assertNotIn("示例客户", reviewer.content())
            reviewer.get_by_role("checkbox").check()
            reviewer.get_by_role("button", name="批准并替换整库").click()
            expect(reviewer.locator("article")).to_contain_text("已启用")
            print("管理端独立账号提交、查看原文、批准通过")

            def click(name):
                page.get_by_role("button", name=name, exact=True).click()

            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            page.get_by_placeholder("https://firm.example", exact=True).fill(self.live_server_url)
            click("连接本所服务")
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(PASSWORD)
            click("进入工作台")
            click("接谈")
            click("示例客户 · 已立案")
            click("开始阅卷")
            panel = page.locator('[aria-label="专业分析与法源核验"]')
            expect(panel).to_contain_text("2026-06-30")
            panel.get_by_label("获准目录").select_option(label="甲域 · 模拟交付规则 · 第七条")
            panel.get_by_label("争议起日").fill("2024-12-31")
            panel.get_by_label("待核引文").fill("纸质签收单")
            click("核对法源")
            expect(panel).to_contain_text("版本和引文逐字匹配")
            expect(panel.locator("blockquote")).to_contain_text("模拟旧版")
            panel.get_by_label("争议起日").fill("2025-01-01")
            expect(panel.locator("blockquote")).to_have_count(0)
            click("核对法源")
            expect(panel).to_contain_text("指定引文未在相应原文中逐字找到")
            expect(panel.locator("blockquote")).to_contain_text("模拟新版")
            panel.get_by_label("法域（多个用顿号分隔）").fill("甲域、乙域")
            click("核对法源")
            expect(panel).to_contain_text("涉及多个法域")
            expect(panel.locator("blockquote")).to_have_count(2)
            print("桌面历史版本、错误引文、修改即清除及跨域待核通过")
            reviewer.get_by_role("button", name="撤回本批").click()
            expect(reviewer.locator("article")).to_contain_text("已撤回")
            click("核对法源")
            expect(page.get_by_text("本所法源库已变更或停用，请重新阅卷")).to_be_visible()
            expect(panel).to_have_count(0)
            click("开始阅卷")
            expect(panel).to_contain_text("没有可用的获准法源库")
            print("撤回后旧请求失效，新报告不含旧原文")
