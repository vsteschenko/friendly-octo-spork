from datetime import datetime
from tests.base import AppTestCase

YEAR = datetime.now().year


class TransactionTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.create_verified_user("me@vsteschenko.me")
        self.login("me@vsteschenko.me")

    def add(self, **overrides):
        data = {"type": "expense", "expense-category": "grocery", "place": "shop",
                "tx_time": "10:00", "comment": "", "amount": "5"}
        data.update(overrides)
        return self.client.post(f"/?year={YEAR}&month=3&day=4", data=data)

    def test_valid_transactions_are_saved(self):
        self.assertEqual(self.add().status_code, 302)
        self.assertEqual(self.add(type="income", **{"income-category": "salary"}, amount="100").status_code, 302)
        rows = self.query("SELECT type, category, amount_cents FROM entries ORDER BY id")
        self.assertEqual(rows, [("expense", "grocery", -500), ("income", "salary", 10000)])

    def test_invalid_transactions_are_rejected(self):
        bad = [dict(type="hack"), dict(amount="nan"), dict(amount="inf"), dict(amount="-5"),
               dict(amount="abc"), dict(amount="0"), dict(amount="0.001"), dict(amount="1000000000.01"), {"expense-category": "made_up"}, dict(tx_time="25:99"),
               dict(place="x" * 101), dict(comment="x" * 251)]
        for overrides in bad:
            with self.subTest(overrides=overrides):
                self.assertEqual(self.add(**overrides).status_code, 400)
        self.assertEqual(self.query("SELECT COUNT(*) FROM entries")[0][0], 0)

    def test_update_transaction(self):
        self.add()
        tx_id = self.query("SELECT id FROM entries")[0][0]
        r = self.client.post("/update_tx", data={
            "tx_id": tx_id, "type": "expense", "expense-category": "dining", "place": "cafe",
            "tx_time": "11:00", "comment": "", "amount": "7.5", "year": YEAR, "month": 3, "day": 4})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.query("SELECT category, amount_cents FROM entries"), [("dining", -750)])

    def test_cannot_touch_other_users_transactions(self):
        self.add()
        tx_id = self.query("SELECT id FROM entries")[0][0]
        other = self.client.application.test_client()
        self.create_verified_user("other@vsteschenko.me")
        self.login("other@vsteschenko.me", client=other)
        other.post("/delete_tx", data={"tx_id": tx_id, "year": YEAR, "month": 3, "day": 4})
        self.assertEqual(self.query("SELECT COUNT(*) FROM entries")[0][0], 1)

    def test_bad_query_parameters_do_not_crash(self):
        for url in ["/?year=abc", "/?year=0", "/?month=2&day=31", "/?month=99",
                    "/report?year=abc",
                    f"/annual_report?year={YEAR}", "/transactions_by_categories_year?category=grocery&year=abc", "/?q=a%00b"]:
            with self.subTest(url=url):
                self.assertIn(self.client.get(url).status_code, (200, 400))
        self.assertEqual(self.client.post("/search", data=dict(q="a\0b")).status_code, 400)
        for tx_id in ("abc", "0", "9" * 30, "\0"):
            with self.subTest(tx_id=tx_id):
                self.assertIn(self.client.post("/delete_tx", data={"tx_id": tx_id}).status_code, (302, 400))
        self.assertEqual(self.add(place="a\0b").status_code, 400)  # PostgreSQL can't store this character
        self.assertEqual(self.login("a\0b@vsteschenko.me", client=self.client.application.test_client()).status_code, 400)

    def test_annual_report_survives_unknown_category(self):
        self.add_old_entry("me@vsteschenko.me", -300, f"{YEAR}-01-01 10:00:00", "legacy_cat", "expense", None, None)
        self.assertEqual(self.client.get(f"/annual_report?year={YEAR}").status_code, 200)

    def test_json_amounts_are_euros(self):
        self.add(amount="0.10")
        self.add(amount="0.20")
        year = self.client.get(f"/transactions_by_categories_year?category=grocery&year={YEAR}").get_json()
        self.assertEqual([tx["amount"] for tx in year], [-0.1, -0.2])

    def test_unused_addresses_are_gone(self):
        for url in ("/expenses_by_category", "/report_chart", "/transactions_by_categories"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
