"""Compares pages with the saved ones in tests/look/, so the look can't change unnoticed.

After a change you wanted: UPDATE_LOOK=1 pytest tests/test_look.py, then read the diff before committing.
"""
import difflib
import os
import re
from pathlib import Path

from flask import template_rendered
from freezegun import freeze_time

from tests.base import AppTestCase, app
from utils.categories import category_name, income_category_name

SAVED = Path(__file__).parent / "look"
COMPARED, RENDERED = set(), set()  # saved files and templates seen in this run
NOW = "2026-03-31 12:00:00"  # the last day of a month, and the next one is shorter

# Random on every page load. Everything else is compared as it is.
SECRETS = [
    (re.compile(r'(name="(?:csrf_)?token" value=")[^"]+'), r"\1TOKEN"),
    (re.compile(r'<svg [^>]*class="segno".*?</svg>', re.S), "QR PICTURE"),
    (re.compile(r'(<code class="key">)[A-Z2-7 ]+'), r"\1KEY"),
    (re.compile(r'(otpauth://[^"]*secret=)[A-Z2-7]+'), r"\1KEY"),
    (re.compile(r"(?:[A-HJ-NP-Z2-9]{6}-){3}[A-HJ-NP-Z2-9]{6}"), "RECOVERY-CODE"),
]


EMAIL = "me@vsteschenko.me"
TRICKY = "<b>\"Tom\" & 'Co'</b>"

# Made-up entries: when, type, category, amount, place, comment
ENTRIES = [
    # These stay out of March 2026 or out of 2026, by one day or one minute
    ("2025-12-31 23:59", "expense", "gifts", "77", "Last year", ""),
    ("2026-02-28 23:59", "expense", "dining", "41.30", "February cafe", ""),
    ("2026-04-01 00:00", "expense", "dining", "12", "April cafe", ""),
    ("2027-01-01 00:00", "expense", "gifts", "88", "Next year", ""),
    ("2026-01-01 00:00", "expense", "grocery", "1.01", "First minute of the year", ""),
    ("2026-12-31 23:59", "expense", "grocery", "12.31", "Last minute of the year", ""),
    # January: something is left. February: overspent. May: nothing at all.
    ("2026-01-15 09:30", "income", "salary", "2500", "Office", "January"),
    ("2026-02-02 10:00", "income", "refunds", "40", "", ""),
    ("2026-06-10 12:00", "expense", "savings", "1000000000", "The largest amount", ""),
    # March: its first and last minute
    ("2026-03-01 00:00", "expense", "rent", "850", "Landlord", "First minute"),
    ("2026-03-31 23:59", "expense", "transport", "2.40", "Night bus", "Last minute"),
    # March 31: two entries in the same minute, the smallest amount, text that must be escaped
    ("2026-03-31 08:15", "expense", "grocery", "3.10", "Bakery", "Entered first"),
    ("2026-03-31 08:15", "expense", "grocery", "4.20", "Market", "Entered second"),
    ("2026-03-31 13:00", "income", "gifts", "0.01", "Found on the street", ""),
    ("2026-03-31 14:00", "expense", "shopping", "19.99", TRICKY, TRICKY),
    ("2026-03-31 15:00", "expense", "dining", "7.50", "Café Łódź 🍕", "{{ 7 * 7 }} crème brûlée"),
    ("2026-03-31 16:00", "expense", "dining", "5", "", "No place"),
    # More than five groceries: the card offers "Show all"
    *[(f"2026-03-{day:02d} 18:00", "expense", "grocery", f"{day}.05", "Corner shop", "") for day in (5, 9, 13, 17, 21)],
    # For the search
    ("2026-03-11 11:00", "expense", "dining", "11", "CAFE ROMA", ""),
    ("2026-03-12 11:00", "expense", "dining", "12", "cafeteria", "Lunch"),
    ("2026-03-13 11:00", "expense", "grocery", "13", "100% Fresh", ""),
    ("2026-03-14 11:00", "expense", "grocery", "14", "10th Street", ""),
    ("2026-07-02 11:00", "expense", "grocery", "15", "Łódź Market", ""),
    ("2026-07-03 11:00", "expense", "grocery", "16", "Back\\slash", ""),
    # Every category once. Those with nothing else in them have the same total.
    *[("2026-03-20 12:00", "expense", category, "10", "", "") for category in category_name],
    *[("2026-03-20 12:00", "income", category, "100", "", "") for category in income_category_name],
]


class LookTestCase(AppTestCase):
    folder = SAVED
    maxDiff = None

    def setUp(self):
        # The pool of connections measures real waiting time
        clock = freeze_time(NOW, ignore=["psycopg", "psycopg_pool"])
        clock.start()
        self.addCleanup(clock.stop)
        super().setUp()
        self._template = None
        template_rendered.connect(self._remember_template, app)
        self.addCleanup(template_rendered.disconnect, self._remember_template, app)

    def _remember_template(self, sender, template, **kwargs):
        self._template = template.name

    def add(self, when, tx_type, category, amount, place="", comment="", client=None):
        date, time = when.split()
        year, month, day = map(int, date.split("-"))
        response = (client or self.client).post(f"/?year={year}&month={month}&day={day}", data={
            "type": tx_type, f"{tx_type}-category": category, "amount": amount, "place": place, "comment": comment,
            "tx_time": time})
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True))

    def fill(self):
        """Two people with made-up entries. self.client is logged in as the first one."""
        other = app.test_client()
        self.create_verified_user("other@vsteschenko.me")
        self.login("other@vsteschenko.me", client=other)
        self.add("2026-03-31 08:15", "expense", "grocery", "666", "Not mine", "Not mine", client=other)

        self.create_verified_user(EMAIL)
        self.login(EMAIL)
        for entry in ENTRIES:
            self.add(*entry)
        self.add_old_entry(EMAIL, -1234, "2026-03-10 10:00:00", "old_stuff", "expense", None, None)
        self.add_old_entry(EMAIL, 4321, "2026-03-10 10:00:00", "old_stuff", "income", None, None)
        self.add_old_entry(EMAIL, -555, "2026-03-10 11:00:00", None, "expense", "No category", None)

    def check(self, name, response, status=200):
        """Compare a response with tests/look/<name>."""
        text = response.get_data(as_text=True)
        self.assertEqual(response.status_code, status, text[:300])
        if response.is_json:
            return self._compare(f"{name}.json", text)
        # The first line says where the page came from
        self._compare(f"{name}.html", f"<!-- {status} {self._template or 'no template'} -->\n{text}")
        RENDERED.add(self._template)
        self._template = None

    def check_text(self, name, text):
        self._compare(f"{name}.txt", text)

    def _compare(self, filename, text):
        for secret, replacement in SECRETS:
            text = secret.sub(replacement, text)
        path = self.folder / filename
        if self.folder == SAVED:
            COMPARED.add(filename)
        if os.getenv("UPDATE_LOOK") and not os.getenv("CI"):
            path.write_bytes(text.encode())
            return
        if not path.exists():
            self.fail(f"{path} is missing. Save it with UPDATE_LOOK=1 and read it before committing.")
        saved = path.read_bytes().decode()
        if text != saved:
            diff = "\n".join(difflib.unified_diff(saved.splitlines(), text.splitlines(), "saved", "now", lineterm=""))
            self.fail(f"{filename} looks different. If you wanted that, save it with UPDATE_LOOK=1.\n{diff or 'Only line endings differ.'}")
