"""显式启动独立 Tauri 测试窗口和本机模型，仅限隔离测试库。"""
import os
from unittest import skipUnless

from django.conf import settings
from django.core.management import call_command
from django.test import LiveServerTestCase, override_settings
from playwright.sync_api import expect

from apps.accounts.models import AuditEvent
from apps.practice.evaluation import TIMELINE
from apps.practice.models import AnalysisRun, FactStatement, SkillSuggestion
from tests.e2e.m3_desktop import database_call, desktop_window
from tests.integration.test_m2_materials import PASSWORD
from tests.integration.test_m7_ops import material_host


@skipUnless(os.environ.get("LAW_AI2_LIVE") == "1", "需要显式启用联合分析桌面测试")
@override_settings(MODEL_BACKEND="ollama")
class AnalysisDesktop(LiveServerTestCase):
    host = "127.0.0.1"

    def test_review_and_cancel(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        self.assertEqual(settings.OLLAMA_BASE_URL, "http://127.0.0.1:11434")
        host = material_host(self)
        matter, headers = host.filed_matter()
        ids = []
        for i, text in enumerate(TIMELINE):
            result = host.upload(headers, matter, f"ai2-{i}.txt", text.encode(), f"ai2-live-{i}")
            ids.append(str(result.json()["id"]))
        call_command("run_worker", "--once")
        with desktop_window() as (page, _, _):
            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            def action(name):
                with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/analysis/")) as reply:
                    button(name).click()
                self.assertTrue(reply.value.ok, reply.value.status)
                return reply.value.json()["run"]

            def work():
                database_call(call_command, "run_worker", "--once")
                button("刷新进度").click()

            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            page.get_by_placeholder("https://firm.example", exact=True).fill(self.live_server_url)
            button("连接本所服务").click()
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(PASSWORD)
            button("进入工作台").click()
            button("接谈").click()
            button("示例客户 · 已立案").click()
            panel = page.locator("section").filter(has=page.get_by_role("heading", name="建议与决定")).last
            panel.locator("select").first.select_option(ids[0])
            joint = page.locator('[aria-label="联合分析"]')
            start = action("发起联合分析")
            self.assertFalse(start["simulated"])
            self.assertEqual(start["status"], "active")
            work()
            expect(joint.get_by_text("所选页事实 · 已完成", exact=False)).to_be_visible()
            expect(joint.locator("blockquote")).to_have_count(0)
            print("单一分支完成后未展示半成品")
            work()
            expect(joint.get_by_text("联合分析 · 等待核对")).to_be_visible()
            expect(joint.locator("blockquote")).to_have_count(3)
            for text in TIMELINE:
                expect(joint).to_contain_text(text.split("：")[1][:10])
            self.assertEqual(action("已核对两路候选，请汇总")["status"], "active")
            work()
            expect(joint.get_by_text("联合分析 · 已汇总")).to_be_visible()
            expect(joint).to_contain_text("时间线候选 2 条")
            self.assertEqual(database_call(lambda: AuditEvent.objects.filter(action="analysis.complete").count()), 1)
            self.assertFalse(database_call(lambda: FactStatement.objects.exists() or SkillSuggestion.objects.exists()))
            print("本机模型双来源分歧、人工核对、单次汇总及业务隔离通过")
            action("发起联合分析")
            self.assertEqual(action("取消分析")["status"], "cancelled")
            work()
            expect(joint.get_by_text("联合分析 · 已取消")).to_be_visible()
            self.assertEqual(database_call(lambda: AnalysisRun.objects.filter(status="complete").count()), 1)
            print("取消后没有额外汇总")
