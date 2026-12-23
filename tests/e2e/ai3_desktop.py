"""用本机 OCR、真实材料工作进程入口和独立 Tauri 窗口复核 V05。"""
import os
from unittest import skipUnless

from django.conf import settings
from django.core.management import call_command
from django.test import LiveServerTestCase
from playwright.sync_api import expect

from scripts.ai3.check_ocr import sample
from tests.e2e.m3_desktop import database_call, desktop_window
from tests.integration.test_m2_materials import PASSWORD
from tests.integration.test_m7_ops import material_host


@skipUnless(os.environ.get("LAW_AI3_LIVE") == "1", "需要显式启用 AI-3 桌面测试")
class CoverageDesktop(LiveServerTestCase):
    host = "127.0.0.1"

    def test_page_review(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        host = material_host(self)
        matter, headers = host.filed_matter()
        response = host.upload(headers, matter, "coverage.pdf", sample(6), "ai3-live-import")
        self.assertEqual(response.status_code, 201)
        call_command("run_worker", "--once")
        with desktop_window() as (page, _, _):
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
            click("第 1 版 · coverage.pdf")
            panel = page.locator('[aria-label="逐页覆盖清单"]')
            expect(panel).to_contain_text("已提取 97 页 · 待核 3 页")
            expect(panel.locator("article")).to_have_count(100)
            click("只看待核页")
            expect(panel.locator("article")).to_have_count(3)
            for item in ("第 17 页 · 解析失败", "货款金额780元", "疑似接第 65 页", "表格单位不明确"):
                expect(panel).to_contain_text(item)
            click("查看原件第 66 页")
            expect(page.get_by_text("当前定位：第 66 页")).to_be_visible()
            self.assertTrue(page.locator('iframe[title="原件页面"]').get_attribute("src").endswith("#page=66"))
            print("100 页清单、待核筛选、OCR 候选、续表提示和原件定位参数通过")
            with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/materials/%s/" % response.json()["id"])) as reply:
                click("补算缺口")
            self.assertEqual(reply.value.status, 202)
            expect(panel).to_contain_text("正在排队")
            database_call(call_command, "run_worker", "--once")
            click("刷新清单")
            expect(panel).to_contain_text("复用 97 页")
            click("显示全部页")
            expect(panel).to_contain_text("Exhibit 100")
            print("补算复用 97 页，末页可读")
