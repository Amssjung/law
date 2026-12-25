"""真实回环 HTTP、独立服务和工作进程，使用虚构案件及测试用设备登录。"""
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, RemoteDisconnected

from django.conf import settings
from django.test import TransactionTestCase, override_settings

from apps.accounts.models import AuditEvent
from apps.practice.models import AnalysisRun, AnalysisStep
from tests.integration.test_ai2_analysis import Scenario


@override_settings(MODEL_BACKEND="fixture")
class ReceiptRecovery(Scenario, TransactionTestCase):
    def setUp(self):
        self.assertEqual((settings.APP_ENV, settings.DATABASES["default"]["NAME"]), ("test", "test_law_eval"))
        super().setUp()
        scratch = tempfile.TemporaryDirectory(prefix="law-r13-")
        self.addCleanup(scratch.cleanup)
        self.env = dict(os.environ, TEMP=scratch.name, TMP=scratch.name, TMPDIR=scratch.name)

    def post_to_new_server(self, payload, mode):
        command = [sys.executable, "-B", "-m", "scripts.r13.loopback", mode]
        with subprocess.Popen(command, env=self.env, stdout=subprocess.PIPE, text=True) as server:
            with ThreadPoolExecutor(max_workers=1) as pool:
                try:
                    line = pool.submit(server.stdout.readline).result(timeout=25)
                    self.assertTrue(line.startswith("port "), "临时服务未就绪")
                    client = HTTPConnection("127.0.0.1", int(line.split()[1]), timeout=20)
                    try:
                        headers = {key.removeprefix("HTTP_").replace("_", "-"): value
                                   for key, value in self.headers.items()}
                        headers["Content-Type"] = "application/json"
                        client.request("POST", self.path, body=json.dumps(payload), headers=headers)
                        if mode == "drop":
                            with self.assertRaises((RemoteDisconnected, ConnectionResetError, ConnectionAbortedError)):
                                client.getresponse()
                            self.assertEqual(server.wait(timeout=15), 73)
                            return None
                        response = client.getresponse()
                        self.assertEqual(response.status, 200)
                        result = json.loads(response.read())["run"]
                        self.assertEqual(server.wait(timeout=15), 0)
                        return result
                    finally:
                        client.close()
                finally:
                    if server.poll() is None:
                        server.terminate()
                        server.wait(timeout=10)

    def worker(self, expected):
        message = subprocess.check_output([sys.executable, "-B", "-m", "scripts.r13.loopback", "worker"],
                                          env=self.env, text=True, timeout=30)
        self.assertEqual(message.strip(), f"processed {expected}")

    def test_lost_start_and_review_then_new_process_settles_once(self):
        self.start["mode"] = "team"
        self.post_to_new_server(self.start, "drop")
        initial = AnalysisRun.objects.get()
        count = initial.steps.count()
        self.assertEqual(initial.status, AnalysisRun.ACTIVE)
        replay = self.post_to_new_server(self.start, "reply")
        self.assertEqual((replay["id"], len(replay["steps"])), (initial.pk, count))
        self.assertEqual(AnalysisRun.objects.count(), 1)
        print("start lost before response, new server replay 200, single round", flush=True)
        for _ in range(count - 1):
            self.worker(1)
        self.worker(0)
        state = self.latest()
        self.assertEqual(state["status"], AnalysisRun.REVIEW)
        report = state["report"]
        positions = ["retain"] * len(report["objections"]) + ["supplement"] * len(report["counterpoints"])
        self.assertTrue(positions)
        review = dict(action="review", run_id=state["id"], revision=state["revision"], positions=positions)
        self.post_to_new_server(review, "drop")
        self.worker(1)
        self.worker(0)
        result = self.post_to_new_server(review, "reply")
        self.assertEqual(result["status"], AnalysisRun.COMPLETE)
        self.assertEqual(result["summary"]["positions"], positions)
        self.assertEqual(result["report"], report)
        self.assertEqual(AnalysisStep.objects.filter(run=initial, status=AnalysisStep.DONE, attempts=1).count(), count)
        self.post(dict(review, positions=["pending"] * len(positions)), 409)
        for action in ("analysis.start", "analysis.review", "analysis.complete"):
            self.assertEqual(AuditEvent.objects.filter(action=action).count(), 1)
        print("review lost before response, restarted worker, replay 200, divergent review 409, audits 1/1/1")
