"""在临时库逐版检查原页、候选、审批、历史范围和文书拒用。"""
import json
import os
import re
from datetime import date, timedelta
from html import unescape
from pathlib import Path
from unittest import skipUnless

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from apps.practice import draft_checks, legal_sources as legal
from apps.practice.models import LegalEdition
from scripts.ai7.prepare_public import locator
from scripts.r11.catalog import CHANGES, CONTRACT, LOAN, SALE, VERSIONS
from scripts.r11.prepare import PAGES, build, compact
from scripts.r11.reading import reading_copy
from tests.integration.test_ai7_legal import PATH, Setup

ROOT = Path("logs/ai/r11")


@skipUnless(os.environ.get("LAW_R11_PUBLIC") == "1", "仅在本机准备好固定原页后运行")
@override_settings(MODEL_BACKEND="off")
class OfficialReview(Setup, TestCase):
    def test_public_snapshot(self):
        self.assertEqual((settings.APP_ENV, settings.DATABASES["default"]["NAME"]), ("test", "test_law_eval"))
        raw = (ROOT / "review/test-pack.json").read_bytes()
        pack = json.loads(raw)
        changes = json.loads((ROOT / "review/changes.json").read_text(encoding="utf-8"))
        # 从已固定的页面重建，不能只看随包附带的来源字段。
        rebuilt = build(ROOT / "raw", date.fromisoformat(pack["through"]))
        self.assertTrue(rebuilt == (pack, changes), "测试包或变更表与原页不符")
        self.assertTrue(reading_copy(pack, changes) == (ROOT / "review/reading.html").read_text(encoding="utf-8"))
        self.assertEqual(len(pack["entries"]), 2149)
        self.assertEqual(len(changes), 111)
        with override_settings(APP_ENV="production"), self.assertRaises(ValueError):
            legal.parse_pack(raw)
        self.prepare()
        response = self.web.post(PATH, {"action": "submit", "pack": SimpleUploadedFile("r11.json", raw)})
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(self.report()["legal"]["catalog"])
        self.edition = LegalEdition.objects.get(firm=self.admin.firm)
        self.action(self.edition, client=self.web, status=400)
        self.action(self.edition)
        self.assertTrue(self.edition.entries == pack["entries"], "回读不一致")
        catalog = self.report()["legal"]["catalog"]
        choices = {(item["jurisdiction"], item["identifier"], item["locator"]) for item in pack["entries"]}
        self.assertEqual(len(catalog["choices"]), len(choices))
        self.assertTrue(set(map(tuple, catalog["choices"])) == choices)
        print("approved in isolated test only", len(choices), "distinct catalog locations")
        index = 0
        for spec in VERSIONS:
            html = (ROOT / "raw" / f"{spec.page}.html").read_text(encoding="utf-8-sig")
            plain = compact(unescape(re.sub(r"<[^>]+>", "", html)))
            cursor = 0
            if spec.annex:
                cursor = plain.index("二十七件民事类司法解释修改后全文")
                cursor = plain.index(spec.title + "（", cursor)
            if spec.key == "loan08":
                cursor = plain.index("该修正自2020年8月20日起施行")
            for i in range(1, spec.count + 1):
                row = self.edition.entries[index]
                index += 1
                place = ("一、", "二、", "三、")[i - 1] if spec.key == "reply" else locator(i)
                self.assertEqual((row["identifier"], row["locator"], row["version"], row["effective"], row["expires"]),
                                 (spec.title, place, spec.version, spec.effective, spec.expires))
                self.assertEqual(row["test_source_sha256"], PAGES[spec.page]["sha256"])
                self.assertEqual(row["source"], PAGES[spec.page]["url"])
                text = compact(row["text"])
                self.assertTrue(text.startswith(place))
                hit = plain.find(text, cursor)
                self.assertGreaterEqual(hit, 0, f"原页次序或原文不符 {spec.key} {place}")
                if i > 1:
                    gap = plain[cursor:hit]
                    self.assertFalse(re.search(r"[。；！？]|第[零一二三四五六七八九十百千]+条", gap),
                                     f"相邻条文间存在疑似遗漏的正文 {spec.key} {place}")
                cursor = hit + len(text)
                query = dict(edition=self.edition.pk, jurisdictions=["中国大陆"], identifier=spec.title, locator=place,
                             start=spec.effective, end=spec.effective, version=spec.version, quote=row["text"][:2000].strip())
                legal.validate_query(query)
                result = legal.verify(self.edition, query)
                self.assertEqual(result["status"], "pending")
                self.assertFalse(result["checked_quote"])
                self.assertTrue(result["candidates"] == [row])
                self.assertEqual(result["locations"],
                                 [dict(candidate=0, start=0, end=len(query["quote"]), repeated=False)])
                self.assertIsNone(draft_checks.check_citation(self.edition, query))
                wrong = legal.verify(self.edition, dict(query, quote="错" + query["quote"][1:]))
                self.assertFalse(wrong["locations"])
                if i in (1, spec.count):
                    self.assertTrue(self.verify(**query) == result, "接口与离线复算不符")
                if spec.expires:
                    last = (date.fromisoformat(spec.expires) - timedelta(days=1)).isoformat()
                    self.assertTrue(legal.verify(self.edition, dict(query, start=last, end=last))["locations"])
                    expired = legal.verify(self.edition, dict(query, start=spec.expires, end=spec.expires))
                    self.assertFalse(expired["locations"])
                    self.assertFalse(any(c["version"] == spec.version for c in expired["candidates"]))
            print(spec.key, spec.count, "ordered rows and quotes checked")
        self.assertEqual(index, len(pack["entries"]))
        self.assertEqual(sum(c["change"] == "删除" for c in changes), 15)
        for a, b, deleted, _ in CHANGES:
            rows = [r for r in changes if r["before"] == a and r["after"] == b]
            self.assertEqual({r["old"] for r in rows if not r["new"]}, {locator(n) for n in deleted})
            self.assertEqual([r["new"] for r in rows if r["new"]],
                             [locator(i + 1) for i in range(len(rows) - len(deleted))])
        self.assertTrue(any(c["before"] == "sale12" and c["old"] == "第二十四条" and c["new"] == "第十八条"
                            for c in changes))
        self.assertTrue(any(c["before"] == "loan08" and c["old"] == "第三十二条" and c["new"] == "第三十一条"
                            for c in changes))
        options = dict(jurisdictions=["中国大陆"], start="2020-08-19", end="2021-01-01")
        cross = self.verify(identifier=LOAN, locator="第十三条", **options)
        self.assertEqual([h["coverage"] for h in cross["history"]], ["partial", "partial", "partial"])
        self.assertEqual(len(cross["candidates"]), 3)
        self.assertIn("第五十二条以及本规定第十四条", cross["candidates"][1]["text"])
        self.assertTrue(any("跨版" in s for s in cross["concerns"]))
        self.assertEqual(len(self.verify(identifier=SALE, locator="第一条", **options)["history"]), 2)
        old = self.verify(identifier=CONTRACT, locator="第一条", jurisdictions=["中国大陆"],
                          start="2021-01-01", end="2021-01-01")
        self.assertEqual((old["candidates"], old["history"][0]["coverage"]), ([], "earlier"))
        print("quotes", index, "altered rejected", index, "drafts blocked", index, "changes", len(changes))
        self.action(self.edition, "retire")
        self.verify(409)
        self.assertIsNone(self.report()["legal"]["catalog"])
        print("withdrawal verified")
