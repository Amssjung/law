"""独立 Tauri 窗口。只在本机测试配置显式运行。"""
import os
from unittest import skipUnless

from django.conf import settings
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from playwright.sync_api import expect

from apps.practice.models import AuthorizationScope, ModelPurpose, PotentialMatter
from apps.practice.skills import ensure_purpose
from tests.e2e.desk_server import DeskServerTestCase, desk_window
from tests.e2e.m3_desktop import database_call
from tests.integration.test_m2_materials import PASSWORD
from tests.integration.test_m7_ops import material_host


@skipUnless(os.environ.get("LAW_AI5_LIVE") == "1", "需要显式启用 AI-5 桌面测试")
@override_settings(MODEL_BACKEND="ollama", OLLAMA_BASE_URL="http://127.0.0.1:11434")
class RetrievalDesktop(DeskServerTestCase):
    host = "127.0.0.1"

    def test_opposite_and_revocation(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        host = material_host(self)
        matter, headers = host.filed_matter()
        policy = ensure_purpose(PotentialMatter.objects.get(pk=matter).firm, ModelPurpose.EMBEDDING)
        policy.enabled = True
        policy.save()
        for i, text in enumerate(("云舟项目尾款已经付清，到账金额为八万元。", "云舟结算单上最后一笔八万元并未入账。")):
            response = host.upload(headers, matter, f"case{i}.txt", text.encode(), f"ai5-live-import-{i}")
            self.assertEqual(response.status_code, 201)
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
            panel = page.locator('[aria-label="检索线索"]')
            statuses = []
            page.on("response", lambda r: statuses.append(r.status)
                    if r.request.method == "POST" and r.url.endswith("/retrieve/") else None)
            query = panel.get_by_label("检索内容")
            query.fill("云舟项目尾款付清")
            click("查找线索")
            expect(panel).to_contain_text("已使用本地向量", timeout=75000)
            expect(panel.locator("article")).to_have_count(2)
            for item in ("已经付清", "并未入账", "含否定", "第 1 版", "第 1 页"):
                expect(panel).to_contain_text(item)
            print("本地向量参与混合检索，同页码的两份材料并列，否定措辞已提示")
            panel.get_by_label("检索方式").select_option("exact")
            expect(panel.locator("article")).to_have_count(0)
            query.fill("车辆维修发票")
            click("查找线索")
            expect(panel).to_contain_text("未找到线索")
            query.fill("尾款")
            click("查找线索")
            expect(panel.locator("article")).to_have_count(1)
            page.evaluate("window.dispatchEvent(new Event('blur'))")
            expect(query).to_have_value("")
            expect(panel.locator("article")).to_have_count(0)
            database_call(lambda: AuthorizationScope.objects.filter(
                matter_id=matter, user__username="demo-lawyer").update(revoked_at=timezone.now()))
            query.fill("尾款")
            with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/retrieve/")) as resp:
                click("查找线索")
            self.assertEqual(resp.value.status, 404)
            expect(panel.locator("article")).to_have_count(0)
            expect(panel).to_contain_text("没有可查看的记录")
            self.assertEqual(statuses, [200, 200, 200, 404])
            print("切换模式、无命中、失焦清除和撤权后重新查询通过", statuses)
