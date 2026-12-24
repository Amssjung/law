from types import SimpleNamespace
from unittest import TestCase

from apps.practice import long_review, ranking, reading_rules


class SearchTests(TestCase):
    def test_duplicate_passages_preserve_locations_and_opposing_sentence(self):
        texts = ["林青已支付尾款。"] * 4 + ["林青尚未付款。", "林青山公司未付款。"]
        rows = list(ranking.windows([ranking.Source(i, 2, 3, "记录", t) for i, t in enumerate(texts)]))
        hits = ranking.rank("林青 付款", rows, "hybrid", None, 2)
        self.assertEqual({h["quote"] for h in hits}, {texts[0], texts[4]})
        main = next(h for h in hits if h["quote"] == texts[0])
        self.assertEqual([r["id"] for r in main["duplicates"]], [1, 2, 3])
        self.assertEqual(len(ranking.shortlist("林青 付款", rows, 8)), 3)

    def test_full_name_and_same_number_prefix_are_not_interchangeable(self):
        texts = ["青溪实业有限公司未支付货款。", "青溪设备有限公司已支付货款。", "青溪设备有限公司未支付货款。"]
        chunks = list(ranking.windows([ranking.Source(i, 1, i, "", t) for i, t in enumerate(texts)]))
        for mode in ("hybrid", "keyword"):
            hits = ranking.rank("青溪设备有限公司 货款", chunks, mode, None, 2)
            self.assertEqual({h["id"] for h in hits}, {1, 2})
        chunks = list(ranking.windows([ranking.Source(i, 1, i, "", "付款 K-" + n) for i, n in enumerate(["12", "1"])]))
        self.assertEqual(ranking.rank("K-1 付款", chunks, "hybrid", None, 2)[0]["id"], 1)

    def test_vector_budget_and_tail(self):
        texts = [f"第{i}项无关" for i in range(199)] + ["青溪仓库未收到货物。"]
        chunks = list(ranking.windows([ranking.Source(1, 1, i, "", t) for i, t in enumerate(texts)]))
        chosen = ranking.shortlist("青溪仓库收货", chunks, 128)
        self.assertEqual(len(set(chosen)), 128)
        self.assertIn(texts[-1], chosen)
        self.assertIn(texts[0], chosen)


class ReviewTests(TestCase):
    def test_offsets_are_lossless_and_never_split_a_long_sentence(self):
        text = "甲乙。\r\n第二句！“证据？”\n尾段"
        spans = list(long_review.split(text, lambda chunk: len(chunk) <= 8))
        self.assertGreater(len(spans), 1)
        self.assertEqual("".join(text[a:b] for a, b in spans), text)
        self.assertTrue(all(0 < b - a <= 8 for a, b in spans))
        with self.assertRaises(ValueError):
            list(long_review.split("甲。过长" + "乙" * 99, lambda chunk: len(chunk) <= 8))

    def test_prefer_paragraph_over_greedy_sentence_and_keep_conditions(self):
        text = "甲方签收。\n\n乙方通知。确认原件。"
        spans = list(long_review.split(text, lambda s: len(s) <= 12))
        self.assertEqual([text[a:b] for a, b in spans], ["甲方签收。\n\n", "乙方通知。确认原件。"])
        with self.assertRaises(ValueError):
            list(long_review.split("如果到货，\n才会付款。", lambda s: len(s) <= 7))

    def test_annotations_do_not_invent_fields_or_merge_opinions(self):
        page = SimpleNamespace(pk=9, material_id=5, page_number=2, text="序言。合同号 AB-2 预计支付100元。")
        span = [[9, 3, len(page.text)]]
        row = dict(material_id=5, page_number=2, support_quote=page.text[3:], candidate="拟付款")
        rows = long_review.annotate([row, row, dict(row, candidate="待查")], [page], span)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["source_offset"], 3)
        self.assertTrue(rows[0]["observed"]["uncertain"])
        self.assertEqual(rows[0]["observed"]["anchor"], "合同号：AB-2")
        page.text = "甲。甲。"
        with self.assertRaises(ValueError):
            long_review.annotate([dict(row, support_quote="甲。")], [page], [[9, 0, 4]])

    def test_opposite_actions_require_explicit_identity_and_same_batch(self):
        samples = ["订单号 AB-1 第二批已签收。", "订单号 AB-10 第二批未签收。", "订单号 AB-1 第三批未签收。",
                   "订单号 AB-1 第二批未交付。", "若订单号 AB-1 第二批未签收。", "订单号 AB-1 第二批尚未签收。"]
        rows = [dict(quote=t, **reading_rules.extract(t, ())) for t in samples]
        self.assertEqual(list(long_review.opposite_actions(rows[:-1])), [])
        self.assertEqual(list(long_review.opposite_actions(rows)), [("第二批", "签收", [0, 5])])
