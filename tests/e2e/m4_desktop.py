"""单机 Windows 庭审验收。仅使用临时数据库、WebView2 配置与虚构材料。"""

import hashlib
import os
import socket
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest import skipUnless

import uvicorn
from django.conf import settings
from django.test import TransactionTestCase
from playwright.sync_api import expect

from config.asgi import application
from tests.e2e.m3_desktop import database_call, desktop_window
from tests.integration import test_m4_hearing as hearing


@contextmanager
def local_asgi():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(application, log_level="error", access_log=False, lifespan="off")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(120):
                if server.started:
                    break
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("庭审测试服务未就绪")
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(10)


@skipUnless(os.environ.get("LAW_M4_LIVE") == "1", "显式启用 Windows 庭审测试")
class HearingDesktopTests(TransactionTestCase):
    def test_switch_and_revocation(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertIn(settings.DATABASES["default"]["NAME"], {"test_law_eval", "test_law_eval_m4_review"})
        host = hearing.M4HearingTests(methodName="test_six_permission_modes")
        host.client = self.client
        host.setUp()
        materials = host.upload_pack()
        live, opened = host.open_hearing()
        self.assertEqual(opened.status_code, 200)
        for name, number in (("inspection-draft.txt", 1), ("delivery-receipt.txt", 3), ("email-damage.txt", 2)):
            host.add_pack(live, materials[name], number)
        scratch = tempfile.TemporaryDirectory(prefix="law-hearing-", ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        with local_asgi() as base, desktop_window(scratch=Path(scratch.name)) as (page, _, _playwright):
            sent = []
            marker = "M4-LOCAL-ONLY"
            page.on("websocket", lambda ws: ws.on(
                "framesent", lambda frame: sent.append(True) if marker in str(frame) else None,
            ))

            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            page.get_by_placeholder("https://firm.example", exact=True).fill(base)
            button("连接本所服务").click()
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(hearing.PASSWORD)
            button("进入工作台").click()
            button("接谈").click()
            button("示例客户 · 已立案").click()
            panel = page.locator("section").filter(has=page.get_by_role("heading", name="庭审回放")).last
            panel.get_by_role("button", name="本次开庭 · 开庭中").click()
            speech = panel.get_by_label("回放发言")
            speech.fill("从未收到第二批货")
            button("提交发言").click()
            button("展开依据").click()
            for locator in ("证据 7 第 2 页", "证据 4 第 3 页"):
                expect(panel.get_by_text(locator, exact=True)).to_be_visible()
            speech.fill("签收是否代表验收")
            button("提交发言").click()
            expect(panel.get_by_text("缺少签署版", exact=False)).to_be_visible()
            print("两段计划原句均已在 Tauri 核对，引用不依赖材料加入顺序")

            version = opened.json()["permission"]["record_version"]
            page.on("request", lambda req: sent.append(True) if marker in (req.post_data or "") else None)
            note = panel.get_by_label("电子手记")
            note.fill(marker)
            changed = database_call(lambda: self.client.post(
                f"/api/v1/hearings/{live}/permissions/",
                data=hearing.permission_body(record_version=version, allow_transfer=False, allow_filing=True),
                content_type="application/json", **host.lawyer,
            ))
            self.assertEqual(changed.status_code, 200)
            expect(panel.get_by_text("禁止回传。", exact=False)).to_be_visible()
            expect(speech).to_be_disabled()
            expect(panel.get_by_label("当庭检索词")).to_have_count(0)
            expect(panel.get_by_label("正式笔录")).to_be_disabled()
            expect(button("收起依据")).to_have_count(0)
            expect(note).to_have_value("")
            print("另一会话收回外传许可后，实时通知触发清理，未提交的手记及提示已消失")
            note.fill(marker)
            button("保存手记").click()
            expect(panel.get_by_text(marker, exact=True)).to_be_visible()
            note.fill(marker + "-draft")
            button("建立庭次").click()
            expect(panel.get_by_label("设备", exact=True)).not_to_be_checked()
            expect(note).to_be_disabled()
            expect(note).to_have_value("")
            expect(panel.get_by_text(marker, exact=True)).to_have_count(0)
            panel.get_by_role("button", name="本次开庭 · 开庭中").click()
            expect(note).to_be_enabled()
            expect(panel.get_by_text(marker, exact=True)).to_have_count(0)
            self.assertFalse(sent)
            self.assertFalse(page.evaluate(
                "marker => [localStorage,sessionStorage].some(store => JSON.stringify(store).includes(marker))",
                marker,
            ))
            button("锁屏").click()
            expect(page.get_by_role("heading", name="庭审回放")).to_have_count(0)
            print("切庭和返回后未显示旧手记，HTTP 请求、WebSocket 出站帧及两种 Web 存储未发现标记，锁屏通过")
        markers = [value.encode(encoding) for value in (marker, hashlib.sha256(marker.encode()).hexdigest())
                   for encoding in ("utf-8", "utf-16-le")]
        checked = 0
        for path in Path(scratch.name).rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                self.assertFalse(any(item in data for item in markers), f"发现手记残留 {path.relative_to(scratch.name)}")
                checked += 1
        self.assertGreater(checked, 0)
        print(f"退出后检查 WebView2 配置、缓存和独立原生临时目录 {checked} 个文件，未检出标记或摘要")
