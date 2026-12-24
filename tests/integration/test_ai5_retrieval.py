"""V02、V07。仅使用虚构材料和测试恢复库。"""
import tempfile
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.models import Device
from apps.core.backup import create_backup
from apps.practice import model_gateway as gateway, skills
from apps.practice.models import AuthorizationScope, CaseCard, MaterialPage, MaterialRecord, ModelPurpose, SkillRun
from scripts.ai0.corpus import snapshot
from tests.integration.test_m2_materials import PASSWORD
from tests.integration.test_m7_ops import isolated_restore, material_host

LOCAL = dict(MODEL_BACKEND="ollama", OLLAMA_BASE_URL="http://127.0.0.1:11434")
META = {"model_info": {"general.parameter_count": 1}, "capabilities": ["embedding"]}


class Scenario:
    def search(self, status=200, **kwargs):
        data = {"query": "云舟项目尾款付清", **kwargs}
        response = self.client.post(f"/api/v1/matters/{self.mid}/retrieve/", data,
                                    content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, status, response.content)
        self.assertEqual(response["Cache-Control"], "no-store")
        if status != 200:
            self.assertEqual(set(response.json()), {"detail"})
        return response.json()

    def prepare(self):
        self.host = material_host(self)
        self.mid, self.headers = self.host.filed_matter()
        response = self.host.upload(self.headers, self.mid, "example.txt",
                                    "云舟项目尾款已付清，实收 80,000 元".encode(), "ai5-example-text")
        self.assertEqual(response.status_code, 201)
        call_command("run_worker", "--once")
        self.m = MaterialRecord.objects.get(pk=response.json()["id"])

    def enable(self):
        policy = skills.ensure_purpose(self.m.firm, ModelPurpose.EMBEDDING)
        self.assertFalse(policy.enabled)
        self.assertEqual(policy.retention, ModelPurpose.METRICS)
        policy.enabled = True
        policy.save()
        return policy


@override_settings(**LOCAL)
class RetrievalTests(Scenario, TestCase):
    def setUp(self):
        self.prepare()

    def test_entire_volume_conflicts_and_unreadable_pages(self):
        pages, gaps = snapshot()
        docs = {}
        for label in "AB":
            docs[label] = MaterialRecord.objects.create(
                firm=self.m.firm, matter=self.m.matter, original_name=label, content_type="application/pdf",
                expected_pages=50, state="held", parse_status="parsed")
        self.m.pages.update(status=MaterialPage.NEEDS_CHECK)
        MaterialPage.objects.bulk_create([
            MaterialPage(material=docs[k[0]], page_number=int(k[1:3]), text=v) for k, v in pages.items()
        ] + [MaterialPage(material=docs[k[0]], page_number=int(k[1:3]), text="云舟尾款未付",
                          status=MaterialPage.NEEDS_CHECK) for k in gaps])
        for query, a, b in [("云舟项目尾款付清", 17, 50), ("云舟项目送达日", 1, 1), ("青溪仓库收货数量", 30, 32)]:
            result = self.search(query=query, limit=2)
            self.assertFalse(result["complete"])
            self.assertEqual(result["skipped"], 3)
            self.assertEqual({(r["id"], r["page"]) for r in result["results"]}, {(docs["A"].pk, a), (docs["B"].pk, b)})
            for row in result["results"]:
                self.assertEqual(row["quote"], pages[f"{row['name']}{row['page']:02}-v1"])
        self.assertFalse(self.search(query="车辆维修发票")["results"])

    def test_lexical_modes_limits_and_current_version(self):
        with patch.object(gateway, "embed") as embed:
            self.assertTrue(self.search()["notice"])
            self.search(503, mode="vector")
            self.assertTrue(self.search(mode="exact", query="８００００")["results"])
            self.assertFalse(self.search(mode="exact", query="8000")["results"])
            self.assertTrue(self.search(mode="keyword", query="实收尾款")["results"])
            for data in ({"mode": []}, {"scope": "all"}, {"limit": True}, {"query": "   "},
                         {"query": "a" * 129}, {"matter_id": 5}):
                self.search(400, **data)
            self.enable()
            replacement = MaterialRecord.objects.create(
                firm=self.m.firm, matter=self.m.matter, state="held", previous=self.m, version_number=2)
            self.assertFalse(self.search()["results"])
            MaterialPage.objects.create(material=replacement, text="甲" * 599 + "云舟项目" + "乙" * 600, page_number=3)
            row, = self.search(query="云舟项目", mode="exact")["results"]
            self.assertEqual((row["version"], row["page"], row["offset"]), (2, 3, 440))
            replacement.pages.update(text="甲" * 596 + "80000元和8000.50元")
            self.assertFalse(self.search(query="8000", mode="exact")["results"])
            self.assertTrue(self.search(query="8000.50", mode="exact")["results"])
            embed.assert_not_called()
            replacement.pages.update(text="甲" * 65000 + "云舟项目")
            # R4 超长卷只在混合模式按去重后的预算尝试向量。返回残缺时必须退回全卷文字。
            embed.return_value = [[1.0]]
            result = self.search(query="云舟项目")
            self.assertTrue(result["results"])
            self.assertFalse(result["vector_used"])
            self.assertIn("仅使用文字", result["notice"])
            self.search(503, mode="vector")
            embed.assert_called_once()
            self.assertLessEqual(len(embed.call_args.args[0]), gateway.EMBED_LIMIT + 1)

    def test_vectors_only_metrics_and_explicit_fallback(self):
        self.assertTrue(self.client.login(username="demo-admin", password=PASSWORD))
        self.assertContains(self.client.get("/manage/model/"), "本地向量检索独立启用")
        params = {"purpose": ModelPurpose.EMBEDDING}
        path = "/manage/model/purpose/"
        self.assertEqual(self.client.post(path, {**params, "action": "enable"}).status_code, 302)
        self.assertEqual(self.client.post(path, {
            **params, "action": "retain", "retention": ModelPurpose.SUGGESTION,
        }).status_code, 400)
        self.client.logout()
        with patch.object(gateway, "_request", side_effect=[META, {
                "model": gateway.EMBED_MODEL, "embeddings": [[1] * gateway.EMBED_DIM] * 2}]):
            result = self.search(mode="vector")
        self.assertTrue(result["vector_used"])
        self.assertEqual(result["results"][0]["id"], self.m.id)
        run = SkillRun.objects.get(skill=ModelPurpose.EMBEDDING)
        self.assertIsNone(run.matter_id)
        self.assertIsNone(run.requested_by_id)
        self.assertIsNone(run.material_id)
        with patch.object(gateway, "_request", side_effect=TimeoutError):
            self.search(503, mode="vector")
            self.assertFalse(self.search()["vector_used"])

    def test_change_while_waiting(self):
        policy = self.enable()

        def change(action, status):
            def reply(endpoint, path, *args, **kwargs):
                if path == "/api/show":
                    return META
                action()
                return {}
            with patch.object(gateway, "_request", side_effect=reply):
                self.search(status)

        change(lambda: self.m.pages.update(text="换页"), 409)
        change(lambda: ModelPurpose.objects.filter(pk=policy.pk).update(enabled=False), 403)
        ModelPurpose.objects.filter(pk=policy.pk).update(enabled=True)
        change(lambda: Device.objects.filter(user__username="demo-assistant").update(enabled=False), 404)


@override_settings(**LOCAL)
class CardTests(Scenario, TestCase):
    def test_separate_scopes_and_withdrawal(self):
        from tests.integration.test_m6_cards import M6CardTests
        host = M6CardTests(methodName="test_withdraw_and_old_case_change_stop_reuse_without_leaking")
        host.client = self.client
        host.setUp()
        host.prepare_old_card_source()
        card = host.publish_card()
        self.headers, self.mid = host.other, host.old_id
        self.search(404, query="检验报告")
        self.mid = host.file_other_matter()
        old = MaterialRecord.objects.get(matter_id=host.old_id)
        old.pages.update(text="同名主体云舟项目尾款付清")
        self.assertFalse(self.search(mode="exact")["results"])
        params = dict(scope="cards", query="检验报告", mode="exact")
        row, = self.search(**params)["results"]
        self.assertIsNone(row["page"])
        self.assertNotIn("matter_id", row)
        self.assertNotIn(old.original_name, str(row))
        self.assertNotIn("同名主体", str(row))
        self.assertEqual(row["id"], card["id"])
        policy = skills.ensure_purpose(old.firm, ModelPurpose.EMBEDDING)
        policy.enabled = True
        policy.save()
        with patch.object(gateway, "_request", side_effect=[META, {
                "model": gateway.EMBED_MODEL, "embeddings": [[1] * gateway.EMBED_DIM] * 2}]) as request:
            self.assertTrue(self.search(mode="vector", scope="cards")["vector_used"])
            self.assertNotIn("同名主体", str(request.call_args))
            self.assertNotIn(old.original_name, str(request.call_args))

        withdrawn = self.client.post(f"/api/v1/cards/{card['id']}/withdraw/",
            {"record_version": CaseCard.objects.get(pk=card["id"]).record_version},
            content_type="application/json", **host.reviewer)
        self.assertEqual(withdrawn.status_code, 200)
        self.assertFalse(self.search(**params)["results"])
        with patch.object(gateway, "embed") as embed:
            self.assertFalse(self.search(scope="cards", mode="vector")["results"])
            embed.assert_not_called()
        self.assertEqual(self.client.get(f"/api/v1/cards/{card['id']}/", **host.other).status_code, 404)


class RecoveryTests(Scenario, TransactionTestCase):
    def test_backup_replay_before_reopening(self):
        self.prepare()
        with tempfile.TemporaryDirectory() as root, override_settings(BACKUP_ROOT=root):
            backup = create_backup("ai5-replay")
            def revoke():
                AuthorizationScope.objects.filter(matter_id=self.mid, user__username="demo-assistant").update(
                    revoked_at=timezone.now())
            revoke()
            self.search(404)
            with isolated_restore(backup) as (db, folder):
                self.headers = self.host.auth("demo-assistant")
                self.search(503)
                with self.assertRaises(CommandError):
                    call_command("confirm_retrieval_review", reviewed_database="wrong")
                revoke()
                call_command("confirm_retrieval_review", reviewed_database=db.settings_dict["NAME"])
                self.search(404)
                self.headers = self.host.auth("demo-lawyer")
                self.assertTrue(self.search()["results"])


@override_settings(**LOCAL)
class LocalTests(SimpleTestCase):
    def test_refuse_remote_and_malformed_vectors(self):
        for meta in ({**META, "remote_host": "outside"}, {**META, "capabilities": []}):
            with patch.object(gateway, "_request", return_value=meta) as request:
                self.assertIsNone(gateway.embed(["测试"], lambda: None))
                self.assertEqual(request.call_count, 1)
        for rows in ([], [[0]], [[0] * 1024], [[float("nan")] * 1024], [[True] * 1024]):
            with patch.object(gateway, "_request", side_effect=[META, {"model": gateway.EMBED_MODEL, "embeddings": rows}]):
                self.assertIsNone(gateway.embed(["测试"], lambda: None))
