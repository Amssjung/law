"""仅在隔离库用两笔反向虚构交易核对实际本地请求。只记录状态及引文命中数。"""
import json
import os
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import TestCase, override_settings

from apps.practice import analysis, model_gateway
from apps.practice.models import AnalysisStep, FactStatement
from tests.integration.test_m7_ops import material_host
from tests.integration.test_r9_relations import other_case


@skipUnless(os.environ.get("LAW_R9_LIVE") == "1", "显式启用 R9 本地模型复验")
@override_settings(MODEL_BACKEND="ollama", OLLAMA_MODEL="qwen3:8b")
class LocalRelations(TestCase):
    def test_opposite_roles_in_real_requests(self):
        self.assertEqual((settings.APP_ENV, settings.DATABASES["default"]["NAME"]), ("test", "test_law_eval"))
        self.assertEqual(model_gateway.local_endpoint(), ("127.0.0.1", 11434))
        self.assertTrue(model_gateway.inventory()[settings.OLLAMA_MODEL].startswith("500a1f067a9f"))
        host = material_host(self)
        first, headers = host.filed_matter()
        a = "示例客户已向示例买方支付货款10000元。"
        b = "示例买方应向示例客户支付货款20000元。"
        self.assertEqual(host.upload(headers, first, "正向.txt", a.encode(), "direct-r9").status_code, 201)
        second = other_case(self, host, headers, first, b)
        lawyer = host.auth("demo-lawyer")
        invoke = model_gateway.invoke
        passed = 0
        for mid, goal, role, quote, excluded, other_role in (
            (first, "defend", "委托方向相对方，已付", a, b, "相对方向委托方"),
            (second, "recover", "相对方向委托方，应付", b, a, "委托方向相对方"),
        ):
            root = f"/api/v1/matters/{mid}/"
            data = self.client.get(root + "relations/", **lawyer).json()
            event, = data["events"]
            saved = self.client.post(root + "relations/", dict(revision=0, basis=data["basis"],
                                     goal=goal, selected=[event["key"]]), content_type="application/json", **lawyer)
            self.assertEqual(saved.status_code, 200)
            path = root + "analysis/"
            request = dict(action="start", mode="team", request_id=str(uuid4()), material_id=event["material"], page=1)
            self.assertEqual(self.client.post(path, request, content_type="application/json", **headers).status_code, 201)
            ticket = analysis.claim()
            self.assertEqual((ticket.matter_id, ticket.name), (mid, "fact_extract"))

            def observed(req, recheck):
                self.assertIn(role, req.prompt)
                self.assertIn(quote, req.prompt)
                self.assertIn(data["goals"][goal], req.prompt)
                self.assertNotIn(excluded, req.prompt)
                self.assertNotIn(other_role, req.prompt)
                result = invoke(req, recheck)
                self.assertEqual(result.status, "candidate")
                rows = json.loads(result.text)["suggestions"]
                print("raw_count", len(rows), "quoted", sum(bool(r["quote"]) and r["quote"] in quote for r in rows),
                      "bank_direction", sum(bool(r["direction"]) for r in rows))
                return result

            with patch.object(model_gateway, "invoke", side_effect=observed) as calls:
                analysis.execute(ticket)
                calls.assert_called_once()
            step = AnalysisStep.objects.get(run_id=ticket.run_id, name=ticket.name)
            hits = sum(row["support_quote"].rstrip("。") == row["candidate"].rstrip("。") == quote.rstrip("。")
                       and not row["direction"] for row in step.result or [])
            print("case_role", event["payer"], "model", settings.OLLAMA_MODEL, "step", step.status, "cited", hits)
            passed += int(step.status == AnalysisStep.DONE and hits > 0)
            state = self.client.get(path, **headers).json()["run"]
            if state["status"] == "active":
                cancel = dict(action="cancel", run_id=state["id"], revision=state["revision"])
                self.assertEqual(self.client.post(path, cancel, content_type="application/json", **headers).status_code, 200)
        self.assertFalse(FactStatement.objects.exists())
        self.assertEqual(passed, 2, "两案均须产出带有可核验原句的候选")
