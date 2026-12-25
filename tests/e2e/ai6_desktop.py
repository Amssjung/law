"""独立 Tauri 窗口复核 AI-6。仅测试库与虚构数据。"""
import os
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from playwright.sync_api import expect

from apps.practice.models import AuthorizationScope
from tests.e2e.desk_server import DeskServerTestCase, desk_window
from tests.e2e.m3_desktop import database_call
from tests.integration.test_ai3_coverage import volume
from tests.integration.test_m2_materials import PASSWORD
from tests.integration.test_m7_ops import material_host


@skipUnless(os.environ.get("LAW_AI6_LIVE") == "1", "需要显式启用 AI-6 桌面测试")
@override_settings(MODEL_BACKEND="off")
class ReviewDesktop(DeskServerTestCase):
    host = "127.0.0.1"

    def test_report_and_recheck(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        host = material_host(self)
        matter, headers = host.filed_matter()
        files = [
            ("one.txt", "签约方：甲公司。云舟项目已付清。2026年5月5日签约。".encode()),
            ("two.txt", "收款方：乙公司。云舟结算单并未到账。2025-06-01 通知。".encode()),
            ("pages.pdf", volume()),
        ]
        for i, (name, content) in enumerate(files):
            response = host.upload(headers, matter, name, content, f"ai6-live-{i}")
            self.assertEqual(response.status_code, 201)
            with patch.dict(os.environ, LAW_OCR_PYTHON=""):
                call_command("run_worker", "--once")

        with desk_window(self) as (base, page):
            def click(name):
                page.get_by_role("button", name=name, exact=True).click()

            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            page.get_by_placeholder("https://firm.example", exact=True).fill(base)
            click("连接本所服务")
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(PASSWORD)
            click("进入工作台")
            click("接谈")
            click("示例客户 · 已立案")
            panel = page.locator('[aria-label="首轮阅卷"]')
            click("开始阅卷")
            for value in ("扫描 99 页 · 未完成 3 页", "甲公司", "乙公司", "已付清", "并未到账", "委托收款"):
                expect(panel).to_contain_text(value)
            click("主体线索 · 2")
            expect(panel).to_contain_text("收款方 · 乙公司")
            click("时间线 · 2")
            expect(panel.locator("article").first).to_contain_text("2025-06-01")
            click("逐页清单 · 102")
            panel.get_by_role("button", name="下一组").click()
            expect(panel.locator("article").first).to_contain_text("第 19 页")
            panel.get_by_role("checkbox").check()
            expect(panel.locator("article")).to_have_count(3)
            for value in ("解析失败", "扫描或图形页", "表格单位不明确", "疑似接第 65 页"):
                expect(panel).to_contain_text(value)
            print("三份材料及 102 页清单、分页、待核筛选、主体、付款差异和时间线通过")
            click("关闭阅卷")
            expect(panel.locator("article")).to_have_count(0)
            click("开始阅卷")
            expect(panel).to_contain_text("乙公司")
            database_call(lambda: AuthorizationScope.objects.filter(
                matter_id=matter, user__username="demo-lawyer").update(revoked_at=timezone.now()))
            with page.expect_response(lambda r: r.url.endswith("/volume-review/") and r.request.method == "GET") as resp:
                click("重新阅卷")
            self.assertEqual(resp.value.status, 404)
            expect(panel).to_contain_text("没有可查看的记录")
            expect(panel).not_to_contain_text("乙公司")
            print("关闭清除和撤权后重读 404，无旧摘录")
