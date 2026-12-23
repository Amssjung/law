"""纯离线的对照试验及法源解析边界。"""
from unittest import TestCase
from unittest.mock import patch

from scripts.ai7.prepare_public import extract, locator, split_articles
from scripts.ai14.prompt_trial import assemble, trial


class ReliabilityTests(TestCase):
    def test_locator_and_sections(self):
        self.assertEqual([locator(i) for i in (10, 11, 101, 110, 1001, 1011, 1260)],
                         ["第十条", "第十一条", "第一百零一条", "第一百一十条", "第一千零一条",
                          "第一千零一十一条", "第一千二百六十条"])
        rows = split_articles(["目录", "第一条　甲。", "（一）乙。", "第二分编　分编名",
                               "第三章　标题", "第二条 丙。", "相关链接", "其他"], 2)
        self.assertEqual(rows, {"第一条": "第一条　甲。\n（一）乙。", "第二条": "第二条 丙。"})

    def test_incomplete_or_repeated(self):
        for lines in (["第一条 一。"], ["第一条 一。", "第三条 三。"], ["第一条 一。", "第一条 二。"]):
            with self.assertRaises(ValueError):
                split_articles(lines, 2)
        with self.assertRaises(ValueError):
            extract("233181", b"<div>unexpected</div>")

    def test_source_identity_and_date(self):
        body = '<div id="zoom">演练标题 2020年5月28日<p>第一条 文字。</p><p>第二条 自2021年1月1日起施行。</p></div>'
        with patch.dict("scripts.ai7.prepare_public.SOURCES",
                        {"233181": ("演练标题", "演练", "版本", "2021-01-01", 2)}):
            self.assertEqual(len(extract("233181", body.encode())["articles"]), 2)
            for changed in (body * 2, body.replace("2021", "2022"), body.replace("标题", "错题")):
                with self.assertRaises(ValueError):
                    extract("233181", changed.encode())

    def test_assemble(self):
        pages = {"A": "甲。", "B": "乙。"}
        for a, b, label, refs in (("支持", "反驳", "冲突", "AB"), ("不足", "反驳", "反驳", "B"),
                                  ("支持", "不足", "支持", "A"), ("不足", "不足", "不足", "")):
            self.assertEqual(assemble({"A": a, "B": b}, pages), dict(valid=True, refs=refs, label=label))
        for invalid in ({"A": "支持"}, {"A": "支持", "B": "支持"}, {"A": "未知", "B": "不足"}):
            with self.assertRaises(ValueError):
                assemble(invalid, pages)

    @patch("scripts.ai14.prompt_trial.generate", side_effect=OSError)
    def test_transport_failure_counted(self, generate):
        for mode in ("prompt", "relations"):
            self.assertEqual(trial(mode, ("类别", "命题", "材料")), dict(error="OSError", valid=False))
