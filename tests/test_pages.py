from datetime import datetime

from tests.base import AppTestCase

YEAR = datetime.now().year


class PageTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.create_verified_user("me@vsteschenko.me")
        self.login("me@vsteschenko.me")

    def add(self, day=4, **overrides):
        data = {"type": "expense", "expense-category": "grocery", "place": "shop", "tx_time": "10:00", "comment": "", "amount": "5"}
        data.update(overrides)
        return self.client.post(f"/?year={YEAR}&month=3&day={day}", data=data)

    def page(self, url):
        url, _, text = url.partition(" ")  # "/search cafe" sends the search form
        response = self.client.post(url, data=dict(q=text)) if text else self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_edit_can_move_an_entry_to_another_day(self):
        self.add()
        self.client.post("/update_tx", data={
            "tx_id": 1, "type": "expense", "expense-category": "taxes", "place": "", "tx_time": "11:00",
            "comment": "", "amount": "7.5", "year": YEAR, "month": 4, "day": 5})
        self.assertEqual(self.query("SELECT category, amount_cents, occurred_at::text FROM entries"),
                         [("taxes", -750, f"{YEAR}-04-05 11:00:00")])

    def test_huge_id_is_rejected(self):
        r = self.client.post("/update_tx", data={"tx_id": "9" * 30})
        self.assertEqual(r.status_code, 400)

    def test_month_day_and_year_show_totals(self):
        self.add(amount="1000")
        self.add(day=5, amount="234.5")
        self.add(type="income", amount="2000", **{"income-category": "salary"})
        both, one = "1\u00a0234.50\u00a0€", "1\u00a0000.00\u00a0€"
        self.assertIn(f"<h1>{both}</h1>", self.page(f"/?year={YEAR}&month=3"))
        self.assertIn(f"<h1>{both}</h1>", self.page(f"/annual_report?year={YEAR}"))
        self.assertIn(f"<h1>{one}</h1>", self.page(f"/?year={YEAR}&month=3&day=4"))

    def test_spending_exactly_the_income_is_not_overspending(self):
        self.add(amount="0.10")
        self.add(amount="0.20")
        self.add(type="income", amount="0.30", **{"income-category": "salary"})
        html = self.page(f"/?year={YEAR}&month=3")
        self.assertIn("<dt>Left</dt><dd>0.00\u00a0€</dd>", html)
        self.assertNotIn("Overspent", html)

    def test_edit_form_gets_the_amount_in_euros(self):
        self.add(amount="1234.5")
        self.assertIn('data-amount="1234.50"', self.page(f"/?year={YEAR}&month=3&day=4"))

    def test_day_tab_always_opens_today(self):
        today = datetime.now()
        link = f'id="today" href="/?year={today.year}&amp;month={today.month}&amp;day={today.day}"'
        for url in ("/", f"/?year={YEAR}&month=3", f"/?year={YEAR}&month=3&day=4", "/annual_report?year=2024", "/search"):
            with self.subTest(url=url):
                self.assertIn(link, self.page(url))

    def test_day_keeps_the_time_but_does_not_show_it(self):
        self.add()
        html = self.page(f"/?year={YEAR}&month=3&day=4")
        self.assertIn('data-time="10:00"', html)
        self.assertEqual(html.count("10:00"), 1)
        self.assertNotIn('type="time"', html)

    def test_sorting_is_offered_only_when_there_is_something_to_sort(self):
        day = f"/?year={YEAR}&month=3&day=4"
        self.add()
        self.assertNotIn('id="sort"', self.page(day))
        self.add(amount="7")
        self.assertIn('id="sort"', self.page(day))

    def test_user_text_is_escaped(self):
        self.add(place='<script>x</script>" onclick="x', comment="<img src=x>")
        for url in (f"/?year={YEAR}&month=3", f"/?year={YEAR}&month=3&day=4", "/search <script"):
            with self.subTest(url=url):
                html = self.page(url)
                self.assertIn("&lt;script&gt;x", html)
                self.assertNotIn("<script>x", html)
                self.assertNotIn('" onclick="x', html)
                self.assertNotIn("<img src=x>", html)

    def test_other_users_entries_are_not_shown(self):
        self.add(place="secret place")
        self.create_verified_user("other@vsteschenko.me")
        self.client.post("/logout")
        self.login("other@vsteschenko.me")
        for url in (f"/?year={YEAR}&month=3", f"/?year={YEAR}&month=3&day=4", "/search secret",
                    f"/transactions_by_categories_year?category=grocery&year={YEAR}"):
            with self.subTest(url=url):
                self.assertNotIn("secret place", self.page(url))

    def test_only_own_scripts_and_styles_are_allowed(self):
        response = self.client.get("/")
        policy = response.headers["Content-Security-Policy"]
        self.assertNotIn("unsafe-inline", policy)
        self.assertNotIn("https://", policy)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        for url in ("/", "/annual_report", "/search", "/change_password", "/delete_account", "/ledger"):
            with self.subTest(url=url):
                self.assertNotIn(" style=", self.page(url))
