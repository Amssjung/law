"""R3 路由、版本失效和人工回退。使用隔离数据库与虚构材料。"""
from dataclasses import replace
from unittest.mock import patch

from django.test import Client, SimpleTestCase, TestCase, override_settings

from apps.accounts.models import AuditEvent, User
from apps.practice import analysis, model_gateway as gateway, skills
from apps.practice.models import AnalysisRun, ModelPurpose as P, SkillRun
from tests.integration import test_ai1_gateway as base
from tests.integration.test_ai2_analysis import Scenario

NAME = "qwen3:14b"
SHA = "b" * 64
TAGS = {"models": [{"name": NAME, "digest": SHA}]}
LOCAL = dict(MODEL_BACKEND="ollama", OLLAMA_BASE_URL="http://127.0.0.1:11434", OLLAMA_MODEL="qwen3:8b")


@override_settings(**LOCAL)
class GatewayTests(SimpleTestCase):
    def test_pin_checked_before_and_after_generation(self):
        call = replace(base.CALL, model=NAME, digest=SHA)
        changed = {"models": [{"name": NAME, "digest": "a" * 64}]}
        good = dict(base.answer('{"draft":"虚构回复"}'), model=NAME)
        for responses, expected in (
            ([base.INFO, TAGS, good, TAGS], "candidate"),
            ([base.INFO, changed], "unavailable"),
            ([base.INFO, TAGS, good, changed], "unavailable"),
            ([base.INFO, TAGS, dict(good, model="other:1")], "unavailable"),
            ([dict(base.INFO, remote_host="remote")], "unavailable"),
            ([base.INFO, OSError()], "unavailable"),
        ):
            with patch.object(gateway, "_request", side_effect=responses) as send:
                result = gateway.invoke(call, lambda: None)
                self.assertEqual(result.status, expected)
                self.assertEqual(result.text, "虚构回复" if expected == "candidate" else None)
                self.assertEqual(len(responses), send.call_count)
                if len(responses) <= 2:
                    self.assertNotIn(call.prompt, repr(send.call_args_list))
        with patch.object(gateway, "_request") as send:
            self.assertEqual(gateway.invoke(replace(call, digest="bad"), lambda: None).status, "blocked")
            send.assert_not_called()

    def test_inventory_rejects_alias_duplicate_embedding_and_untrusted_url(self):
        tags = {"models": TAGS["models"] + [
            {"name": "x:cloud", "digest": SHA}, {"name": "no-tag", "digest": SHA},
            {"name": "embed:1", "digest": SHA}, {"name": "alias:1", "digest": SHA, "remote_model": NAME}]}
        with patch.object(gateway, "_request", side_effect=[
                tags, base.INFO, dict(base.INFO, capabilities=["embedding"]), {"models": TAGS["models"] * 2}]):
            self.assertEqual(gateway.inventory(generation_only=True), {NAME: SHA})
            self.assertEqual(gateway.inventory(), {})
        with override_settings(OLLAMA_BASE_URL="https://example.invalid"), patch.object(gateway, "_request") as send:
            self.assertEqual(gateway.inventory(), {})
            send.assert_not_called()


@override_settings(**LOCAL)
class PolicyTests(TestCase):
    def setUp(self):
        self.host = base.BusinessTests(methodName="test_device_disabled_during_call_discards_response")
        self.host.client = self.client
        self.host.setUp()
        self.web = Client()
        self.admin = User.objects.get(username="demo-admin")
        self.web.force_login(self.admin)
        self.row = skills.ensure_purpose(self.admin.firm, P.STRATEGY)
        self.url = "/manage/model/purpose/"
        self.data = dict(purpose=P.STRATEGY, action="pin", revision="0", selection=NAME + "|" + SHA)

    def pin(self):
        with patch.object(gateway, "_request", side_effect=[TAGS, base.INFO]):
            self.assertEqual(self.web.post(self.url, self.data).status_code, 302)

    def test_manual_pin_and_offline_rollback(self):
        with patch.object(gateway, "_request", side_effect=[TAGS, base.INFO]):
            self.assertContains(self.web.get("/manage/model/?local=1"), NAME + "|" + SHA, count=5)
        self.pin()
        self.row.refresh_from_db()
        self.assertEqual((self.row.pinned_model, self.row.pinned_digest, self.row.route_revision), (NAME, SHA, 1))
        self.assertIn(SHA, AuditEvent.objects.get(action="model.route").summary)
        by_id = {p["purpose"]: p for p in skills.capability_for(self.host.user)["purposes"]}
        self.assertEqual(by_id[P.STRATEGY]["model"], NAME)
        self.assertFalse(by_id[P.FACT]["pinned"])
        with patch.object(gateway, "_request", side_effect=OSError):
            self.assertContains(self.web.get("/manage/model/?local=1"), "未取得本地模型清单")
            self.assertEqual(self.web.post(self.url, dict(self.data, revision=1)).status_code, 400)
        with patch.object(gateway, "_request") as send:
            reset = dict(action="inherit", purpose=P.STRATEGY, revision=0)
            self.assertEqual(self.web.post(self.url, reset).status_code, 400)
            self.assertEqual(self.web.post(self.url, dict(reset, revision=1)).status_code, 302)
            send.assert_not_called()
        self.row.refresh_from_db()
        self.assertEqual((self.row.pinned_model, self.row.pinned_digest, self.row.route_revision), ("", "", 2))

    def test_reject_invalid_choice_disabled_user_and_non_admin(self):
        with patch.object(gateway, "_request") as send:
            for choice in ("", NAME, NAME + "|", "alias:cloud|" + SHA, NAME + "|x"):
                self.assertEqual(self.web.post(self.url, dict(self.data, selection=choice)).status_code, 400)
            self.assertEqual(self.web.post(self.url, dict(self.data, purpose=P.EMBEDDING)).status_code, 400)
            self.web.force_login(self.host.user)
            self.assertEqual(self.web.get("/manage/model/?local=1").status_code, 403)
            self.assertEqual(self.web.post(self.url, self.data).status_code, 403)
            send.assert_not_called()

        def disable(*args):
            User.objects.filter(pk=self.admin.pk).update(is_active=False)
            return True

        with patch.object(gateway, "confirm_local", side_effect=disable):
            self.assertFalse(skills.set_route(self.admin, P.STRATEGY, NAME, SHA, "0"))
        self.assertFalse(AuditEvent.objects.filter(action="model.route").exists())

    def test_no_silent_fallback_and_metrics_only(self):
        self.pin()
        with patch.object(gateway, "_request", side_effect=[base.INFO, {"models": []}]) as send:
            self.assertEqual(self.host.post().json()["status"], "unavailable")
            self.assertEqual(send.call_count, 2)
        run = SkillRun.objects.get()
        self.assertEqual((run.routed_model, run.routed_digest), (NAME, SHA))
        skills.set_retention(self.admin, P.STRATEGY, P.METRICS)
        with patch.object(gateway, "invoke", return_value=gateway.ModelResult("unavailable")) as invoke:
            self.host.post()
            request = invoke.call_args.args[0]
            self.assertEqual((request.model, request.digest), (NAME, SHA))
        last = SkillRun.objects.latest("pk")
        self.assertEqual((last.routed_model, last.routed_digest, last.matter_id), ("", "", None))

    def test_toggle_twice_before_generation_still_invalidates_request(self):
        def toggle(*args, **kwargs):
            for enabled in (False, True):
                skills.set_purpose(self.admin, P.STRATEGY, enabled)
            return base.INFO

        with patch.object(gateway, "_request", side_effect=toggle) as send:
            self.assertEqual(self.host.post().status_code, 403)
            self.assertEqual(send.call_count, 1)
        self.assertFalse(SkillRun.objects.exists())

    def test_default_change_then_restore_invalidates_receipt(self):
        def change(*args, **kwargs):
            for name in (NAME, ""):
                skills.set_allowed_model(self.admin, name)

        with patch.object(gateway.LocalModel, "generate", side_effect=change):
            self.assertEqual(self.host.post().status_code, 403)
        self.assertFalse(SkillRun.objects.exists())


@override_settings(**LOCAL)
class JointTests(Scenario, TestCase):
    def test_branches_use_separate_routes_and_reject_stale_results(self):
        admin = User.objects.get(username="demo-admin")
        skills.ensure_purpose(admin.firm, P.FACT)
        with patch.object(gateway, "confirm_local", return_value=True):
            self.assertTrue(skills.set_route(admin, P.FACT, NAME, SHA, "0"))
        self.begin()
        first, second = analysis.claim(), analysis.claim()
        with patch.object(gateway, "invoke", return_value=gateway.ModelResult("unavailable")) as invoke:
            for ticket in (first, second):
                analysis.execute(ticket)
            used = {c.args[0].purpose: (c.args[0].model, c.args[0].digest) for c in invoke.call_args_list}
            self.assertEqual(used, {P.FACT: (NAME, SHA), P.TIMELINE: ("qwen3:8b", "")})
        self.assertTrue(skills.set_route(admin, P.FACT, "", "", "1"))
        with patch.object(gateway, "confirm_local", return_value=True):
            self.assertTrue(skills.set_route(admin, P.FACT, NAME, SHA, "2"))
        self.assertEqual(self.latest()["status"], AnalysisRun.STALE)
        self.assertNotIn("branches", self.latest())
