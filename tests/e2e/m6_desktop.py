"""Windows 案例卡审核与跨团队复用验收，仅使用独立测试库与临时 WebView2 配置。"""

import os
from datetime import timedelta
from unittest import skipUnless

from django.conf import settings
from django.test import TransactionTestCase
from django.utils import timezone
from playwright.sync_api import expect

from apps.accounts.models import Team
from apps.practice.models import CaseCard, WorkTask
from tests.e2e.m3_desktop import database_call, desktop_window
from tests.e2e.m4_desktop import local_asgi
from tests.integration import test_m6_cards as m6
from tests.integration.test_m2_materials import PASSWORD


@skipUnless(os.environ.get("LAW_M6_LIVE") == "1", "显式启用 Windows 案例卡验收")
class CardDesktopTests(TransactionTestCase):
    def test_review_adopt_and_refresh(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertIn(settings.DATABASES["default"]["NAME"], {"test_law_eval", "test_law_eval_m6_review"})
        host = m6.M6CardTests(methodName="test_archive_without_publish_stays_closed_to_other_team")
        host.client = self.client
        host.setUp()
        host.prepare_old_card_source()
        new_id = host.file_other_matter()
        team_id = Team.objects.get(slug="other").id
        question = "请核对完整签署页与批次号。"
        pending = host.pending_card(
            stance="代理买方", jurisdiction="测试法域", rule_version="样本规则第二版",
            procedure_stage="仲裁阶段", suggested_questions=[question],
        )

        with local_asgi() as base, desktop_window() as (page, _, _playwright):
            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            def login(user):
                page.evaluate("key => localStorage.setItem('lawfirm.deviceKey', key)", "device-" + user)
                page.reload()
                page.get_by_placeholder("https://firm.example", exact=True).fill(base)
                button("连接本所服务").click()
                page.get_by_label("账号", exact=True).fill(user)
                page.get_by_label("密码", exact=True).fill(PASSWORD)
                button("进入工作台").click()
                expect(button("工作台")).to_be_visible()

            login("demo-reviewer")
            button("审核中心").click()
            article = page.locator("article").filter(has=button("审核发布")).last
            expect(article).to_be_visible()
            for field in ("issue_title", "stance", "jurisdiction", "rule_version", "procedure_stage"):
                self.assertIn(pending[field], article.inner_text())
            self.assertIn(question, article.inner_text())
            checks = article.get_by_role("checkbox")
            expect(checks).to_have_count(3)
            for i in range(3):
                expect(checks.nth(i)).not_to_be_checked()
            button("审核发布").click()
            expect(page.get_by_text("发布前须确认复用许可", exact=False)).to_be_visible()
            for i in range(3):
                checks.nth(i).check()
            article.get_by_role("combobox", name="可见团队").select_option(str(team_id))
            article.get_by_role("combobox", name="用途").select_option("类案对照")
            article.get_by_label("有效期").fill((timezone.localdate() + timedelta(days=30)).isoformat())
            button("审核发布").click()
            expect(button("审核发布")).to_have_count(0)
            self.assertEqual(database_call(lambda: CaseCard.objects.get(pk=pending["id"]).status), CaseCard.PUBLISHED)
            print("审核前展示争点、立场、法域、规则版本、程序阶段和追问，三项默认未勾选，补齐后发布成功")

            button("锁屏").click()
            expect(page.get_by_label("账号", exact=True)).to_be_visible()
            login("demo-other-lawyer")
            button("工作台").click()
            expect(page.get_by_text("当前没有可调阅的归档原卷。", exact=True)).to_be_visible()
            button("接谈").click()
            button("新案客户 · 已立案").click()
            panel = page.locator("section").filter(has=page.get_by_role("heading", name="案例卡与类案对照")).last
            button("找所内类案").click()
            adopt = button("采用：" + question)
            expect(adopt).to_be_visible()
            for text in ("签署页", "批次号"):
                self.assertIn(text, panel.inner_text())
            self.assertNotIn("示例客户", panel.inner_text())
            for expected, feedback in [(201, "已生成本案补证任务"), (200, "该追问已采用，未重复创建任务")]:
                with page.expect_response(lambda r: r.url.endswith("/adopt/") and r.request.method == "POST") as result:
                    adopt.click()
                self.assertEqual(result.value.status, expected)
                expect(panel.get_by_text(feedback, exact=True)).to_be_visible()
                expect(panel.get_by_text(question, exact=True)).to_have_count(1)
            count = database_call(lambda: WorkTask.objects.filter(matter_id=new_id, kind=WorkTask.CARD_FOLLOWUP).count())
            self.assertEqual(count, 1)
            print("第二团队无旧卷入口，截图指出签署页及批次号待核，重复采用返回 201、200，补证任务仅一条")

            database_call(lambda: host.flag_change("judgment_changed"))
            with page.expect_response(lambda r: r.url.endswith("/workbench/")):
                button("刷新").click()
            expect(adopt).to_have_count(0)
            button("找所内类案").click()
            expect(panel.get_by_text("在当前获准范围内未找到可比案例", exact=False)).to_be_visible()
            button("工作台").click()
            expect(page.get_by_text("类案对照需复核", exact=True)).to_be_visible()
            self.assertNotIn("示例客户", page.locator("body").inner_text())
            print("旧案变化后全局刷新移除旧结果，再检索无匹配，已采用团队获得不含原案信息的复核提醒")
