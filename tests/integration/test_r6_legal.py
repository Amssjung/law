"""R6。用虚构资料核对容量、整库切换、审批和引文边界。"""
import json
from datetime import date
from types import SimpleNamespace

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings

from apps.accounts.roles import ADMIN
from apps.practice import draft_checks, legal_sources as legal
from apps.practice.models import LegalEdition
from tests.integration.test_ai7_legal import PATH, SAMPLE, Setup


def encoded(pack):
    return json.dumps(pack, ensure_ascii=False).encode()


def volume(count):
    pack = json.loads(SAMPLE)
    row = pack["entries"][1]
    pack["entries"] = [dict(row, locator=f"第{i}条", kind=legal.KINDS[i % len(legal.KINDS)])
                       for i in range(1, count + 1)]
    return pack


class FormatTests(SimpleTestCase):
    def test_exact_limits_and_category_whitelist(self):
        pack = volume(5000)
        raw = encoded(pack).ljust(8_000_000)
        self.assertEqual(len(legal.parse_pack(raw)["entries"]), 5000)
        for invalid in (raw + b" ", encoded(volume(5001))):
            with self.assertRaises(ValueError):
                legal.parse_pack(invalid)
        pack = volume(1)
        pack["entries"][0]["kind"] = "模型推断"
        with self.assertRaises(ValueError):
            legal.parse_pack(encoded(pack))

    def test_test_source_cannot_be_relabelled_or_promoted(self):
        pack = volume(1)
        pack["entries"][0].update(test_source_sha256="a" * 64, transition="")
        parsed = legal.parse_pack(encoded(pack))
        edition = SimpleNamespace(pk=1, **parsed)
        row = edition.entries[0]
        query = dict(edition=1, jurisdictions=["甲域"], identifier=row["identifier"], locator=row["locator"],
                     version=row["version"], quote="交付及验收记录", start="2025-01-01", end="2025-01-01")
        result = legal.verify(edition, query)
        self.assertTrue(result["locations"])
        self.assertFalse(result["checked_quote"])
        self.assertIsNone(draft_checks.check_citation(edition, query))
        pack["label"] = "改名"
        for env in ("test", "production"):
            with override_settings(APP_ENV=env), self.assertRaises(ValueError):
                legal.parse_pack(encoded(pack))
        with override_settings(APP_ENV="production"):
            self.assertFalse(legal.intact(edition))

    def test_same_identity_with_another_category_rejected(self):
        pack = volume(1)
        pack["entries"].append(dict(pack["entries"][0], kind="裁判"))
        with self.assertRaises(ValueError):
            legal.parse_pack(encoded(pack))

    def test_multiple_occurrences_need_more_context(self):
        row = dict(volume(1)["entries"][0], text="𠮷甲方。甲方。")
        edition = SimpleNamespace(pk=1, entries=[row], through=date(2026, 1, 1))
        query = dict(edition=1, jurisdictions=["甲域"], identifier=row["identifier"], locator=row["locator"],
                     version=row["version"], quote="甲方", start="2025-01-01", end="2025-01-01")
        result = legal.verify(edition, query)
        self.assertEqual(result["locations"], [dict(candidate=0, start=1, end=3, repeated=True)])
        self.assertEqual(result["status"], "pending")
        self.assertIsNone(draft_checks.check_citation(edition, query))
        self.assertTrue(legal.verify(edition, dict(query, quote="𠮷甲方"))["checked_quote"])


class LibraryTests(Setup, TestCase):
    def setUp(self):
        self.prepare()

    def upload(self, pack):
        response = self.web.post(PATH, {"action": "submit", "pack": SimpleUploadedFile("r6.json", encoded(pack))})
        self.assertEqual(response.status_code, 302)
        return LegalEdition.objects.get(label=pack["label"])

    def test_server_paging_category_filter_and_catalog_boundary(self):
        item = self.edition = self.upload(volume(5000))
        first = self.checker.get(PATH)
        self.assertEqual(len(first.context["page"]), 25)
        self.assertNotContains(first, "第5000条")
        self.assertContains(self.checker.get(PATH, {"page": 200}), "第5000条")
        filtered = self.checker.get(PATH, {"kind": "司法解释"})
        self.assertTrue(all(r["row"]["kind"] == "司法解释" for r in filtered.context["page"]))
        self.assertEqual(self.checker.get(PATH, {"edition": item.pk + 1}).status_code, 404)
        self.action(item)
        catalog = self.report()["legal"]["catalog"]
        self.assertEqual(len(catalog["choices"]), 5000)
        self.assertEqual(catalog["kinds"][-1], [legal.KINDS[5000 % len(legal.KINDS)]])
        self.assertTrue(self.verify(locator="第5000条", quote="交付及验收记录")["checked_quote"])

    def test_compare_changes_removal_and_reapproval(self):
        old = self.activate()
        pack = json.loads(SAMPLE)
        pack["label"] = "TEST-变更审批"
        pack["entries"].pop()
        pack["entries"][0]["text"] = "虚构订正记录"
        pack["entries"][1]["verified_on"] = "2026-06-30"
        pack["entries"].append(dict(pack["entries"][0], locator="第八条"))
        item = self.upload(pack)
        detail = self.checker.get(PATH, {"change": "修改"})
        self.assertEqual(detail.context["diff"]["counts"],
                         {"修改": 1, "保留": 2, "移除": 1, "新增": 1, "仅更新核验日": 1})
        for value in ("虚构订正记录", "修改前", "模拟旧版"):
            self.assertContains(detail, value)
        self.assertContains(self.checker.get(PATH, {"change": "移除"}), "模拟译文")
        self.action(item, replaces=old.pk, replaces_digest=old.digest, status=400)
        self.action(item, replaces=old.pk, replaces_digest="stale", changes_verified="yes", status=400)
        self.assertEqual(self.report()["legal"]["catalog"]["id"], old.pk)
        self.action(item, replaces=old.pk, replaces_digest=old.digest, changes_verified="yes")
        self.verify(409)
        self.assertEqual(self.report()["legal"]["catalog"]["id"], item.pk)
        self.assertContains(self.checker.get(PATH, {"edition": old.pk}), "模拟旧版")

    def test_backwards_coverage_needs_confirmation(self):
        old = self.activate()
        pack = dict(json.loads(SAMPLE), label="TEST-较早覆盖日期", through="2026-05-01")
        item = self.upload(pack)
        self.assertContains(self.checker.get(PATH), "早于当前启用版")
        self.action(item, replaces=old.pk, replaces_digest=old.digest, status=400)
        self.assertEqual(self.report()["legal"]["catalog"]["id"], old.pk)

    def test_submitter_loses_role_before_approval(self):
        item = self.submit()
        self.admin.groups.remove(self.admin.groups.get(name=ADMIN))
        self.action(item, status=400)
        self.assertIsNone(self.report()["legal"]["catalog"])

    def test_damaged_old_edition_refuses_replacement_and_can_be_retired(self):
        old = self.activate()
        item = self.submit("TEST-替换")
        LegalEdition.objects.filter(pk=old.pk).update(entries=[{}])
        self.assertContains(self.checker.get(PATH), "批次校验未通过")
        self.action(item, replaces=old.pk, replaces_digest=old.digest, changes_verified="yes", status=400)
        self.assertIsNone(self.report()["legal"]["catalog"])
        self.action(old, "retire")
        self.assertEqual(old.status, LegalEdition.RETIRED)
