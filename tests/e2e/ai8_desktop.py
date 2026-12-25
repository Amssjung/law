"""显式启动独立 Tauri 测试窗口和本机模型，仅限隔离测试库。"""
import os
import time
from unittest import skipUnless

from django.conf import settings
from django.core.management import call_command
from django.test import override_settings
from playwright.sync_api import expect

from apps.accounts.models import AuditEvent
from apps.practice.analysis import process_analysis
from apps.practice.evaluation import TIMELINE
from apps.practice.models import FactStatement, Issue, SkillSuggestion
from scripts.ai8.samples import examples
from tests.e2e.desk_server import DeskServerTestCase, desk_window
from tests.e2e.m3_desktop import database_call
from tests.integration.test_m2_materials import PASSWORD
from tests.integration.test_m7_ops import material_host


@skipUnless(os.environ.get("LAW_AI8_LIVE") == "1", "需要显式启用联合分析桌面测试")
@override_settings(MODEL_BACKEND="ollama")
class TeamDesktop(DeskServerTestCase):
    host = "127.0.0.1"

    def test_independent_review_and_invalidation(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        self.assertEqual(settings.OLLAMA_BASE_URL, "http://127.0.0.1:11434")
        host = material_host(self)
        matter, headers = host.filed_matter()
        ids = []
        for i, text in enumerate(examples()):
            result = host.upload(headers, matter, f"ai8-{i}.txt", text.encode(), f"ai8-live-{i}")
            ids.append(str(result.json()["id"]))
        issue = Issue.objects.create(matter_id=matter, title="虚构发货日期争议")
        call_command("run_worker", "--once")
        with desk_window(self) as (base, page):
            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            def action(name):
                with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/analysis/")) as reply:
                    button(name).click()
                self.assertTrue(reply.value.ok, reply.value.status)
                return reply.value.json()["run"]

            def work():
                # 桌面轮询持有短锁时，生产 worker 跳过该案，下一次循环再领取。
                deadline = time.monotonic() + 10
                while not database_call(process_analysis):
                    if time.monotonic() >= deadline:
                        self.fail("等待可领取任务超时")
                    time.sleep(0.1)
                with page.expect_response(lambda r: r.request.method == "GET" and r.url.endswith("/analysis/")):
                    button("刷新进度").click()

            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            page.get_by_placeholder("https://firm.example", exact=True).fill(base)
            button("连接本所服务").click()
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(PASSWORD)
            button("进入工作台").click()
            button("接谈").click()
            button("示例客户 · 已立案").click()
            panel = page.locator("section").filter(has=page.get_by_role("heading", name="建议与决定")).last
            panel.locator("select").first.select_option(ids[0])
            joint = page.locator('[aria-label="联合分析"]')
            start = action("发起多角色分析")
            self.assertFalse(start["simulated"])
            self.assertEqual(start["status"], "active")
            self.assertEqual(len(start["steps"]), 7)
            for _ in range(5):
                work()
                expect(joint.locator("blockquote")).to_have_count(0)
            expect(joint).to_contain_text("独立回查原文 · 已完成")
            expect(joint).to_contain_text("争点证据复核 · 已完成")
            print("原文复核和主分析交齐、对照完成前不展示候选")
            work()
            expect(joint.get_by_text("联合分析 · 等待核对")).to_be_visible()
            for label in ("第一层 · 所选页事实", "第二层 · 当前材料时间线", "第三层 · 争点、证据与风险",
                          "虚构发货日期争议", "同批次动作日期不一", "尚缺有效引证"):
                expect(joint).to_contain_text(label)
            joint.get_by_text("分批摘要 · 共 2 批", exact=True).click()
            for text in TIMELINE:
                expect(joint.get_by_label("专业复核")).to_contain_text(text)
                expect(joint).to_contain_text("原句日期 · " + text.split("：", 1)[1].split()[0])
            expect(joint).to_contain_text("有引文")
            print("逐批摘要展示两份原句日期和引文位置")
            expect(joint).to_contain_text("不同日期可能对应分次履行或补记")
            joint.get_by_label("核对意见 1", exact=False).first.select_option("retain")
            joint.get_by_label("核对意见 3", exact=False).first.select_option("supplement")
            self.assertEqual(action("已核对候选和异议，请汇总")["status"], "active")
            work()
            expect(joint.get_by_text("联合分析 · 已汇总")).to_be_visible()
            expect(joint).to_contain_text("同批次动作日期不一")
            expect(joint).to_contain_text("核对意见 1 · 保留分歧")
            expect(joint).to_contain_text("核对意见 2 · 待核")
            expect(joint).to_contain_text("核对意见 3 · 建议补证")
            overview = joint.get_by_role("region", name="异议汇总")
            expect(overview).to_contain_text("保留分歧 1 项")
            expect(overview).to_contain_text("建议补证 1 项")
            for label, index in [("保留分歧", 1), ("待核", 2), ("建议补证", 3)]:
                overview.get_by_role("button", name=f"{label}，查看核对意见 {index}", exact=True).click()
                focused = joint.locator("article:focus")
                expect(focused).to_contain_text(f"核对意见 {index} · {label}")
                expect(focused.locator("blockquote")).to_have_count(1)
            print("原文异议与反方假设分开显示，三类处理意见逐项跳转到原句")
            self.assertEqual(database_call(lambda: AuditEvent.objects.filter(action="analysis.complete").count()), 1)
            self.assertFalse(database_call(lambda: FactStatement.objects.exists() or SkillSuggestion.objects.exists()))
            print("本机模型、分层报告、两份异议原文和人工核对后单次汇总通过")
            button("重新阅卷并查看推演与追问").click()
            questions = page.get_by_label("情境推演与追问", exact=True)
            expect(questions).to_contain_text("同批次动作日期不一")
            for text in TIMELINE:
                expect(questions).to_contain_text(text)
            button("关闭阅卷").click()
            print("联合分析跳转后重新核验两份日期来源，争议留给人判断")
            database_call(lambda: Issue.objects.filter(pk=issue.pk).update(record_version=2))
            button("刷新进度").click()
            expect(joint.get_by_text("联合分析 · 已失效")).to_be_visible()
            expect(joint.locator("blockquote")).to_have_count(0)
            expect(overview).to_have_count(0)
            expect(joint).to_contain_text("新一轮将重读原页")
            print("争点换版后重读失效并移除旧引文和异议索引")
