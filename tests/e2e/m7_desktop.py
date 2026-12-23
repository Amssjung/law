"""仅在隔离测试库显式执行，检查 Windows 原生窗口及两个设备会话。"""

import os
from unittest import skipUnless

from django.conf import settings
from django.test import TransactionTestCase
from playwright.sync_api import expect

from apps.accounts.models import Device
from apps.realtime.desk import signal_firm
from tests.e2e.m3_desktop import database_call, desktop_window
from tests.e2e.m4_desktop import local_asgi
from tests.integration import test_m4_hearing as hearing


@skipUnless(os.environ.get("LAW_M7_LIVE") == "1", "显式启用 Windows 双窗口测试")
class DeskDesktopTests(TransactionTestCase):
    def test_invalidation_and_private_comparison(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertTrue(settings.DATABASES["default"]["NAME"].startswith("test_law_eval"))
        host = hearing.M4HearingTests(methodName="test_six_permission_modes")
        host.client = self.client
        host.setUp()
        host.upload_pack()

        def disable():
            device = Device.objects.get(device_key="device-demo-lawyer")
            device.enabled = False
            device.save(update_fields=["enabled"])
            signal_firm(device.firm_id)

        with local_asgi() as base, desktop_window() as (page, _, _playwright):
            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            page.get_by_placeholder("https://firm.example", exact=True).fill(base)
            button("连接本所服务").click()
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(hearing.PASSWORD)
            with page.expect_websocket(lambda ws: ws.url.endswith("/ws/v1/desk/")):
                button("进入工作台").click()
            button("接谈").click()
            button("示例客户 · 已立案").click()
            button("独立窗口对照").first.wait_for()
            with page.context.expect_page(timeout=10000) as opened:
                button("独立窗口对照").first.click()
            child = opened.value
            expect(child.get_by_text("只读解析文本", exact=False)).to_be_visible()
            expect(child.locator("article").first).to_be_visible()
            self.assertNotIn("token", child.url)
            self.assertNotIn(".txt", child.url)
            print("独立只读对照窗口显示材料正文，地址不含会话和文件名")
            page.evaluate("() => window.__TAURI_INTERNALS__.invoke('notify_desk')")
            print("Windows 原生提醒调用成功，未传入任何业务数据")
            result = database_call(host.host.upload, host.assistant, host.matter_id,
                                   "second.txt", b"second", "request-other-client")
            self.assertEqual(result.status_code, 201)
            expect(page.get_by_text("工作台有更新。", exact=False)).to_be_visible(timeout=10000)
            print("助理写入后律师端无需手动刷新即收到提醒")
            with child.expect_event("close", timeout=10000):
                database_call(disable)
            expect(page.get_by_label("账号", exact=True)).to_be_visible()
            expect(button("独立窗口对照")).to_have_count(0)
            print("停用设备后主窗口退出到登录页，对照窗口关闭")
