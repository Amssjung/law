"""V11。真实 Tauri 交互，仅隔离库和虚构样本。"""
import os
from unittest import skipUnless

from django.conf import settings
from django.core.management import call_command
from django.test import override_settings
from playwright.sync_api import expect

from apps.practice.models import FactStatement, InquiryEvent, MaterialPage, ReviewMemory
from tests.e2e.desk_server import DeskServerTestCase, desk_window
from tests.e2e.m3_desktop import database_call
from tests.integration.test_ai10_inquiries import PROOF, SOURCE
from tests.integration.test_m2_materials import PASSWORD
from tests.integration.test_m7_ops import material_host


@skipUnless(os.environ.get("LAW_AI10_LIVE") == "1", "需要显式启用 AI-10 桌面测试")
@override_settings(MODEL_BACKEND="off")
class InquiryDesktop(DeskServerTestCase):
    host = "127.0.0.1"

    def test_hypothesis_questions_and_reverification(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        host = material_host(self)
        matter, headers = host.filed_matter()
        for i, text in enumerate((SOURCE, PROOF)):
            result = host.upload(headers, matter, f"ai10-{i}.txt", text.encode(), f"ai10-source-{i}")
            self.assertEqual(result.status_code, 201)
        material = result.json()["id"]
        call_command("run_worker", "--once")
        fact = self.client.post(f"/api/v1/matters/{matter}/facts/",
                                data=dict(fact_type="other", body=PROOF, source_material_id=material, source_page=1),
                                content_type="application/json", **headers)
        self.assertEqual(fact.status_code, 201)
        fid = fact.json()["id"]
        confirm = self.client.post(f"/api/v1/facts/{fid}/confirm/", data={"record_version": 1},
                                   content_type="application/json", **headers)
        self.assertEqual(confirm.status_code, 200)
        with desk_window(self) as (base, page):
            def click(text):
                page.get_by_role("button", name=text, exact=True).click()

            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            page.get_by_placeholder("https://firm.example", exact=True).fill(base)
            click("连接本所服务")
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(PASSWORD)
            click("进入工作台")
            click("接谈")
            click("示例客户 · 已立案")
            click("开始阅卷")
            panel = page.get_by_label("情境推演与追问", exact=True)
            expect(panel).to_contain_text("反对直接采信")
            panel.get_by_label("选择待核线索").select_option(index=1)
            for n in (1, 2):
                panel.locator("summary").click()
                expect(panel.get_by_text("推测：若确有到期未付", exact=False).first).to_be_visible()
                click("转述此推测并保留来源")
                expect(panel.get_by_text("转述推测（仍是假设）", exact=False)).to_have_count(n)
            expect(panel).to_contain_text("转述自记录")
            panel.get_by_label("追问回复").fill("客户称存在资金周转困难")
            click("提交待核回复")
            expect(panel).to_contain_text("资金情况由谁")
            expect(panel).to_contain_text("客户陈述（经办人转述，待核）")
            print("同一线索两次转述均保留假设标记和来源，客户陈述触发追问")
            panel.get_by_label("回复来源").select_option("verify")
            panel.get_by_label("复验依据").select_option(str(fid))
            panel.get_by_label("追问回复").fill("仅核对该笔回单，原因未明")
            click("已核对原文，登记复验意见")
            expect(panel).to_contain_text("已复验，仅更新核对意见")
            expect(panel).to_contain_text(PROOF)
            expect(panel).to_contain_text("正式事实、余额、期限、决定和文书未改动")
            self.assertEqual(database_call(lambda: InquiryEvent.objects.count()), 4)
            self.assertEqual(database_call(lambda: FactStatement.objects.count()), 1)
            self.assertFalse(database_call(lambda: ReviewMemory.objects.exists()))
            database_call(lambda: MaterialPage.objects.filter(material_id=material).update(text="更正后的回单待查。"))
            click("重新阅卷")
            expect(panel).to_contain_text("旧意见需重新核实")
            expect(panel.get_by_label("复验依据")).to_have_count(0)
            click("关闭阅卷")
            expect(panel).to_have_count(0)
            print("律师复验和变更说明通过，原文更正后旧意见回到待核，关闭清除")
