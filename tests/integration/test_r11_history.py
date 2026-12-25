"""R11 无需网络或公开网页即可复跑的版本边界与离线解析测试。"""
import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase

from apps.practice import draft_checks, legal_sources as legal
from scripts.r11 import prepare
from tests.integration.test_ai7_legal import SAMPLE, Setup


class ImportTests(SimpleTestCase):
    def test_incomplete_duplicated_or_active_content_is_rejected(self):
        body = '<div class="txt_txt"><p>第一条甲。</p>附段。<br>第二条乙。</div>'
        self.assertEqual(prepare.numbered(prepare.Body().lines(body), 2),
                         {"第一条": "第一条甲。\n附段。", "第二条": "第二条乙。"})
        for raw in ("", body + body, body[:-6], body.replace("附段。", "<script>test</script>"),
                    body.replace("附段。", "<img>")):
            with self.assertRaises(ValueError):
                prepare.Body().lines(raw)
        for lines in (["第一条甲。"], ["第一条甲。", "第三条乙。"], ["第一条甲。", "第一条乙。"],
                      ["第一条甲。", "第二条"], ["第一条甲。", "二、标题", "漏段。", "第二条乙。"]):
            with self.assertRaises(ValueError):
                prepare.numbered(lines, 2)

    def test_subheading_and_substantive_item_are_distinct(self):
        sections = ["第一条甲。", "（一）登记在第三方名下。", "（二）不动产抵押", "第二条乙。"]
        self.assertEqual(prepare.numbered(sections, 2, "security")["第一条"], "第一条甲。\n（一）登记在第三方名下。")
        with self.assertRaises(ValueError):
            prepare.numbered(["第一条甲。", "第五十二条以及本规定第十四条。", "第二条乙。"], 2, "loan08")

    def test_original_page_required_and_digest_checked_before_parsing(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with self.assertRaisesRegex(ValueError, "缺页"):
                prepare.load_pages(folder)
            (folder / (next(iter(prepare.PAGES)) + ".html")).write_text("入口已迁移", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "原页变化"):
                prepare.load_pages(folder)

    def test_expired_metadata_cannot_authorize_citations(self):
        rows = json.loads(SAMPLE)["entries"]
        same = [dict(rows[0], language="甲文", translation=True), rows[1], rows[0], *rows[2:]]
        edition = SimpleNamespace(pk=3, through=date(2026, 1, 1), entries=same)
        query = dict(edition=3, start="2025-01-01", end="2025-01-01", jurisdictions=["甲域"],
                     identifier="模拟交付规则", locator="第七条", quote="纸质签收单", version="旧版")
        result = legal.verify(edition, query)
        self.assertEqual([r["coverage"] for r in result["history"]], ["earlier", "full"])
        self.assertEqual([r["version"] for r in result["candidates"]], ["新版"])
        self.assertEqual(result["locations"], [])
        self.assertIsNone(draft_checks.check_citation(edition, query))
        self.assertTrue(all(set(row) == {"jurisdiction", "version", "language", "effective", "expires", "coverage"}
                            for row in result["history"]))
        self.assertFalse(legal.verify(edition, dict(query, locator="第九条"))["history"])

    def test_gap_and_expiry_do_not_restore_old_version(self):
        old, new = json.loads(SAMPLE)["entries"][:2]
        new["effective"] = "2025-02-01"
        edition = SimpleNamespace(pk=3, through=date(2026, 1, 1), entries=[new, old])
        result = legal.verify(edition, dict(start="2025-01-01", end="2025-01-31", jurisdictions=["甲域"],
                              identifier="模拟交付规则", locator="第七条", quote="纸质签收单", version=""))
        self.assertEqual([v["coverage"] for v in result["history"]], ["earlier", "later"])
        self.assertEqual((result["candidates"], result["locations"], result["status"]), ([], [], "pending"))


class HistoryTests(Setup, TestCase):
    def test_old_version_does_not_expand_case_access(self):
        self.prepare()
        self.activate()
        before = self.verify(start="2024-12-31", end="2024-12-31", quote="纸质签收单")
        self.assertTrue(before["checked_quote"])
        self.assertEqual([r["coverage"] for r in before["history"]], ["full", "later"])
        cross = self.verify(start="2024-12-31", end="2025-01-01", quote="纸质签收单", version="旧版")
        self.assertEqual([r["coverage"] for r in cross["history"]], ["partial", "partial"])
        self.assertEqual(cross["status"], "pending")
        self.assertFalse(cross["checked_quote"])
        self.assertEqual(self.verify(jurisdictions=["丙域"])["history"], [])
        self.action(self.edition, "retire")
        self.verify(409)
