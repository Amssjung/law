"""显式启用的 Tauri 验证。仅使用隔离库、虚构材料与模拟模型。"""
import os
from unittest import skipUnless

from django.conf import settings
from django.test import LiveServerTestCase, override_settings
from playwright.sync_api import expect

from tests.e2e.m3_desktop import desktop_window
from tests.integration.test_ai4_provenance import Scenario
from tests.integration.test_m2_materials import PASSWORD


@skipUnless(os.environ.get("LAW_AI4_LIVE") == "1", "需要显式启用 AI-4 桌面测试")
@override_settings(MODEL_BACKEND="fixture")
class ProvenanceDesktop(Scenario, LiveServerTestCase):
    host = "127.0.0.1"

    def test_revoke_after_draft(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        self.prepare()
        balance = self.reconcile()
        # Scenario 使用 host 保存测试助手，LiveServerTestCase 用同名属性构造地址。
        self.host = type(self).host
        with desktop_window() as (page, _, _):
            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            page.get_by_placeholder("https://firm.example", exact=True).fill(self.live_server_url)
            button("连接本所服务").click()
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(PASSWORD)
            button("进入工作台").click()
            button("接谈").click()
            button("示例客户 · 已立案").click()
            report = page.locator('[aria-label="来源与影响"]')
            expect(report).to_contain_text("700000.00 CNY · 当前核算")
            report.locator("summary").click()
            expect(report.get_by_text("采纳自候选", exact=False)).to_be_visible()
            report.locator("select").select_option(str(balance["id"]))
            page.get_by_placeholder("客户指示", exact=True).fill("客户书面同意本方案")
            page.get_by_placeholder("待确认的方案", exact=True).fill("依据核算方案协商")
            button("记下决策").click()
            button("确认这个方案").click()
            button("生成对外草稿").click()
            draft = page.get_by_text("对外草稿：", exact=False)
            expect(draft).to_be_visible()
            expect(page.get_by_text("核对余额：700000.00", exact=True)).to_be_visible()
            print("来源、候选、显式引用、审核和模拟草稿通过")
            writes = []
            def observe_write(request):
                # Tauri 清理对照窗口会发起无业务参数的本机 IPC。其余写操作均须捕获。
                if (request.url == "http://ipc.localhost/close_comparison" and request.method == "POST"
                        and request.post_data in (None, "", "{}")):
                    return
                if request.method in ("POST", "PUT", "PATCH", "DELETE"):
                    writes.append(request.url)

            page.on("request", observe_write)
            page.locator("summary").filter(has_text="临时改写草稿").click()
            editor = page.get_by_label("临时改写草稿", exact=True)
            editor.fill("临时改写，仅当前窗口。")
            editor.blur()
            self.assertFalse(writes)
            print("一次临时改写未提交任何业务或记忆请求")
            button("撤回归属，转待核").click()
            expect(report).to_contain_text("历史核算，停止引用")
            expect(report).to_contain_text("草稿回执")
            expect(report).to_contain_text("依据失效，需复核")
            expect(button("生成对外草稿")).to_be_disabled()
            expect(draft).to_have_count(0)
            expect(editor).to_have_count(0)
            expect(page.get_by_text("核对余额：尚未核对", exact=True)).to_be_visible()
            print("撤回后旧草稿清除、审批历史保留、履行页面同步更新")
