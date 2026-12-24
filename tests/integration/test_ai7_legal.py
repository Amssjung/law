"""V08。全程使用虚构资料，覆盖维护、三层报告和恢复。"""
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings

from apps.accounts.models import AuditEvent, Device, User
from apps.accounts.roles import ADMIN, REVIEWER
from apps.core.backup import create_backup
from apps.practice import legal_sources, reading_rules
from apps.practice.models import EvidenceLink, Issue, LegalEdition, MaterialRecord
from tests.integration.test_m7_ops import isolated_restore, material_host

SAMPLE = (Path(__file__).resolve().parents[2] / "scripts/ai7/sample.json").read_bytes()
PATH = "/manage/legal/"


class Setup:
    def prepare(self):
        self.host = material_host(self)
        self.mid, self.headers = self.host.filed_matter()
        self.path = f"/api/v1/matters/{self.mid}/volume-review/"
        self.admin = User.objects.get(username="demo-admin")
        self.reviewer = User.objects.get(username="demo-reviewer")
        self.web = Client()
        self.web.force_login(self.admin)
        self.checker = Client()
        self.checker.force_login(self.reviewer)

    def submit(self, label=None):
        pack = json.loads(SAMPLE)
        if label:
            pack["label"] = label
        result = self.web.post(PATH, {"action": "submit", "pack": SimpleUploadedFile(
            "test.json", json.dumps(pack).encode())})
        self.assertEqual(result.status_code, 302)
        return LegalEdition.objects.get(firm=self.admin.firm, label=pack["label"])

    def action(self, item, action="approve", replaces=0, client=None, status=302, **extra):
        body = dict(edition=item.pk, digest=item.digest, status=item.status, action=action,
                    replaces=str(replaces), verified="yes")
        response = (client or self.checker).post(PATH, {**body, **extra})
        self.assertEqual(response.status_code, status)
        item.refresh_from_db()

    def activate(self):
        self.edition = self.submit()
        self.action(self.edition)
        return self.edition

    def report(self):
        result = self.client.get(self.path, **self.headers)
        self.assertEqual(result.status_code, 200)
        return result.json()

    def verify(self, status=200, **extra):
        data = dict(edition=self.edition.pk, jurisdictions=["甲域"], start="2025-01-01", end="2025-01-01",
                    identifier="模拟交付规则", locator="第七条", version="", quote="")
        result = self.client.post(self.path, {**data, **extra}, content_type="application/json", **self.headers)
        self.assertEqual(result.status_code, status, result.content[:200])
        self.assertEqual(result["Cache-Control"], "no-store")
        if status != 200:
            self.assertEqual(set(result.json()), {"detail"})
            return
        return result.json()["legal"]["verification"]


class LegalTests(Setup, TestCase):
    def setUp(self):
        self.prepare()

    def test_maintenance_separation_and_withdrawal(self):
        self.assertIsNone(self.report()["legal"]["catalog"])
        item = self.edition = self.submit()
        self.assertContains(self.checker.get(PATH), "模拟旧版")
        self.verify(409)
        self.action(item, client=self.web, status=400)
        self.admin.groups.add(Group.objects.get(name=REVIEWER))
        self.action(item, client=self.web, status=400)
        self.action(item, status=400, verified="no")
        self.action(item, status=400, digest="changed")
        self.action(item)
        self.assertEqual(self.report()["legal"]["catalog"]["id"], item.pk)
        self.action(item, "retire")
        self.verify(409)
        self.assertIsNone(self.report()["legal"]["catalog"])
        self.action(item, status=400)
        self.assertEqual(AuditEvent.objects.filter(target_type="legal_edition").count(), 3)

    def test_prior_version_stale_approval_and_tamper(self):
        first = self.activate()
        second = self.submit("TEST-new")
        self.action(second, status=400)
        self.action(second, replaces=first.pk, replaces_digest=first.digest)
        self.verify(409)
        self.edition = second
        self.assertEqual(self.verify()["status"], "matched")
        LegalEdition.objects.filter(pk=second.pk).update(entries=[])
        self.verify(409)
        self.assertIsNone(self.report()["legal"]["catalog"])

    def test_version_boundary_quote_and_period(self):
        self.activate()
        old = self.verify(start="2024-12-31", end="2024-12-31", quote="纸质签收单")
        self.assertTrue(old["checked_quote"])
        self.assertEqual(old["candidates"][0]["version"], "旧版")
        new = self.verify(quote="交付及验收记录")
        self.assertTrue(new["checked_quote"])
        self.assertEqual(new["candidates"][0]["version"], "新版")
        self.assertFalse(self.verify()["checked_quote"])
        cross = self.verify(start="2024-12-31")
        self.assertEqual(cross["status"], "pending")
        self.assertEqual(len(cross["candidates"]), 2)
        for payload in (dict(quote="纸质签收单"), dict(quote="交付与验收记录"), dict(version="旧版"),
                        dict(end="2026-07-01"), dict(start="2018-01-01", end="2019-01-01"),
                        dict(locator="第九十九条"), dict(identifier="不存在")):
            result = self.verify(**payload)
            self.assertEqual(result["status"], "pending")
            self.assertFalse(result["checked_quote"])
            self.assertTrue(result["concerns"])

    def test_regions_transition_translation_and_overlap(self):
        self.activate()
        cross = self.verify(jurisdictions=["甲域", "乙域"])
        self.assertEqual(cross["status"], "pending")
        self.assertEqual(len(cross["candidates"]), 2)
        for identifier in ("模拟过渡规则", "模拟译文"):
            self.assertEqual(self.verify(identifier=identifier)["status"], "pending")
        self.assertEqual(self.verify(jurisdictions=["丙域"])["candidates"], [])
        self.edition.entries[0]["expires"] = None
        self.assertEqual(legal_sources.verify(self.edition, dict(start="2025-01-01", end="2025-01-01",
            jurisdictions=["甲域"], identifier="模拟交付规则", locator="第七条", quote="", version=""))["status"], "pending")

    def test_malformed_request_never_defaults_to_today(self):
        self.activate()
        for params in (dict(start=""), dict(start="2026-02-30"), dict(end="2024-12-01"), dict(edition=True),
                       dict(jurisdictions=[]), dict(jurisdictions=[{}]), dict(quote=None), dict(extra=True)):
            self.verify(400, **params)

    def test_evidence_current_pages_only(self):
        self.activate()
        issue = Issue.objects.create(matter_id=self.mid, title="是否履行交付")
        for i in range(2):
            result = self.host.upload(self.headers, self.mid, f"{i}.txt", f"签收日期为2025年1月{i+1}日。".encode(), f"ai7-import-{i}")
            call_command("run_worker", "--once")
            doc = MaterialRecord.objects.get(pk=result.json()["id"])
            EvidenceLink.objects.create(issue=issue, material=doc, page_number=1, supports=not i,
                                        support_scope="delivery", limitation=f"范围{i}")
        report = self.report()
        self.assertEqual(report["scanned"], 2)
        self.assertTrue(report["timeline"])
        self.assertEqual([r["supports"] for r in report["legal"]["issues"][0]["evidence"]], [True, False])
        doc.state = MaterialRecord.REVOKED
        doc.save()
        self.assertNotIn("范围1", str(self.report()))
        self.assertNotContains(self.checker.get(PATH), "是否履行交付")

    def test_other_firm_and_no_case_permission(self):
        self.activate()
        stranger = User.objects.get(username="demo-isolated-lawyer")
        site = Client()
        site.force_login(stranger)
        self.assertEqual(site.get(PATH).status_code, 403)
        stranger.groups.add(Group.objects.get(name=ADMIN))
        self.assertNotContains(site.get(PATH), "模拟交付规则")
        self.action(self.edition, "retire", client=site, status=400)
        for name in ("demo-admin", "demo-reviewer", "demo-isolated-lawyer"):
            self.headers = self.host.auth(name)
            self.verify(404)

    def test_change_while_reading(self):
        self.activate()
        scan = reading_rules.scan

        def retire(*args):
            self.action(self.edition, "retire")
            return scan(*args)

        with patch.object(reading_rules, "scan", side_effect=retire):
            self.verify(409)
        self.activate_second()
        with patch.object(reading_rules, "scan", side_effect=lambda *args: self.disable(scan, *args)):
            self.verify(404)

    def activate_second(self):
        self.edition = self.submit("TEST-replacement")
        self.action(self.edition)

    def disable(self, scan, *args):
        Device.objects.filter(user__username="demo-assistant").update(enabled=False)
        return scan(*args)


class RestoreTest(Setup, TransactionTestCase):
    def test_restore_keeps_library_isolated_until_review(self):
        self.prepare()
        self.activate()
        with tempfile.TemporaryDirectory() as root, override_settings(BACKUP_ROOT=root):
            backup = create_backup("ai7")
            with isolated_restore(backup) as (db, _):
                self.headers = self.host.auth("demo-assistant")
                self.verify(503)
                call_command("confirm_retrieval_review", reviewed_database=db.settings_dict["NAME"])
                self.assertEqual(self.verify()["status"], "matched")


class PackTests(SimpleTestCase):
    def test_bad_pack_and_duplicate_keys(self):
        for edit in (dict(expires="2019-01-01"), dict(transition=None), dict(verified_on="2025-01-01"),
                     dict(text=" "), dict(translation=1), dict(locator=""), dict(verified_on="2100-01-01")):
            pack = json.loads(SAMPLE)
            pack["entries"][0].update(edit)
            with self.assertRaises(ValueError):
                legal_sources.parse_pack(json.dumps(pack).encode())
        pack = json.loads(SAMPLE)
        pack["entries"].append(pack["entries"][0])
        for raw in (json.dumps(pack).encode(), b'{"label":"A","label":"B"}', b'[]', b" " * 1000001):
            with self.assertRaises(ValueError):
                legal_sources.parse_pack(raw)

    @override_settings(APP_ENV="production")
    def test_test_data_is_not_for_production(self):
        with self.assertRaises(ValueError):
            legal_sources.parse_pack(SAMPLE)
