"""手动执行。只读本机公开原页，在临时测试库走完整维护及核验流程。"""
import hashlib
import json
import os
import re
from html import unescape
from pathlib import Path
from time import perf_counter
from unittest import skipUnless

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from apps.practice import legal_sources as legal
from apps.practice.models import LegalEdition
from scripts.ai7.prepare_public import SOURCES, locator
from tests.integration.test_ai7_legal import PATH, Setup


@skipUnless(os.environ.get("LAW_R6_PUBLIC") == "1", "须显式启用本机公开原页校对")
@override_settings(MODEL_BACKEND="off")
class PublicReview(Setup, TestCase):
    def test_source_pack_and_every_article(self):
        self.assertEqual((settings.APP_ENV, settings.DATABASES["default"]["NAME"]), ("test", "test_law_eval"))
        folder = Path("logs/ai/r6")
        previous = Path("logs/ai/reliability-01/public/sources.json")
        baseline = json.loads(previous.read_text(encoding="utf-8"))["sources"] if previous.exists() else None
        current = json.loads((folder / "public/sources.json").read_text(encoding="utf-8"))["sources"]
        raw = (folder / "public/test-pack.json").read_bytes()
        self.prepare()
        start = perf_counter()
        response = self.web.post(PATH, {"action": "submit", "pack": SimpleUploadedFile("full.json", raw)})
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(self.report()["legal"]["catalog"])
        self.edition = LegalEdition.objects.get(firm=self.admin.firm)
        self.action(self.edition)
        catalog = self.report()["legal"]["catalog"]
        self.assertEqual(len(catalog["choices"]), 1329)
        self.assertEqual(len(self.edition.entries), 1329)
        print("test database import, approval and catalog", len(raw), "bytes", round(perf_counter() - start, 3), "s")
        index = 0
        for key, (title, authority, version, effective, count) in SOURCES.items():
            page = (folder / f"{key}.html").read_bytes()
            digest = hashlib.sha256(page).hexdigest()
            source = current[key]
            self.assertEqual(source["sha256"], digest)
            if baseline is not None:
                self.assertTrue(source == baseline[key], f"相对上次采集有变化，须人工复核 {key}")
            # 独立于条号解析器，直接从原始 HTML 去标签、解实体并忽略排版空白，再按顺序查找整条。
            visible = re.sub(r"\s+", "", unescape(re.sub(r"<[^>]+>", "", page.decode("utf-8-sig"))))
            cursor = 0
            kind = "法律" if key == "233181" else "司法解释"
            for number in range(1, count + 1):
                place = locator(number)
                row = self.edition.entries[index]
                self.assertEqual(catalog["kinds"][index], [kind])
                self.assertEqual(catalog["choices"][index], ["中国大陆", title, place])
                self.assertEqual((row["version"], row["authority"], row["effective"], row["source"],
                                  row["test_source_sha256"]), (version, authority, effective, source["source"], digest))
                text = row["text"]
                self.assertTrue(text == source["articles"][place], f"导入后原文有差异 {key} {number}")
                normalized = re.sub(r"\s+", "", text)
                found = visible.find(normalized, cursor)
                self.assertGreaterEqual(found, 0, f"原页连续文字不符 {key} {number}")
                cursor = found + len(normalized)
                quote = text[:2000].strip()
                query = dict(edition=self.edition.pk, jurisdictions=["中国大陆"], identifier=title, locator=place,
                             version=version, start=effective, end=effective, quote=quote)
                legal.validate_query(query)
                result = legal.verify(self.edition, query)
                self.assertEqual(result["status"], "pending")
                self.assertFalse(result["checked_quote"])
                self.assertEqual(result["locations"], [dict(candidate=0, start=0, end=len(quote), repeated=False)])
                wrong = legal.verify(self.edition, dict(query, quote="错" + quote[1:]))
                self.assertFalse(wrong["locations"])
                self.assertTrue(any("未在相应原文" in s for s in wrong["concerns"]))
                if number in (1, count):
                    via_api = self.verify(**query)
                    self.assertTrue(via_api == result, f"案内回执与原文不一致 {key} {number}")
                index += 1
            print(key, kind, "ordered articles", count, "prior snapshot checked", bool(baseline), "sha256", digest)
        print("original quotes located", index, "altered quotes rejected", index, "pending", index,
              "elapsed", round(perf_counter() - start, 3), "s")
        self.action(self.edition, "retire")
        self.verify(409)
        self.assertIsNone(self.report()["legal"]["catalog"])
        print("withdrawal verified")
