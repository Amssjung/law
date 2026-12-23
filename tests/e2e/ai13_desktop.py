"""隔离测试库。助理会话登记移交，律师在实际桌面核对提醒及撤权。"""
import os
from unittest import skipUnless

from django.conf import settings
from django.test import TransactionTestCase
from django.utils import timezone
from playwright.sync_api import expect

from apps.accounts.models import User
from apps.accounts.roles import ADMIN
from apps.practice.models import AuthorizationScope, HandoverRecord
from apps.realtime.desk import signal_firm
from tests.e2e.m3_desktop import database_call, desktop_window
from tests.e2e.m4_desktop import local_asgi
from tests.integration.test_m2_materials import PASSWORD
from tests.integration.test_m7_ops import material_host


@skipUnless(os.environ.get("LAW_AI13_LIVE") == "1", "显式启用 AI-13 工作台验收")
class FollowupDesktop(TransactionTestCase):
    def test_active_followup_receipt_and_access_loss(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        host = material_host(self)
        mid, assistant = host.filed_matter()
        lawyer = User.objects.get(username="demo-lawyer")
        lawyer.groups.add(User.objects.get(username="demo-admin").groups.get(name=ADMIN))

        def transfer():
            response = self.client.post(
                f"/api/v1/matters/{mid}/handovers/", {"kind": "transfer", "reason": "AI13-PRIVATE-REASON"},
                content_type="application/json", **assistant,
            )
            self.assertEqual(response.status_code, 201)
            return HandoverRecord.objects.get(matter_id=mid)

        def receive(row):
            response = self.client.post(
                f"/api/v1/handovers/{row.pk}/receive/",
                {"receiver_name": "虚构接收人", "record_version": row.record_version},
                content_type="application/json", **assistant,
            )
            self.assertEqual(response.status_code, 200)

        def revoke():
            AuthorizationScope.objects.filter(user=lawyer, matter_id=mid).update(revoked_at=timezone.now())
            signal_firm(lawyer.firm_id)

        with local_asgi() as base, desktop_window() as (page, _, _playwright):
            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            page.add_init_script("""{
              const NativeSocket = window.WebSocket;
              window.WebSocket = class extends NativeSocket {
                constructor(...args) {
                  super(...args);
                  if (this.url.endsWith('/ws/v1/desk/')) window.closeTestDesk = () => this.close();
                }
              };
            }""")
            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            page.get_by_placeholder("https://firm.example", exact=True).fill(base)
            button("连接本所服务").click()
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(PASSWORD)
            with page.expect_websocket(lambda ws: ws.url.endswith("/ws/v1/desk/")) as connection:
                button("进入工作台").click()
            panel = page.get_by_role("region", name="主动跟进")
            expect(panel.get_by_text("暂无需要跟进的事项")).to_be_visible()
            expect(panel.get_by_text("不显示", exact=True)).to_have_count(4)
            frames = []
            connection.value.on("framereceived", frames.append)
            row = database_call(transfer)
            expect(panel.get_by_text("移交尚未签收", exact=False)).to_be_visible(timeout=10000)
            database_call(signal_firm, lawyer.firm_id)
            button("刷新").click()
            expect(panel.get_by_role("listitem")).to_have_count(1)
            self.assertTrue(all(value not in panel.inner_text() for value in ("示例客户", "AI13-PRIVATE-REASON")))
            self.assertEqual(frames.count('{"type":"desk_changed"}'), 1)
            print("助理登记后自动提示，重复信号与手动刷新后仍为一条，四类小样本均隐藏")
            page.evaluate("window.closeTestDesk()")
            expect(page.get_by_text("实时提醒已断开", exact=False)).to_be_visible()
            expect(panel).to_have_count(0)
            expect(panel.get_by_text("移交尚未签收", exact=False)).to_be_visible(timeout=10000)
            expect(panel.get_by_role("listitem")).to_have_count(1)
            print("关闭实际工作台连接后提醒隐藏，重连后按当前权限重读，仍为一条")
            button(f"打开案件 #{mid}").click()
            expect(page.get_by_text("承办律师：演示承办律师", exact=True)).to_be_visible()
            button("工作台").click()
            expect(panel.get_by_text("移交尚未签收", exact=False)).to_be_visible()
            database_call(receive, row)
            expect(panel.get_by_text("暂无需要跟进的事项")).to_be_visible(timeout=10000)
            database_call(revoke)
            expect(page.get_by_label("账号", exact=True)).to_be_visible(timeout=10000)
            expect(panel).to_have_count(0)
            print("跳转原案成功，签收后自动消退，撤销办案授权后双角色用户退回登录页")
