"""显式运行，使用测试库中的虚构材料和已安装的本机生成与嵌入模型。"""
import os
from time import perf_counter
from unittest import skipUnless
from uuid import uuid4

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.practice import analysis, model_gateway
from apps.practice.models import FactStatement, MaterialPage, MaterialRecord, SkillSuggestion
from scripts.ai8.samples import examples
from tests.integration import test_ai5_retrieval as search
from tests.integration.test_m7_ops import material_host


@skipUnless(os.environ.get("LAW_R4_LIVE") == "1", "需要显式启用 R4 本地测试")
@override_settings(**search.LOCAL, OLLAMA_MODEL="qwen3:8b")
class LocalReview(search.Scenario, TestCase):
    def setUp(self):
        self.assertEqual((settings.APP_ENV, settings.DATABASES["default"]["NAME"]), ("test", "test_law_eval"))
        self.assertEqual(model_gateway.local_endpoint(), ("127.0.0.1", 11434))
        self.assertTrue(model_gateway.inventory()[settings.OLLAMA_MODEL].startswith("500a1f067a9f"))

    def test_long_page(self):
        host = material_host(self)
        mid, headers = host.filed_matter()
        text = "\n\n".join(examples())
        receipt = host.upload(headers, mid, "synthetic.txt", text.encode(), "r4-long-page")
        self.assertEqual(receipt.status_code, 201, receipt.content)
        call_command("run_worker", "--once")
        start = perf_counter()
        path = f"/api/v1/matters/{mid}/analysis/"
        request = dict(request_id=str(uuid4()), action="start", mode="team", material_id=receipt.json()["id"], page=1)
        response = self.client.post(path, request, content_type="application/json", **headers)
        self.assertEqual(response.status_code, 201)
        while ticket := analysis.claim():
            ok = analysis.execute(ticket)
            print(ticket.name, ok, flush=True)
            self.assertTrue(ok)
        state = self.client.get(path, **headers).json()["run"]
        self.assertEqual(state["status"], "review")
        batches = state["report"]["batches"]
        self.assertEqual(len(batches), 2)
        self.assertEqual([b["dates"] for b in batches], [["2026-03-02"], ["2026-03-05"]])
        self.assertEqual([r["kind"] for r in state["report"]["objections"]], ["同批次动作日期不一"] * 2)
        events = state["branches"]["timeline"]
        self.assertEqual(len(events), 2)
        self.assertTrue(all(text.startswith(r["support_quote"], r["source_offset"]) for r in events))
        self.assertFalse(FactStatement.objects.exists() or SkillSuggestion.objects.exists())
        print("synthetic chars", len(text), "batches", len(batches), "events", len(events),
              "objections", len(state["report"]["objections"]), "seconds", round(perf_counter() - start, 2))

    def test_volume(self):
        self.prepare()
        self.enable()
        self.m.pages.update(status=MaterialPage.NEEDS_CHECK)
        doc = MaterialRecord.objects.create(firm=self.m.firm, matter=self.m.matter, original_name="虚构卷",
                                             content_type="application/pdf", expected_pages=500,
                                             state="held", parse_status="parsed")
        special = {1: "青溪机械有限公司已支付尾款。", 202: "青溪机械有限公司已支付尾款。",
                   500: "青溪机械有限公司尾款尚未支付。", 3: "青溪实业有限公司尾款尚未支付。"}
        MaterialPage.objects.bulk_create([
            MaterialPage(material=doc, page_number=n, text=special.get(n, f"第{n}号目录，归档保管记录。"))
            for n in range(1, 501)])
        start = perf_counter()
        result = self.search(query="青溪机械有限公司 尾款", limit=2)
        self.assertTrue(result["vector_used"])
        self.assertIn("128", result["notice"])
        self.assertFalse(result["complete"])
        hits = {r["page"]: r for r in result["results"]}
        self.assertEqual(set(hits), {1, 500})
        self.assertEqual([d["page"] for d in hits[1]["duplicates"]], [202])
        print("pages 500 vector texts 128 positive 1 duplicate 202 negative 500 seconds",
              round(perf_counter() - start, 2))
