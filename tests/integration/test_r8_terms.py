"""用虚构交易验证文书、庭审、表格的金额与归属边界。"""
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from apps.practice import draft_checks, hearing_search, parse, payment_terms
from apps.practice.amount_mentions import amounts
from apps.practice.models import DecisionRecord, MaterialPage
from tests.integration.test_ai11_documents import Work
from tests.integration.test_m7_ops import material_host


def errors(instruction, text):
    decision = SimpleNamespace(status=DecisionRecord.APPROVED, approved_body=text,
                               client_instruction=instruction, lawyer_opinion="")
    return draft_checks.inspect_terms(decision, text, None)[0]


class TermsTests(SimpleTestCase):
    def test_payer_receiver_and_allocations(self):
        for instruction, text in (
            ("甲方向乙方支付100元", "乙方向甲方支付100元"),
            ("甲公司向乙公司支付十万元", "甲公司向丙公司支付100000元"),
            ("甲方支付100元，乙方支付200元", "甲方支付200元，乙方支付100元"),
            ("甲方支付给乙方100元", "甲方支付给丙方100元"),
            ("甲方支付100元给乙方", "甲方支付100元给丙方"),
            ("甲方支付100元", "支付100元"),
            ("支付本金100元及利息20元", "支付本金20元及利息100元"),
            ("退还100元", "支付100元"),
            ("支付不超过100元", "支付不少于100元"),
            ("支付100元以内", "支付100元"),
            ("收到发票后支付100元", "支付100元"),
            ("甲方无需支付100元", "甲方支付100元"),
            ("尚未支付100元", "已支付100元"),
            ("甲方于2026年1月1日前支付500元", "乙方于2026年1月1日前支付500元"),
            ("甲方于2026年1月1日前支付500元", "甲方于2026年2月1日前支付500元"),
            ("乙方收到甲方支付的100元", "丙方收到甲方支付的100元"),
            ("张三向李四支付100元", "王五向李四支付100元"),
            ("支付100元作为本金", "支付100元作为利息"),
        ):
            with self.subTest(instruction=instruction, text=text):
                self.assertTrue(errors(instruction, text))

    def test_equivalent_terms_and_reordered_whole_obligations(self):
        for instruction, text in (
            ("书面确认甲方向乙方支付壹万元整", "甲方向乙方支付10,000元"),
            ("甲方支付100元，乙方支付200元", "乙方支付200元；甲方支付100元。"),
            ("支付本金100元，利息20元", "利息20元，本金100元"),
            ("支付最多一百元", "支付不超过100元"),
            ("支付壹仟零贰拾元叁角伍分", "支付1020.35元"),
            ("分十二期支付三万五千元", "分12期支付35,000元"),
        ):
            with self.subTest(instruction=instruction):
                self.assertFalse(errors(instruction, text))

    def test_missing_or_conflicting_amount_is_never_silently_dropped(self):
        for extra in ("￥200", "$200", "€200", "人民币贰佰圆整", "二百元", "USD 200元", "壹万贰元", "1,23元"):
            with self.subTest(extra=extra):
                self.assertTrue(errors("付款不超过100元", "付款不超过100元，另付违约金" + extra))
        for text in ("支付¥100", "支付$200", "支付人民币100美元", "支付1.123元", "支付壹万贰元"):
            with self.subTest(text=text):
                self.assertTrue(errors(text, text))

    def test_chinese_amounts_scales_fractions_and_symbols(self):
        for text, value, code in (
            ("人民币壹亿零叁万零伍元整", "100030005", "CNY"),
            ("2千元", "2000", "CNY"), ("十万元", "100000", "CNY"), ("二十万零三元零五分", "200003.05", "CNY"),
            ("叁佰圆伍角", "300.5", "CNY"), ("二点五万元", "25000", "CNY"),
            ("€１５０", "150", "EUR"), ("US$10", "10", "USD"), ("HK$30", "30", "HKD"),
            ("人民币￥200", "200", "CNY"), ("-50元", "-50", "CNY"),
        ):
            with self.subTest(text=text):
                self.assertEqual(amounts(text), [(Decimal(value), code)])
        self.assertEqual(amounts("第十二期，编号 KP-108，第十六条，2026年12月24日"), [])

    def test_authority_conditions_do_not_become_unconditional(self):
        for instruction in ("仅授权协商，不得代为签署", "未经书面确认不得签署", "须经客户另行同意方可签约",
                            "仅允许谈判", "无权代表客户签字"):
            with self.subTest(instruction=instruction):
                self.assertTrue(errors(instruction, "分期支付100元"))

    def test_limits_are_not_reversed_or_shared_across_payments(self):
        for scope, text, blocked in (
            ("付款上限100元", "支付100元", False),
            ("付款上限100元", "支付80元", False),
            ("付款上限100元", "支付-80元", True),
            ("付款下限100元", "支付80元", True),
            ("付款上限100元", "支付70元，另付40元", True),
            ("仅限向乙方支付100元", "甲方向乙方支付100元", False),
            ("仅限向乙方支付100元", "甲方向丙方支付100元", True),
            ("仅限与乙公司签约", "甲方支付100元", False),
            ("付款上限100", "支付120元", True),
        ):
            with self.subTest(scope=scope, text=text):
                self.assertEqual(payment_terms.outside_scope(scope, text, "乙公司"), blocked)

    def test_units_are_column_scoped(self):
        for source in ("金额 | 说明\n100 | 核心元素", "金额 | 备注\n100 | 单元格",
                       "金额 | 说明\n100 | USD", "金额（元） | 单价\n10 | 100",
                       "金额（元） | 说明\n10美元 | 货款", "金额 | 说明\n10元 | 甲\n20 | 乙"):
            with self.subTest(source=source):
                page, = parse.extract_pages(source.encode(), "text/plain")
                self.assertEqual((page.status, page.inspection["reason"]), (MaterialPage.NEEDS_CHECK, "unit"))
        for source in ("金额（人民币万元） | 说明\n100 | 货款", "金额（万元） | 备注\n10 | 核心元素",
                       "交易金额（万元） | 项目\n100 | 货款", "Amount USD | Item\n520 | A", "金额 | 项目\n100元 | 一\n120元 | 二"):
            with self.subTest(source=source):
                page, = parse.extract_pages(source.encode(), "text/plain")
                self.assertEqual(page.status, MaterialPage.EXTRACTED)

    def test_hearing_keeps_multiplicity_and_original_quote(self):
        page = dict(material_id=1, version=1, page_number=1, name="虚构", locator="1",
                    text="KP-108 已付款10元，另有10元手续费。")
        self.assertFalse(hearing_search.matches("KP-108 付款10元", [page]))
        page["text"] = "KP-108 已付款壹万元整。"
        hit, = hearing_search.matches("KP-108 付款10000元", [page])
        self.assertEqual(hit["quote"], page["text"])


class ReviewTests(Work, TestCase):
    def setUp(self):
        self.host = material_host(self)
        self.mid, self.headers = self.host.filed_matter()
        self.base = f"matters/{self.mid}"

    def test_inverted_transfer_blocks_internal_review_and_draft(self):
        row = self.start("乙方向甲方支付100元", instruction="甲方向乙方支付100元")
        self.assertIn("付款", str(row["errors"]))
        self.assertEqual(row["paragraphs"], [])
        saved = self.act(row)
        self.assertEqual(saved["status"], "blocked")
        self.assertFalse(self.read(headers=self.lawyer)["can_review"])
        self.post(self.route + "/draft", 409)

    def test_signing_scope_cannot_ignore_named_recipient_or_limit(self):
        for scope in ("仅限与虚构丙公司签约", "仅限向丙方支付100元", "付款上限90元", "须经客户另行同意方可签约"):
            with self.subTest(scope=scope):
                self.start("甲方向乙方支付100元")
                payload = dict(record_version=self.plan["record_version"], signing_voucher=f"虚构凭证{self.plan['id']}",
                               authorizer="虚构委托人", scope=scope, review_status="granted",
                               valid_until=str(timezone.localdate() + timedelta(days=3)))
                response = self.client.post("/api/v1/" + self.route + "/authorize/", payload,
                                            content_type="application/json", **self.lawyer)
                self.assertEqual(response.status_code, 200, response.content[:160])
                row = self.act(self.read(), purpose="sign")
                self.assertEqual(row["status"], "blocked")
                self.assertIn("授权", str(row["rejected"]))
