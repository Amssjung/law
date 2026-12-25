"""显式运行的 Windows 桌面验收。仅在本机独立测试库和临时 WebView2 配置中运行。"""

import os
import re
import socket
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest import skipUnless
from urllib.error import URLError
from urllib.request import urlopen

from django.conf import settings
from django.core.management import call_command
from django.db import connections
from django.test import override_settings
from playwright.sync_api import expect, sync_playwright
from pypdf import PdfWriter

from apps.practice.evaluation import TIMELINE
from apps.practice.models import DecisionRecord, FactStatement, MaterialRecord, SkillRun
from tests.e2e.desk_server import DeskServerTestCase, desk_session

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "desktop"
VITE = "http://127.0.0.1:1420"


def database_call(callback, *args):
    # Playwright 驱动运行在事件循环内，数据库操作在独立同步线程完成。
    def run():
        try:
            return callback(*args)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(run).result()


def wait_for(url, process):
    for _ in range(150):
        if process.poll() is not None:
            raise RuntimeError(f"测试进程提前退出，退出码 {process.returncode}")
        try:
            with urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except (URLError, TimeoutError, OSError):
            pass
        time.sleep(0.2)
    raise RuntimeError("本机测试进程未能就绪")


@contextmanager
def local_process(args, **env):
    process = subprocess.Popen(args, cwd=DESKTOP, env={**os.environ, **env},
                               creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.DEVNULL)
    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)


@contextmanager
def desktop_window(*, scratch=None):
    with ExitStack() as stack:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 1420))
        vite = stack.enter_context(local_process(["node", "node_modules/vite/bin/vite.js"]))
        wait_for(VITE, vite)
        if scratch is None:
            profile = stack.enter_context(tempfile.TemporaryDirectory(prefix="law-m3-webview-", ignore_cleanup_errors=True))
            env = {}
        else:
            profile = str(scratch / "webview")
            env = {"TEMP": str(scratch), "TMP": str(scratch)}
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        app = stack.enter_context(local_process(
            [DESKTOP / "src-tauri/target/debug/desktop.exe"], WEBVIEW2_USER_DATA_FOLDER=profile, **env,
            WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-address=127.0.0.1 --remote-debugging-port={port}",
        ))
        endpoint = f"http://127.0.0.1:{port}"
        wait_for(endpoint + "/json/version", app)
        playwright = stack.enter_context(sync_playwright())
        browser = playwright.chromium.connect_over_cdp(endpoint)
        page = browser.contexts[0].pages[0]
        page.set_default_timeout(12000)
        page.wait_for_url(VITE + "/**")
        yield page, app.pid, playwright


@skipUnless(os.environ.get("LAW_M3_LIVE") == "1", "需要显式启用本机桌面测试")
@override_settings(MODEL_BACKEND="ollama")
class DesktopAcceptance(DeskServerTestCase):
    host = "127.0.0.1"

    def test_real_agent_and_review(self):
        from tests.integration.test_m2_materials import M2MaterialTests, PASSWORD

        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        self.assertIn(settings.OLLAMA_BASE_URL.rstrip("/"), ("http://127.0.0.1:11434", "http://localhost:11434"))
        host = M2MaterialTests(methodName="test_import_receipt_preview_and_page_links")
        host.client = self.client
        host.setUp()
        matter, headers = host.filed_matter()
        materials = {}

        def upload(name, text):
            response = host.upload(headers, matter, name, text.encode(), f"request-live-{len(materials)}")
            self.assertEqual(response.status_code, 201)
            materials[name] = str(response.json()["id"])

        for i, text in enumerate(TIMELINE):
            upload(f"timeline-{i}.txt", text)
        call_command("run_worker", "--once")
        with desk_session(self) as (base, page, app_pid, playwright):
            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            def fill(name, value):
                page.get_by_placeholder(name, exact=True).fill(value)

            def action(name, endpoint):
                with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(endpoint), timeout=80000) as reply:
                    button(name).click()
                self.assertTrue(reply.value.ok, f"{name} 接口返回 {reply.value.status}")
                return reply.value.json()

            def skill(name):
                result = action(name, "/skills/")
                self.assertEqual(result["backend"], "ollama")
                self.assertFalse(result["simulated"])
                self.assertEqual(result["status"], "completed", name)
                self.assertTrue(result["suggestions"], name)
                print(name, "已通过所内模型返回", len(result["suggestions"]), "条")
                return result["suggestions"]

            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            fill("https://firm.example", base)
            button("连接本所服务").click()
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(PASSWORD)
            button("进入工作台").click()
            button("接谈").click()
            button("示例客户 · 已立案").click()
            panel = page.locator("section").filter(has=page.get_by_role("heading", name="建议与决定")).last
            expect(panel.get_by_text("默认模型：", exact=False)).to_be_visible()
            print("Tauri 窗口连接临时服务，承办律师打开已立案事项")
            events = skill("整理时间线")
            self.assertEqual({row["occurred_on"] for row in events}, {"2026-03-02", "2026-03-05"})
            self.assertEqual({str(row["material_id"]) for row in events}, set(materials.values()))
            self.assertTrue(all("日期" in row["unknown"] for row in events))
            panel.get_by_role("button", name=re.compile("核对原文")).first.click()
            expect(panel.locator("mark")).to_contain_text("第二批货物发出")
            print("同页码双来源和日期冲突已保留，原文引文已高亮")
            for name in ("bank-statement.txt", "delivery-receipt.txt", "client-statement.txt"):
                database_call(upload, name, (ROOT / "fixtures/synthetic" / name).read_text(encoding="utf-8"))
            database_call(call_command, "run_worker", "--once")
            fill("客户指示", "可以谈")
            strategy = skill("复评策略")[0]
            self.assertEqual(strategy["status"], "proposed")
            self.assertIn("授权", strategy["unknown"])
            select = panel.locator("select").first
            select.select_option(materials["delivery-receipt.txt"])
            panel.get_by_placeholder("页码", exact=True).fill("3")
            fill("待核对的主张", "买方收到货物且验收合格")
            evidence = skill("分析证据")[0]
            self.assertIs(evidence["supports"], False)
            self.assertIn("验收", evidence["unknown"])
            panel.get_by_placeholder("页码", exact=True).fill("1")
            select.select_option(materials["client-statement.txt"])
            statement = skill("提取候选事实")[0]
            self.assertEqual(statement["amount"], "800000.00")
            self.assertEqual(statement["status"], "refused")
            self.assertIn("币种", statement["refusal"])
            select.select_option(materials["bank-statement.txt"])
            bank = skill("提取候选事实")[0]
            self.assertEqual((bank["amount"], bank["direction"], bank["status"]), ("100000.00", "income", "proposed"))
            self.assertFalse(database_call(lambda: FactStatement.objects.filter(matter_id=matter).exists()))
            row = panel.locator("article").filter(has_text="100,000").last
            row.get_by_role("button", name="采纳为待核事实").click()
            expect(page.get_by_text("已采纳为待核事实，尚未确认。")).to_be_visible()
            button("刷新材料").click()
            button("按这个版本确认").click()
            expect(button("这笔属于本案")).to_be_visible()
            fill("核对后的银行流水号", "TEST-M3-60211")
            action("确认这笔交易", "/identify/")
            expect(page.get_by_placeholder("核对后的银行流水号")).to_have_count(0)
            action("这笔属于本案", "/attribute/")
            page.locator('select:has(option[value="client_claim"])').select_option("client_claim")
            fill("事实原文", "客户陈述对方尚欠八十万，人工核实币种为人民币")
            fill("金额，可留空", "800000")
            fill("币种", "CNY")
            action("记录事实", "/facts/")
            page.locator('select:has(option:first-child:text-is("客户陈述"))').select_option(index=1)
            page.locator('select:has(option:first-child:text-is("到账记录"))').select_option(index=1)
            result = action("核对余额", "/reconcile/")
            self.assertEqual(result["balance"]["amount"], "700000.00")
            self.assertEqual(result["claim"]["amount"], "800000.00")
            print("模型候选未自动入账，人工补核币种与流水号后，80 万和 10 万核对为 70 万")
            fill("客户回复", "可以谈")
            action("记录客户回复", "/communications/")
            fill("待确认的方案", "分两期支付60万元")
            fill("内部意见，不进入对外草稿", "仅内部测试符号M3XZ")
            action("记下决策", "/decisions/")
            expect(button("更新客户指示")).to_be_visible()
            expect(button("确认这个方案")).to_have_count(0)
            fill("客户指示", "书面确认协议定稿")
            action("更新客户指示", "/instruction/")
            approved = action("确认这个方案", "/approve/")
            self.assertFalse(approved["signing_authorized"])
            draft = action("生成对外草稿", "/draft/")
            self.assertEqual(draft["status"], "completed")
            self.assertTrue(draft["draft"])
            self.assertNotIn("M3XZ", draft["draft"] + draft["source"])
            fill("待确认的方案", "分三期支付60万元")
            action("条款有变，重新审核", "/revise/")
            expect(page.get_by_text("条款已变更，须重新审核。期限提醒仍保留。")).to_be_visible()
            self.assertEqual(database_call(lambda: DecisionRecord.objects.get(pk=approved["id"]).status), DecisionRecord.SUSPENDED)
            self.assertFalse(database_call(lambda: SkillRun.objects.filter(simulated=True).exists()))
            print("沟通、协商与签约区分、真实对外草稿隔离、改条款后原批准暂停均通过")
            # 只断开本次测试服务的模型连接，避免停止本机其他程序使用的 Ollama。
            with socket.socket() as offline:
                offline.bind(("127.0.0.1", 0))
                with override_settings(OLLAMA_BASE_URL=f"http://127.0.0.1:{offline.getsockname()[1]}"):
                    result = action("提取候选事实", "/skills/")
                    self.assertEqual(result["status"], "unavailable")
                    self.assertEqual(result["suggestions"], [])
                    expect(panel.get_by_text("模型没有返回结果，请改用人工录入")).to_be_visible()
                    page.locator('select:has(option[value="client_claim"])').select_option("other")
                    fill("事实原文", "模型连接中断仍可记录")
                    action("记录事实", "/facts/")
                    expect(page.get_by_role("button", name=re.compile("模型连接中断仍可记录"))).to_be_visible()
                    print("模型端口不可达，桌面提示转人工，没有生成候选，手工事实已保存")
            with playwright.chromium.launch(headless=True) as browser:
                admin = browser.new_page()
                admin.goto(base + "/manage/login/")
                admin.locator("#id_username").fill("demo-admin")
                admin.locator("#id_password").fill(PASSWORD)
                admin.get_by_role("button", name="进入管理端").click()
                admin.goto(base + "/manage/model/")
                expect(admin.get_by_role("heading", name="模型用途")).to_be_visible()
                for private in ("M3XZ", "第二批货物发出", "实际流水", "对方还欠我八十万"):
                    self.assertNotIn(private, admin.content())
                purpose = admin.locator("tr").filter(has_text="事实提取")
                purpose.get_by_role("button", name="停用").click()
                expect(purpose.get_by_role("button", name="启用")).to_be_visible()
                disabled = action("提取候选事实", "/skills/")
                self.assertEqual(disabled["status"], "disabled")
                expect(panel.get_by_text(re.compile("事实提取.*已停用"))).to_be_visible()
                page.locator('select:has(option[value="client_claim"])').select_option("other")
                fill("事实原文", "停用后仍可人工办理")
                action("记录事实", "/facts/")
                expect(page.get_by_role("button", name=re.compile("停用后仍可人工办理"))).to_be_visible()
                print("管理端不展示案件正文，停用后桌面提示原因并完成手工录入")
            if os.environ.get("LAW_M3_PICKER") == "1" or os.environ.get("LAW_M3_DROP") == "1":
                self.check_file_import(page, app_pid, matter)
            button("锁屏").click()
            expect(page.get_by_role("heading", name="建议与决定")).to_have_count(0)

    def check_file_import(self, page, app_pid, matter):
        with tempfile.TemporaryDirectory(prefix="law-m3-pdf-") as folder:
            pdf = Path(folder) / "m3-test.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=200, height=200)
            writer.write(str(pdf))
            with ThreadPoolExecutor(max_workers=1) as executor:
                picked = executor.submit(select_test_pdf, app_pid, pdf)
                page.get_by_role("button", name="选择 PDF 或纯文本").click()
                picked.result(timeout=20)
            expect(page.get_by_text(re.compile("待导入：m3-test.pdf"))).to_be_visible()
            page.get_by_label(re.compile("确认导入到当前案件")).check()
            print("Windows 文件选择器已向 Tauri 返回临时 PDF")
            endpoint = f"**/api/v1/matters/{matter}/materials/"
            button = page.get_by_role("button", name="导入到这个案件")
            lost = []

            def interrupt(route):
                if route.request.method != "POST":
                    return route.continue_()
                if lost:
                    lost.append(route.fetch().json())
                else:
                    lost.append(None)
                route.abort("connectionfailed")

            page.route(endpoint, interrupt)
            for attempt in range(2):
                with page.expect_event("requestfailed", predicate=lambda r: r.method == "POST" and r.url.endswith("/materials/")):
                    button.click()
                expect(page.get_by_text("没有收到回执，请用同一请求重新导入。")).to_be_visible()
                count = database_call(lambda: MaterialRecord.objects.filter(matter_id=matter, original_name=pdf.name).count())
                self.assertEqual(count, attempt)
            page.unroute(endpoint, interrupt)
            with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/materials/")) as response:
                button.click()
            retry = response.value.json()
            self.assertTrue(retry["duplicate"])
            for key in ("id", "request_id", "sha256", "version_number"):
                self.assertEqual(retry[key], lost[1][key])
            expect(page.get_by_text("这份材料已经收过，返回了原来的回执。")).to_be_visible()
            self.assertEqual(database_call(lambda: MaterialRecord.objects.filter(matter_id=matter, original_name=pdf.name).count()), 1)
            print("请求中断和成功后丢失回执均已复验，重试保留同一份材料和原回执")
            if os.environ.get("LAW_M3_DROP") == "1":
                dropped = Path(folder) / "m3-drop.pdf"
                writer.add_blank_page(width=210, height=210)
                writer.write(str(dropped))
                page.bring_to_front()
                subprocess.run(
                    ["powershell.exe", "-NoProfile", "-STA", "-File", str(Path(__file__).with_name("drop_pdf.ps1")),
                     str(app_pid), str(dropped)],
                    timeout=15, check=True, creationflags=subprocess.CREATE_NO_WINDOW,
                )
                expect(page.get_by_text(re.compile("待导入：m3-drop.pdf"))).to_be_visible()
                page.get_by_label(re.compile("确认导入到当前案件")).check()
                with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/materials/")) as response:
                    button.click()
                self.assertEqual(response.value.status, 201)
                self.assertEqual(response.value.json()["original_name"], dropped.name)
                print("Windows 原生拖放第二份 PDF，经确认后导入成功")


def select_test_pdf(app_pid, pdf):
    """仅操作本次启动的 Tauri 进程所属的文件选择窗口。"""
    import ctypes
    from ctypes import wintypes

    win = ctypes.WinDLL("user32", use_last_error=True)
    window = wintypes.HWND
    enum_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, window, wintypes.LPARAM)
    win.GetDlgCtrlID.argtypes = [window]
    win.GetWindowThreadProcessId.argtypes = [window, ctypes.POINTER(wintypes.DWORD)]

    def label(hwnd, method):
        buf = ctypes.create_unicode_buffer(128)
        method(window(hwnd), buf, 128)
        return buf.value

    def windows(parent=None):
        handles = []
        callback = enum_callback(lambda hwnd, _: handles.append(hwnd) is None)
        if parent:
            win.EnumChildWindows(window(parent), callback, 0)
        else:
            win.EnumWindows(callback, 0)
        return handles

    def owned(hwnd):
        pid = wintypes.DWORD()
        win.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == app_pid

    controls = []
    for _ in range(100):
        for dialog in windows():
            if not owned(dialog) or label(dialog, win.GetClassNameW) != "#32770":
                continue
            if label(dialog, win.GetWindowTextW) != "选择 PDF 或纯文本":
                continue
            controls = [(label(h, win.GetClassNameW), win.GetDlgCtrlID(h), h) for h in windows(dialog)]
            edits = [h for name, _, h in controls if name == "Edit" and win.IsWindowVisible(window(h))]
            ok = next((h for name, ident, h in controls if name == "Button" and ident == 1), None)
            if len(edits) == 1 and ok:
                win.SendMessageW(window(edits[0]), 0x000C, 0, str(pdf))
                win.PostMessageW(window(ok), 0x00F5, 0, 0)
                return
        time.sleep(0.1)
    print("本测试窗口的文件对话框控件", [(name, ident) for name, ident, _ in controls if name in ("Edit", "Button", "ComboBox")])
    raise RuntimeError("未找到本测试窗口的文件名输入框")
