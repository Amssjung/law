"""虚构案卷。内部复核通过后验证操作版本、改稿及收入归属变化。"""
import os
from unittest import skipUnless

from django.conf import settings
from django.test import LiveServerTestCase, override_settings
from playwright.sync_api import expect

from tests.e2e.m3_desktop import database_call, desktop_window
from tests.integration.test_ai11_documents import Work
from tests.integration.test_m2_materials import PASSWORD


@skipUnless(os.environ.get("LAW_AI11_LIVE") == "1", "需要显式启用 AI-11 桌面测试")
@override_settings(MODEL_BACKEND="fixture")
class DocumentDesktop(Work, LiveServerTestCase):
    host = "127.0.0.1"

    def test_lawyer_checks_submission_and_invalidation(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        self.prepare()
        balance = self.reconcile()
        original = "尚欠70万元。协商分两期支付60万元。"
        self.act(self.start(original, balance["id"]))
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
            panel = page.locator('[aria-label="方案文书复核"]')
            button("文书草稿与独立复核").click()
            expect(panel).to_contain_text("待另一位律师复核")
            preview = panel.locator('[aria-label="送审稿预览"]')
            expect(preview).to_contain_text("致示例客户")
            expect(preview).to_contain_text(original)
            expect(preview).not_to_contain_text("客户书面同意方案")
            expect(panel).to_contain_text("700000.00 CNY")
            expect(panel).to_contain_text("争议待核")
            expect(panel).to_contain_text("第 1 页")
            approve = button("通过本版内部复核")
            expect(approve).to_be_disabled()
            panel.get_by_role("checkbox", name="已独立核对", exact=False).check()
            approve.click()
            expect(panel).to_contain_text("本版内部复核通过")
            print("助理提交、律师查看三项核算依据和和解分歧、确认后内部复核通过")
            editor = panel.get_by_label("送审条款")
            editor.fill(original.replace("两期", "三期"))
            expect(panel).not_to_contain_text("本版内部复核通过")
            button("核对并提交新版本").click()
            expect(panel).to_contain_text("反对使用本稿")
            expect(preview).to_have_count(0)
            expect(editor).to_have_value(original)
            button("重新核验文书").click()
            expect(panel).to_contain_text("变更未通过，不能沿用旧复核")
            print("两期改三期，旧批准清除，拒绝稿不回填")
            database_call(lambda: self.act(self.read()))
            button("重新核验文书").click()
            expect(panel).to_contain_text("待另一位律师复核")
            database_call(lambda: self.attribute(self.receipt, "unverified"))
            panel.get_by_role("checkbox", name="已独立核对", exact=False).check()
            approve.click()
            expect(panel).to_contain_text("文书版本或依据已变化")
            expect(editor).to_have_count(0)
            button("文书草稿与独立复核").click()
            expect(panel).to_contain_text("旧复核已失效")
            expect(panel).not_to_contain_text("700000.00 CNY")
            button("关闭文书").click()
            expect(editor).to_have_count(0)
            print("跨会话撤回归属，拒绝迟到审批，重读不再展示旧核算")
