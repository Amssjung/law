"""本机 WSGI 对照。只中断测试自己创建的回环连接，按实际发生异常的阶段计数。"""
import json
import os
import socket
import struct
from http.client import HTTPConnection
from threading import Event
from unittest.mock import patch

from django.conf import settings
from django.core.servers import basehttp
from django.test import LiveServerTestCase, override_settings

from apps.accounts.models import AuditEvent
from apps.practice.models import AnalysisRun
from tests.integration.test_ai2_analysis import Scenario


@override_settings(MODEL_BACKEND="fixture")
class LocalDisconnect(Scenario, LiveServerTestCase):
    host = "127.0.0.1"

    def break_connection(self, *, writing):
        self.assertEqual((settings.APP_ENV, settings.DATABASES["default"]["NAME"]), ("test", "test_law_eval"))
        phase = "writing_response" if writing else "reading_next_request"
        reached, reset, observed = Event(), Event(), Event()
        observations = []
        target = basehttp.ServerHandler if writing else basehttp.WSGIRequestHandler
        method = "_write" if writing else "handle_one_request"
        original = getattr(target, method)

        def watch(handler, *args):
            request = handler.request_handler if writing else handler
            # 对读取的观察从一次响应之后开始，此时 path 还是前一次的请求路径。
            if getattr(request, "path", None) != self.path or reached.is_set():
                return original(handler, *args)
            reached.set()
            if not reset.wait(10):
                raise RuntimeError("等待测试连接关闭超时")
            try:
                return original(handler, *args)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError) as exc:
                observations.append((phase, type(exc).__name__, getattr(exc, "winerror", exc.errno)))
                observed.set()
                raise

        client = HTTPConnection("127.0.0.1", self.server_thread.port, timeout=15)
        headers = {key.removeprefix("HTTP_").replace("_", "-"): value for key, value in self.headers.items()}
        headers["Content-Type"] = "application/json"
        with patch.object(target, method, watch):
            try:
                client.request("POST", self.path, body=json.dumps(self.start), headers=headers)
                if not writing:
                    response = client.getresponse()
                    self.assertEqual(response.status, 201)
                    self.assertEqual(json.loads(response.read())["run"]["id"], AnalysisRun.objects.get().pk)
                self.assertTrue(reached.wait(10), phase)
                self.assertEqual(AnalysisRun.objects.count(), 1)
                linger = struct.pack("HH" if os.name == "nt" else "ii", 1, 0)
                client.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            finally:
                client.close()
                reset.set()
            self.assertTrue(observed.wait(10), "未观察到目标阶段的连接异常")
        self.assertEqual(len(observations), 1)
        self.assertEqual(self.post(self.start)["id"], AnalysisRun.objects.get().pk)
        self.assertEqual(AuditEvent.objects.filter(action="analysis.start").count(), 1)
        print("controlled_client_reset", *observations[0], "client_receipt", 0 if writing else 201,
              "replay 200 run 1 audit 1", flush=True)

    def test_client_disappears_during_response(self):
        self.break_connection(writing=True)

    def test_client_disappears_after_complete_response(self):
        self.break_connection(writing=False)
