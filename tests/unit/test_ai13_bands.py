from django.test import SimpleTestCase

from apps.practice.followups import summarize


class RiskBandsTests(SimpleTestCase):
    def test_zero_small_and_boundary_counts_do_not_expose_exact_totals(self):
        for count, band in ((0, "hidden"), (1, "hidden"), (2, "hidden"), (3, "3–9"), (9, "3–9"), (10, "10+")):
            with self.subTest(count=count):
                reasons = ("owner", "handover", "overdue", "today", "verify", "card_review", "performance")
                state = tuple((mid, False, reasons) for mid in range(1, count + 1))
                self.assertEqual(summarize(state, True)["risks"],
                                 dict.fromkeys(("gap", "deadline", "card", "performance"), band))
                self.assertIsNone(summarize(state, False)["risks"])

    def test_separate_categories_and_action_order(self):
        state = (
            (1, True, ("performance",)), (2, False, ("card_review",)),
            (3, False, ("handover",)), (4, True, ("today",)),
            (5, True, ("overdue",)), (6, False, ("verify",)),
        )
        result = summarize(state, True)
        self.assertEqual(result["risks"], {
            "gap": "hidden", "deadline": "3–9", "card": "hidden", "performance": "hidden",
        })
        self.assertEqual([item["matter_id"] for item in result["items"]], [5, 4, 3, 1, 2])
        self.assertEqual(result["items"], summarize(state, False)["items"])
