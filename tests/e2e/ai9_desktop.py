"""仅限本机独立测试库。验证个人偏好实际影响顺序，反馈与撤回可见。"""
import os
import time
from unittest import skipUnless

from django.conf import settings
from django.core.management import call_command
from django.test import override_settings
from playwright.sync_api import expect

from apps.accounts.models import AuditEvent
from apps.practice.analysis import process_analysis
from apps.practice.models import ReviewMemory
from tests.e2e.desk_server import DeskServerTestCase, desk_window
from tests.e2e.m3_desktop import database_call
from tests.integration.test_m2_materials import PASSWORD
from tests.integration.test_m7_ops import material_host


@skipUnless(os.environ.get("LAW_AI9_LIVE") == "1", "需要显式启用 AI-9 桌面测试")
@override_settings(MODEL_BACKEND="fixture")
class MemoryDesktop(DeskServerTestCase):
    host = "127.0.0.1"

    def test_preference_feedback_and_withdrawal(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        host = material_host(self)
        matter, headers = host.filed_matter()
        upload = host.upload(headers, matter, "ai9.txt", "2026-03-02 已收到第二批货物。".encode(), "ai9-memory-001")
        self.assertEqual(upload.status_code, 201)
        call_command("run_worker", "--once")
        with desk_window(self) as (base, page):
            receipts = {"analysis": [], "memory": []}
            probes = []

            def observe(response):
                if response.request.method == "POST":
                    for name in receipts:
                        if response.url.endswith(f"/{name}/"):
                            receipts[name].append(response.status)
                            probes.append((response.headers.get("x-law-probe"), name, response.status))

            page.on("response", observe)

            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            def work():
                end = time.monotonic() + 10
                while not database_call(process_analysis):
                    if time.monotonic() > end:
                        self.fail("等待任务超时")
                    time.sleep(0.1)
                with page.expect_response(lambda r: r.url.endswith("/analysis/")):
                    button("刷新进度").click()

            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            page.get_by_placeholder("https://firm.example", exact=True).fill(base)
            button("连接本所服务").click()
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(PASSWORD)
            button("进入工作台").click()
            button("阅读偏好与共享清单 ＋").click()
            page.get_by_label("记忆项目").select_option("quote_first")
            button("保存设置").click()
            expect(button("停用")).to_be_visible()
            button("阅读偏好与共享清单 −").click()
            button("接谈").click()
            button("示例客户 · 已立案").click()
            panel = page.locator("section").filter(has=page.get_by_role("heading", name="建议与决定")).last
            panel.locator("select").first.select_option(str(upload.json()["id"]))
            joint = page.locator('[aria-label="联合分析"]')
            button("发起联合分析").click()
            expect(button("取消分析")).to_be_visible()
            work()
            work()
            expect(joint).to_contain_text("私人阅读偏好 · 原文在前")
            quote = joint.locator("blockquote").first
            self.assertIn("材料", quote.evaluate("e => e.previousElementSibling.textContent"))
            self.assertIn("已收到", quote.evaluate("e => e.nextElementSibling.textContent"))
            button("已核对两路候选，请汇总").click()
            expect(joint).to_contain_text("联合分析 · 处理中")
            work()
            expect(joint).to_contain_text("联合分析 · 已汇总")
            button("本案记忆与纠错 ＋").click()
            joint.get_by_label("记忆项目").select_option("acceptance")
            button("记录本轮纠错").click()
            expect(joint).to_contain_text("已标记 1 轮")
            expect(joint).not_to_contain_text("重复 0 次")
            stats = joint.get_by_role("region", name="私人复验记录")
            expect(stats).to_contain_text("自报复发率 · 暂无明确评价")
            button("发起联合分析").click()
            expect(button("取消分析")).to_be_visible()
            work()
            work()
            expect(joint).to_contain_text("已标记 1 轮")
            button("已核对两路候选，请汇总").click()
            expect(joint).to_contain_text("联合分析 · 处理中")
            work()
            expect(joint).to_contain_text("本轮私人复验 · 未评价")
            button("问题仍出现").click()
            expect(joint).to_contain_text("本轮私人复验 · 问题仍出现")
            expect(stats).to_contain_text("自报复发率 · 1/1（100%）")
            button("发起联合分析").click()
            expect(button("取消分析")).to_be_visible()
            work()
            work()
            button("已核对两路候选，请汇总").click()
            expect(joint).to_contain_text("联合分析 · 处理中")
            work()
            expect(stats).to_contain_text("本轮私人复验 · 未评价")
            button("问题未再出现").click()
            expect(stats).to_contain_text("自报复发率 · 1/2（50%）")
            stats.get_by_label("复验轮次").select_option(index=1)
            expect(stats).to_contain_text("历史复验 · 分析 #")
            button("有帮助").click()
            expect(stats).to_contain_text("自报复发率 · 0/1（0%）")
            expect(stats).to_contain_text("有帮助 1 · 不适用 0 · 未评价 0")
            button("清除评价").click()
            expect(stats).to_contain_text("有帮助 0 · 不适用 0 · 未评价 1")
            stats.get_by_label("复验轮次").select_option(index=0)
            expect(stats).to_contain_text("本轮私人复验 · 问题未再出现")
            print("三轮个人复验，明确回答 1/2，改评 0/1，清除历史不影响当前轮次")
            button("撤回").click()
            button("确认撤回").click()
            expect(joint.get_by_label("阅读与核对提示")).not_to_contain_text("已标记")
            expect(stats).to_have_count(0)
            button("本案记忆与纠错 −").click()
            button("阅读偏好与共享清单 ＋").click()
            button("停用").click()
            button("确认停用").click()
            expect(joint.get_by_label("阅读与核对提示")).to_have_count(0)
            self.assertIn("已收到", quote.evaluate("e => e.parentElement.firstElementChild.textContent"))
            self.assertEqual(database_call(lambda: ReviewMemory.objects.filter(status="active").count()), 0)
            print("桌面写入回执", receipts, flush=True)
            self.assertEqual(receipts, {"analysis": [201, 200] * 3, "memory": [200] * 8})
            if os.environ.get("LAW_TRACE_WSGI") == "1":
                self.assertEqual([p[0] for p in probes], [str(n) for n in range(1, 15)])
                print("client_write_receipts", probes, flush=True)
            for action, count in [("analysis.start", 3), ("analysis.review", 3), ("analysis.complete", 3),
                                  ("memory.create", 2), ("memory.assess", 4), ("memory.withdraw", 1), ("memory.pause", 1)]:
                self.assertEqual(database_call(lambda: AuditEvent.objects.filter(action=action).count()), count)
            print("原文前置、人工汇总、本人纠错、撤回与恢复默认顺序通过")
