"""V01，真实拒绝连接。仅通过 Django 隔离测试运行，不停用用户的 Ollama。"""
import io
import socket

from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.practice.models import SkillRun


class OfflineTests(TestCase):
    def test_refused_loopback_keeps_manual_entry(self):
        from tests.integration.test_m2_materials import M2MaterialTests

        host = M2MaterialTests(methodName="test_import_receipt_preview_and_page_links")
        host.client = self.client
        host.setUp()
        matter, headers = host.filed_matter()
        host.upload(headers, matter, "offline.txt", "虚构付款记录。".encode(), "ai0-offline")
        call_command("run_worker", "--once")
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))  # 保留端口但不监听
            url = f"http://127.0.0.1:{unused.getsockname()[1]}"
            with override_settings(OLLAMA_BASE_URL=url, MODEL_BACKEND="ollama"):
                output = io.StringIO()
                with self.assertRaises(SystemExit) as exit_info:
                    call_command("evaluate_agent", "--backend", "ollama", "--suite", "synthetic_v2",
                                 "--strict", stdout=output)
                self.assertEqual(exit_info.exception.code, 1)
                self.assertIn("未验证", output.getvalue())
                result = self.client.post(f"/api/v1/matters/{matter}/skills/",
                                          data={"skill": "timeline"},
                                          content_type="application/json", **headers).json()
                self.assertEqual(result["status"], SkillRun.UNAVAILABLE)
                self.assertFalse(result["simulated"])
                self.assertFalse(result["suggestions"])
                self.assertIn("人工录入", result["reason"])
                manual = self.client.post(
                    f"/api/v1/matters/{matter}/facts/",
                    data={"body": "虚构待核陈述", "fact_type": "client_claim"},
                    content_type="application/json", **headers)
                self.assertEqual(manual.status_code, 201, manual.content)
                self.assertEqual(manual.json()["status"], "open")
