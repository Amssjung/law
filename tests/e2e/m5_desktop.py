"""单机 Windows 履行与归档验收。仅使用临时库、临时 WebView2 配置和虚构材料。"""

import os
from unittest import skipUnless

from django.conf import settings
from django.test import TransactionTestCase
from playwright.sync_api import expect

from apps.practice.models import MatterRestart
from tests.e2e.m3_desktop import database_call, desktop_window
from tests.e2e.m4_desktop import local_asgi
from tests.integration import test_m5_fulfillment as m5
from tests.integration.test_m2_materials import PASSWORD


@skipUnless(os.environ.get("LAW_M5_LIVE") == "1", "显式启用 Windows 履行与归档测试")
class FulfillmentDesktopTests(TransactionTestCase):
    def test_fulfillment_to_restart(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertIn(settings.DATABASES["default"]["NAME"], {"test_law_eval", "test_law_eval_m5_review"})
        host = m5.M5FulfillmentTests(methodName="test_first_installment_leaves_second_pending")
        host.client = self.client
        host.setUp()
        first = host.upload_voucher("m5-live-first")
        second = host.upload_voucher("m5-live-second")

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
            button("示例客户 · 已立案").click()
            panel = page.locator("section").filter(has=page.get_by_role("heading", name="履行与归档")).last

            def field(name):
                if name == "移交类型" or name.endswith("的付款凭证"):
                    return panel.get_by_role("combobox", name=name, exact=True)
                if name in ("归档摘要", "缺件清单（每行一项）"):
                    return panel.get_by_role("textbox", name=name, exact=True)
                return panel.get_by_label(name, exact=True)

            def visible(text):
                expect(panel.get_by_text(text, exact=True)).to_be_visible()

            field("确认和解总额（元，留空保持原值）").fill("600000")
            button("保存程序与总额").click()
            visible("和解金额：600000.00（已确认）")
            for name in ("首期", "第二期"):
                field("履行事项").fill(name)
                field("分期金额（元）").fill("300000")
                button("登记履行义务").click()
                expect(field(name + "的付款凭证")).to_be_visible()

            field("首期的付款凭证").select_option(str(first))
            expect(field("第二期的付款凭证")).to_have_value("")
            panel.get_by_role("button", name="登记凭证", exact=True).first.click()
            button("核销首期").click()
            visible("和解款剩余 30 万元待核实")
            expect(field("第二期的付款凭证").locator(f'option[value="{first}"]')).to_have_count(0)
            expect(button("核销第二期")).to_have_count(0)
            field("第二期的付款凭证").select_option(str(second))
            button("登记凭证").click()
            button("核销第二期").click()
            visible("履行：已核销付清")
            print("两期独立选择凭证，首期核销后余款 30 万，第二期不能复用首期凭证，独立核销后才付清")

            expect(field("移交类型").locator("option")).to_have_count(5)
            field("移交类型").select_option("pause")
            field("移交原因").fill("暂缓追索")
            field("暂缓范围").fill("联络对方")
            field("复查日期").fill("2027-01-08")
            field("暂缓联系人").fill("示例联系人")
            field("拟接手人（待签收）").fill("示例组")
            button("登记移交").click()
            visible("暂缓 联络对方 · 2027-01-08 复查 · 示例联系人")
            expect(field("移交类型")).to_have_value("stage_end")
            button("记录签收").click()
            self.assertEqual(database_call(host.standing)["handovers"][0]["status"], "unclaimed")
            field("移交类型").select_option("lawyer_exit")
            field("移交原因").fill("承办律师退出")
            button("登记移交").click()
            visible("律师退出 · 承办律师退出 · 移交待接收")
            field("实际签收人").nth(1).fill("后续办理组")
            button("记录签收").nth(1).click()
            visible("签收人 · 后续办理组")
            button("核对结案条件").click()
            visible("请先完成移交签收并核清全部款项。")
            expect(button("批准结案")).to_have_count(0)
            field("实际签收人").fill("示例归档组")
            button("记录签收").click()
            visible("签收人 · 示例归档组")
            database_call(lambda: host.post("deadlines", {"trigger_event": "核对送达回执", "start_known": False}, 201))
            button("核对结案条件").click()
            visible("核对送达回执 · 日期待核")
            checks = panel.get_by_role("checkbox")
            expect(checks).to_have_count(5)
            button("批准结案").click()
            self.assertFalse(database_call(host.standing)["closed"])
            for i in range(5):
                expect(checks.nth(i)).not_to_be_checked()
                checks.nth(i).check()
            field("结束原因").fill("委托阶段届满")
            field("截至移交日的已知结果").fill("和解款已收齐")
            # 结案会触发履行面板重读。先确认本端已读到空草稿，再模拟对端保存。
            with page.expect_response(lambda r: r.url.endswith(f"/matters/{host.matter_id}/standing/")
                                      and r.request.method == "GET") as refreshed:
                button("批准结案").click()
            self.assertIsNone(refreshed.value.json()["archive"])
            visible("结束原因 · 委托阶段届满")
            expect(button("整理归档目录")).to_be_enabled()
            expect(field("归档摘要")).to_have_value("")
            print("暂缓范围、联系人和日期独立，拟接手人及空白签收未消除提醒，五项逐项确认后方可结案")

            database_call(lambda: host.post("archive", {"summary": "他人初稿", "missing_items": ["签章页"]}))
            with page.expect_response(lambda r: r.url.endswith(f"/matters/{host.matter_id}/archive/")
                                      and r.request.method == "POST") as conflict:
                button("整理归档目录").click()
            self.assertEqual(conflict.value.status, 409)
            visible("归档草稿已变化，请刷新后重新核对")
            button("刷新履行记录").click()
            expect(field("归档摘要")).to_have_value("他人初稿")
            expect(field("缺件清单（每行一项）")).to_have_value("签章页")
            field("归档摘要").fill("和解款分两期核清")
            expect(button("批准归档")).to_be_disabled()
            button("整理归档目录").click()
            visible("已保存摘要 · 和解款分两期核清")
            visible("目录 2 项，缺件 1 项")
            database_call(lambda: host.upload_voucher("m5-live-late"))
            button("批准归档").click()
            visible("入卷材料已变化，请重新整理目录并核对后再批准")
            button("整理归档目录").click()
            visible("目录 3 项，缺件 1 项")
            visible("缺件 · 签章页")
            button("批准归档").click()
            visible("归档版本已锁定。")
            print("并行草稿冲突与过时目录均被拒绝，重新整理保留摘要及缺件，3 项目录经确认后锁定")

            field("复核委托范围").fill("后续执行")
            field("复核客户指示权").fill("客户本人")
            field("复核授权依据").fill("新委托书")
            button("重启案件并申请冲突初筛").click()
            expect(panel.get_by_text("已关联重启事项", exact=False)).to_be_visible()
            link = database_call(lambda: MatterRestart.objects.select_related("new_matter").get(previous_matter_id=host.matter_id))
            self.assertEqual(link.new_matter.status, "conflict_pending")
            self.assertEqual(link.scope, "后续执行")
            self.assertEqual(link.new_matter.scope, "")
            print("重启复核记录单独留存，新事项进入冲突初筛，旧卷保持锁定")
