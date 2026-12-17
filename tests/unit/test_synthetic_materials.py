import json
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "fixtures" / "synthetic"
EXPECTED = ROOT / "tests" / "expected" / "synthetic_v1.json"
FORBIDDEN = (
    "700,000",
    "700000",
    "70万",
    "七十万",
    "不能直接冲减",
    "核对应收",
    "回应要点",
    "不能表述为",
    "不能仅凭",
    "自认",
    "建议回应",
    "两种口径",
)
EVIDENCE_LOCATORS = ("证据 7 第 2 页", "证据 4 第 3 页")


class SyntheticMaterialTests(SimpleTestCase):
    def test_source_files_do_not_contain_expected_answers(self):
        offenders = []
        for path in sorted(FIXTURES.glob("*.txt")):
            text = path.read_text(encoding="utf-8")
            found = [phrase for phrase in FORBIDDEN if phrase in text]
            if found:
                offenders.append(f"{path.name}: {', '.join(found)}")
        self.assertEqual(offenders, [])

    def test_evidence_labels_stay_on_the_documents(self):
        expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
        receipt = (FIXTURES / "delivery-receipt.txt").read_text(encoding="utf-8")
        email = (FIXTURES / "email-damage.txt").read_text(encoding="utf-8")
        hearing = (FIXTURES / "hearing-a.txt").read_text(encoding="utf-8")
        statement = (FIXTURES / "bank-statement.txt").read_text(encoding="utf-8")
        bank = expected["bank_statement"]
        self.assertIn("证据 4", receipt)
        self.assertIn("第 3 页", receipt)
        self.assertIn("证据 7", email)
        self.assertIn("第 2 页", email)
        self.assertIn(expected["evidence"]["7"]["quote"], email)
        self.assertNotIn("DEMO-2026-001", email)
        self.assertEqual(expected["hearing"]["a"]["locate"], list(EVIDENCE_LOCATORS))
        self.assertIn(expected["hearing"]["a"]["utterance"], hearing)
        for locator in EVIDENCE_LOCATORS:
            self.assertNotIn(locator, hearing)
        self.assertNotIn("对照", hearing)
        self.assertIn(expected["hearing"]["b"]["utterance"], (FIXTURES / "hearing-b.txt").read_text(encoding="utf-8"))
        self.assertIn("对方还欠我八十万", (FIXTURES / "client-statement.txt").read_text(encoding="utf-8"))
        self.assertIn(f"账户名：{bank['account_name']}", statement)
        self.assertIn(f"方向：{bank['direction']}", statement)
        self.assertIn(f"交易对方：{bank['counterparty']}", statement)
        self.assertIn("100,000", statement)
        self.assertNotIn("账户名：示例买方", statement)

    def test_hearing_locators_are_not_written_into_source_files(self):
        offenders = []
        for path in sorted(FIXTURES.glob("*.txt")):
            text = path.read_text(encoding="utf-8")
            found = [phrase for phrase in EVIDENCE_LOCATORS if phrase in text]
            if found:
                offenders.append(f"{path.name}: {', '.join(found)}")
        self.assertEqual(offenders, [])

    def test_expected_answers_stay_outside_the_fixture_directory(self):
        expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
        self.assertEqual(expected["amounts_cny"]["700000"], "10万元到账被确认属于本案之后的核对余额")
        self.assertIn("不能把草稿说成双方确认的结论", " ".join(expected["hearing"]["b"]["response_points"]))
        self.assertFalse(EXPECTED.is_relative_to(FIXTURES))
