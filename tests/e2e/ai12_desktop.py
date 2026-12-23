"""V13。独立 Tauri 配置、回环 ASGI 和合成发言。仅输出编号及分段耗时。"""
import hashlib
import math
import os
import tempfile
import time
from pathlib import Path
from unittest import skipUnless

from django.conf import settings
from django.core.management import call_command
from django.test import TransactionTestCase, override_settings
from playwright.sync_api import expect

from apps.practice.hearing_live import live_text_blob, reset_live_sessions
from tests.e2e.m3_desktop import desktop_window
from tests.e2e.m4_desktop import local_asgi
from tests.integration import test_m4_hearing as hearing

CASES = [
    ("交付记录", "承运人称已签收。", "请核对是否签收。"),
    ("付款凭证", "尾款尚未付清。", "尾款已经付清了吗？"),
    ("委托事项", "未见代理授权。", "代理授权由谁出具？"),
    ("质量异议", "验收记录缺少签字。", "验收是否完成？"),
    ("发票清单", "本批发票已退回。", "发票有无退回记录？"),
]

# 从回放提交事件到对应出处进入可视区域并经过两次绘制回调。不能把上一条提示计作命中。
MEASURE = """(button, expected) => new Promise(resolve => {
  const start = performance.now();
  let first = null;
  function check() {
    const el = document.querySelector('[aria-label="当庭提示"] blockquote');
    const text = el?.innerText || '';
    if (expected.every(part => text.includes(part)) && el?.getClientRects().length) {
      el.scrollIntoView({block: 'nearest'});
      const rect = el.getBoundingClientRect();
      if (rect.height && rect.top >= 0 && rect.bottom <= innerHeight && !document.hidden) {
        if (first !== null) {
          const request = performance.getEntriesByType('resource').filter(r =>
            r.name.endsWith('/utterances/') && r.startTime >= start).at(-1);
          return resolve([performance.now()-start, request ? request.responseEnd-start : null]);
        }
        first = performance.now();
      }
    } else first = null;
    if (performance.now()-start > 5000) return resolve([null, null]);
    requestAnimationFrame(check);
  }
  button.click();
  requestAnimationFrame(check);
})"""


@skipUnless(os.environ.get("LAW_AI12_LIVE") == "1", "显式启用 AI-12 庭审专项")
@override_settings(MODEL_BACKEND="off")
class HearingSpeed(TransactionTestCase):
    def test_visible_citation_latency_and_cleanup(self):
        self.assertEqual(settings.APP_ENV, "test")
        self.assertEqual(settings.DATABASES["default"]["NAME"], "test_law_eval")
        host = hearing.M4HearingTests(methodName="test_six_permission_modes")
        host.client = self.client
        host.setUp()
        self.addCleanup(reset_live_sessions)
        hid, opened = host.open_hearing()
        self.assertEqual(opened.status_code, 200)
        samples = []
        for i in range(53):
            name, line, question = CASES[i % len(CASES)]
            code = f"XZ-{6300 + i}"
            original = f"虚构{name}。编号 {code}。{line}"
            response = host.host.upload(host.assistant, host.matter_id, f"source-{i}.txt",
                                        original.encode(), f"ai12-live-sample-{i:03}")
            self.assertEqual(response.status_code, 201)
            samples.append((response.json()["id"], original, code + " " + question))
        call_command("run_worker", "--once")
        for mid, _, _ in samples:
            host.add_pack(hid, mid)
        scratch = tempfile.TemporaryDirectory(prefix="law-ai12-", ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        marker = "AI12" + "-DURING-HEARING"
        with local_asgi() as base, desktop_window(scratch=Path(scratch.name)) as (page, _, _playwright):
            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            # 让第一次握手确认晚于首次搜索，稳定复验迟到回执。只处理服务端通用通知。
            page.add_init_script("""{
              const NativeSocket = window.WebSocket;
              window.WebSocket = class extends NativeSocket {
                constructor(...args) {
                  super(...args);
                  if (!this.url.includes('/ws/v1/hearings/')) return;
                  window.closeTestHearing = () => this.close();
                  if (window.heldFirstReady) return;
                  this.addEventListener('message', event => {
                    if (window.heldFirstReady || JSON.parse(event.data).type !== 'ready') return;
                    window.heldFirstReady = true;
                    event.stopImmediatePropagation();
                    window.releaseReady = () => this.dispatchEvent(new MessageEvent('message', {data:event.data}));
                  });
                }
              };
            }""")
            page.evaluate("localStorage.setItem('lawfirm.deviceKey','device-demo-lawyer')")
            page.reload()
            page.get_by_placeholder("https://firm.example", exact=True).fill(base)
            button("连接本所服务").click()
            page.get_by_label("账号", exact=True).fill("demo-lawyer")
            page.get_by_label("密码", exact=True).fill(hearing.PASSWORD)
            button("进入工作台").click()
            button("接谈").click()
            button("示例客户 · 已立案").click()
            button("本次开庭 · 开庭中").click()
            speech = page.get_by_label("回放发言")
            expect(speech).to_be_enabled()
            search = page.get_by_label("当庭检索词")
            search.fill("XZ-6301")
            button("检索原文").click()
            result = page.locator('[aria-label="检索结果"]')
            expect(result).to_contain_text(samples[1][1])
            page.wait_for_function("window.heldFirstReady === true")
            with page.expect_response(lambda r: r.url.endswith(f"/hearings/{hid}/") and r.request.method == "GET"):
                page.evaluate("window.releaseReady()")
            expect(result).to_contain_text(samples[1][1])
            print("迟到的握手确认触发复查，未撤下同版本有效检索结果")
            search.fill("XZ-630")
            button("检索原文").click()
            expect(result).to_contain_text("未取得可核对的出处")
            expect(result.locator("blockquote")).to_have_count(0)
            button("清空检索").click()
            page.evaluate("performance.setResourceTimingBufferSize(2000)")
            timings = []
            print("单窗口单路，无异步任务排队、无模型生成。预热 3 条，计划 50 条。单位 ms")
            print("index,total_visible,server_lookup,submit_to_post_response,post_response_to_visible")
            for i, (mid, original, question) in enumerate(samples):
                speech.fill(question)
                with page.expect_response(lambda r: r.url.endswith("/utterances/") and r.request.method == "POST") as response:
                    visible, post = button("提交发言").evaluate(MEASURE, [original, f"材料 #{mid} 第 1 版", "第 1 页"])
                self.assertEqual(response.value.status, 200)
                prompt = response.value.json()["prompt"]
                if visible is None or not prompt or not prompt["sources"] or prompt["sources"][0]["id"] != mid:
                    print(f"{i - 2},miss-or-timeout")
                    continue
                if i >= 3:
                    timings.append(visible)
                retrieval = prompt["retrieval_ms"]
                elapsed = f"{post:.2f},{visible - post:.2f}" if post is not None else "NA,NA"
                print(f"{i - 2},{visible:.2f},{retrieval:.2f},{elapsed}")
            self.assertEqual(len(timings), 50)
            timings.sort()
            p95 = timings[math.ceil(.95 * len(timings)) - 1]
            print(f"visible_count={len(timings)} p95_ms={p95:.2f} max_ms={max(timings):.2f}")
            self.assertLessEqual(p95, 3000)
            search.fill(marker)
            page.evaluate("window.closeTestHearing()")
            expect(button("重新打开庭次")).to_be_visible()
            expect(search).to_have_count(0)
            for _ in range(50):
                if not live_text_blob(hid):
                    break
                time.sleep(.1)
            self.assertFalse(live_text_blob(hid))
            button("重新打开庭次").click()
            expect(search).to_have_value("")
            expect(page.locator('[aria-label="当庭提示"]')).to_have_count(0)
            print("关闭实际庭审 WebSocket 后，服务端和桌面临时内容清除，重开无旧提示")
            speech.fill(marker)
            button("提交发言").click()
            prompt = page.locator('[aria-label="当庭提示"]')
            expect(prompt).to_contain_text("未取得可核对的出处")
            expect(prompt.locator("blockquote")).to_have_count(0)
            search.fill(marker)
            self.assertIn(marker, live_text_blob(hid))
            button("锁屏").click()
            expect(search).to_have_count(0)
            for _ in range(50):
                if not live_text_blob(hid):
                    break
                time.sleep(.1)
            self.assertFalse(live_text_blob(hid))
            self.assertFalse(page.evaluate(
                "key => [localStorage,sessionStorage].some(store => JSON.stringify(store).includes(key))", marker))
            print("独立检索、近似编号拒答、无出处发言、应用锁屏及服务端临时清理通过")
        markers = [s.encode(encoding) for s in (marker, hashlib.sha256(marker.encode()).hexdigest())
                   for encoding in ("utf-8", "utf-16-le")]
        files = 0
        for item in Path(scratch.name).rglob("*"):
            if item.is_file():
                data = item.read_bytes()
                self.assertFalse(any(m in data for m in markers), "临时目录发现受检标记")
                files += 1
        self.assertGreater(files, 0)
        print(f"当庭临时配置和缓存检查 {files} 个文件，未检出标记或摘要")
