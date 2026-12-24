"""隔离 Tauri 窗口。两案同一对当事人，模拟先发请求迟到和开卷后撤权。"""
import os
from unittest import skipUnless

from django.conf import settings
from django.utils import timezone
from playwright.sync_api import expect

from apps.practice.models import AuthorizationScope
from tests.e2e.desk_server import DeskServerTestCase, desk_window
from tests.e2e.m3_desktop import database_call
from tests.integration.test_m2_materials import PASSWORD
from tests.integration.test_m7_ops import material_host
from tests.integration.test_r9_relations import other_case


@skipUnless(os.environ.get("LAW_R9_LIVE") == "1", "显式启用 R9 桌面复验")
class RelationDesktop(DeskServerTestCase):
    host = "127.0.0.1"

    def test_switch_same_parties(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        host = material_host(self)
        first, headers = host.filed_matter()
        a = "示例客户已向示例买方支付本金壹万元整。"
        b = "示例买方应向示例客户支付本金10,000元。"
        response = host.upload(headers, first, "正向.txt", a.encode(), "direct-r9")
        self.assertEqual(response.status_code, 201)
        second = other_case(self, host, headers, first, b)
        with desk_window(self) as (base, page):
            def click(name):
                page.get_by_role("button", name=name, exact=True).click()

            def select(mid):
                click(f"示例客户 · 已立案 · 案件 #{mid}")

            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            page.get_by_placeholder("https://firm.example", exact=True).fill(base)
            click("连接本所服务")
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(PASSWORD)
            click("进入工作台")
            click("接谈")
            section = page.locator('[aria-label="本案关系"]')
            select(first)
            click("核对本案关系")
            expect(section).to_contain_text(a)
            expect(section).not_to_contain_text(b)
            section.get_by_role("combobox").select_option("defend")
            section.get_by_role("checkbox").check()
            click("保存本案关系")
            expect(section).to_contain_text("第 1 版 · 已选 1 条")
            select(second)
            click("核对本案关系")
            expect(section).to_contain_text(b)
            expect(section).not_to_contain_text(a)
            expect(section.get_by_role("checkbox")).not_to_be_checked()
            expect(section.get_by_role("combobox")).to_have_value("")
            print("同主体反向付款两案切换，未复用上一案目标、原句或勾选")

            # 暂存第一次详情响应，等用户选择第二案后才交付给客户端。
            delayed = []
            page.route(f"**/api/v1/matters/{first}/", lambda route: delayed.append(route))
            with page.expect_request(lambda req: req.url.endswith(f"/matters/{first}/")):
                select(first)
            expect(section).to_have_count(0)
            select(second)
            click("核对本案关系")
            expect(section).to_contain_text(b)
            with page.expect_response(lambda res: res.url.endswith(f"/matters/{first}/")):
                delayed[0].continue_()
            page.unroute(f"**/api/v1/matters/{first}/")
            click("刷新关系")
            expect(section).to_contain_text(b)
            expect(section).not_to_contain_text(a)
            print("旧案件详情迟到，当前案未切回")
            select(first)
            click("核对本案关系")
            expect(section.get_by_role("combobox")).to_have_value("defend")
            expect(section.get_by_role("checkbox")).to_be_checked()
            database_call(lambda: AuthorizationScope.objects.filter(
                matter_id=first, user__username="demo-lawyer").update(revoked_at=timezone.now()))
            click("刷新关系")
            expect(section).to_contain_text("没有可查看的记录")
            expect(section).not_to_contain_text(a)
            expect(section.get_by_role("checkbox")).to_have_count(0)
            print("重新打开只见本案核对记录，撤权刷新后清除原文和勾选")
