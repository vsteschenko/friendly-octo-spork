import unittest

import tests.conftest  # noqa: F401
from utils.money import format_cents, parse_cents


class MoneyTests(unittest.TestCase):
    def test_text_becomes_exact_cents(self):
        for text, cents in [("5", 500), ("7.5", 750), ("0.29", 29), ("1.15", 115), ("5.", 500), (".5", 50),
                            (" 12.30 ", 1230), ("1000000000", 100_000_000_000)]:
            with self.subTest(text=text):
                self.assertEqual(parse_cents(text), cents)

    def test_anything_else_is_not_an_amount(self):
        for text in ["", ".", "abc", "nan", "inf", "-5", "1e5", "1_000", "7,5", "0.001", "1.999", "٣", "9" * 5000]:
            with self.subTest(text=text[:10]):
                self.assertIsNone(parse_cents(text))

    def test_cents_are_written_with_two_decimals(self):
        for cents, text in [(0, "0.00"), (5, "0.05"), (750, "7.50"), (-1230, "-12.30"), (123456789, "1234567.89")]:
            with self.subTest(cents=cents):
                self.assertEqual(format_cents(cents), text)
