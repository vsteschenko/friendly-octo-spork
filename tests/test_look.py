import base64
import hashlib
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from flask import Response

import emails
from tests.base import PASSWORD, PHONE, app
from tests.look import COMPARED, EMAIL, RENDERED, SAVED, LookTestCase
from utils import two_factor

WRONG = "wrongpassword1"


class LookToolTests(LookTestCase):
    """The comparison itself, with saved files in a temporary folder."""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def compare(self, html, status=200, **env):
        with patch.dict(os.environ, env):
            for name in {"UPDATE_LOOK", "CI"} - set(env):
                os.environ.pop(name, None)
            self.check("page", Response(html, mimetype="text/html"), status)

    def test_a_changed_character_fails_and_shows_the_difference(self):
        self.compare("<h1>Spent</h1>\n", UPDATE_LOOK="1")
        self.compare("<h1>Spent</h1>\n")
        with self.assertRaises(AssertionError) as failure:
            self.compare("<h1>spent</h1>\n")
        self.assertIn("-<h1>Spent</h1>\n+<h1>spent</h1>", str(failure.exception))

    def test_only_the_secret_codes_may_differ(self):
        form = '<input type="hidden" name="csrf_token" value="{}"><input type="hidden" name="token" value="{}">'
        self.compare(form.format("a", "b"), UPDATE_LOOK="1")
        self.compare(form.format("c", "d"))
        self.assertNotIn('"a"', (self.folder / "page.html").read_text())
        with self.assertRaises(AssertionError):
            self.compare(form.format("c", "d").replace("hidden", "text"))

    def test_an_unexpected_status_fails(self):
        with self.assertRaises(AssertionError):
            self.compare("<h1>Spent</h1>", status=404, UPDATE_LOOK="1")

    def test_a_missing_file_fails_and_says_how_to_save_it(self):
        with self.assertRaisesRegex(AssertionError, "UPDATE_LOOK=1"):
            self.compare("<h1>Spent</h1>")
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_ci_never_saves(self):
        with self.assertRaises(AssertionError):
            self.compare("<h1>Spent</h1>", UPDATE_LOOK="1", CI="true")
        self.assertEqual(list(self.folder.iterdir()), [])


class AccountPagesTests(LookTestCase):
    def post(self, url, **data):
        return self.client.post(url, data=data)

    def test_landing(self):
        self.check("landing", self.client.get("/ledger"))

    def test_signup(self):
        def sign_up(email=EMAIL, password=PASSWORD, again=None):
            return self.post("/signup", email=email, password=password, confirm_password=again or password)

        self.check("signup", self.client.get("/signup"))
        self.check("signup-passwords-differ", sign_up(again=WRONG))
        self.check("signup-something-missing", sign_up(email=""))
        self.check("signup-too-short", sign_up(password="short1"))
        self.check("signup-leaked-password", sign_up(password="password123"))
        self.check("signup-invalid-email", sign_up(email="me@nowhere"))
        for number in range(5):
            self.assertEqual(sign_up(email=f"me{number}@vsteschenko.me").status_code, 302)
        self.check("signup-too-many", sign_up())

    def test_login(self):
        self.check("login", self.client.get("/login"))
        self.check("login-after-signup", self.client.get(self.signup(EMAIL).headers["Location"]))
        self.check("login-not-verified", self.login(EMAIL))
        self.check("login-wrong-password", self.login(EMAIL, WRONG))
        for _ in range(5):
            self.login(EMAIL, WRONG)
        self.check("login-too-many", self.login(EMAIL))

    def test_second_step(self):
        self.create_verified_user(EMAIL)
        self.post("/login", email=EMAIL, password=PASSWORD)
        page = self.client.get("/login/setup")
        self.check("second-step-setup", page)
        self.check("second-step-setup-wrong", self.post("/login/setup", code="1"))
        key = re.search(r'class="key">([^<]+)', page.get_data(as_text=True)).group(1).replace(" ", "")
        code = two_factor.code_for(base64.b32decode(key), int(time.time() // 30))
        self.check("second-step-recovery-codes", self.post("/login/setup", code=code))
        self.post("/logout")
        self.post("/login", email=EMAIL, password=PASSWORD)
        self.check("second-step-code", self.client.get("/login/code"))
        self.check("second-step-code-wrong", self.post("/login/code", code=code))
        self.check("second-step-recovery-wrong", self.post("/login/code", recovery_code="ABC"))
        for _ in range(3):
            self.post("/login/code", code=code)
        self.check("second-step-too-many", self.post("/login/code", code=code), 429)

    def test_security(self):
        self.create_verified_user(EMAIL)
        self.login(EMAIL, client=app.test_client())
        self.login(EMAIL)
        self.query("UPDATE devices SET code_until = last_seen + interval '30 days', name = 'Safari on iPhone' WHERE id = 1")
        self.check("security", self.client.get("/security"))
        self.check("security-prove", self.client.get("/security/authenticator"))
        self.check("security-prove-wrong", self.post("/security/recovery_codes", password=WRONG))
        self.query("UPDATE two_factor SET last_step = 0")
        code = two_factor.code_for(PHONE, int(time.time() // 30))
        self.post("/security/authenticator", password=PASSWORD, proof=code)
        self.check("security-new-phone", self.client.get("/security/authenticator/new"))

    def test_login_page_out_of_date(self):
        app.config["WTF_CSRF_ENABLED"] = True
        self.addCleanup(app.config.update, WTF_CSRF_ENABLED=False)
        self.check("login-out-of-date", self.login(EMAIL), 400)
        self.check("other-page-out-of-date", self.post("/signup"), 400)

    def test_confirm_email(self):
        self.signup(EMAIL)
        self.check("confirm-email", self.client.get("/verify"))
        again = self.verify(WRONG)  # the page with an error must keep the code
        self.assertEqual(self.token_in(again.get_data(as_text=True)), self.last_token("verification"))
        self.check("confirm-email-wrong-password", again, 400)
        self.check("confirm-email-done", self.verify())
        self.check("confirm-email-bad-link", self.verify(), 404)

    def test_forgot_and_reset_password(self):
        def save(password, again=None):
            return self.post("/reset_password", token=token, new_password=password, confirm_password=again or password)

        self.create_verified_user(EMAIL)
        self.check("forgot-password", self.client.get("/forgot_password"))
        self.check("forgot-password-sent", self.post("/forgot_password", email=EMAIL))
        token = self.last_token("reset_password")
        for _ in range(2):
            self.post("/forgot_password", email=EMAIL)
        self.check("forgot-password-too-many", self.post("/forgot_password", email=EMAIL))

        token = self.last_token("reset_password")
        self.check("reset-password", self.client.get("/reset_password"))
        again = save(PASSWORD, WRONG)  # the page with an error must keep the code
        self.assertEqual(self.token_in(again.get_data(as_text=True)), token)
        self.check("reset-password-differ", again)
        self.check("reset-password-too-weak", save("password123"))
        self.check("reset-password-done", save("anotherpassword2"))
        self.check("reset-password-used-link", save("anotherpassword2"), 400)

    def test_change_password(self):
        def change(current=PASSWORD, new="anotherpassword2", again=None):
            return self.post("/change_password", current_password=current, new_password=new, confirm_password=again or new)

        self.create_verified_user(EMAIL)
        self.login(EMAIL)
        self.check("change-password", self.client.get("/change_password"))
        self.check("change-password-wrong", change(current=WRONG))
        self.check("change-password-differ", change(again=WRONG))
        self.check("change-password-too-weak", change(new="password123"))
        self.check("change-password-done", change())
        for _ in range(4):
            change(current=WRONG)
        self.check("change-password-too-many", change(current=WRONG), 429)

    def test_delete_account(self):
        self.create_verified_user(EMAIL)
        self.login(EMAIL)
        self.check("delete-account", self.client.get("/delete_account"))
        self.check("delete-account-wrong-email", self.post("/delete_account", email="other@vsteschenko.me"))
        self.check("delete-account-sent", self.post("/delete_account", email=EMAIL))
        for _ in range(2):
            self.post("/delete_account", email=EMAIL)
        self.check("delete-account-too-many", self.post("/delete_account", email=EMAIL))
        token = self.last_token("delete_account")
        self.check("delete-account-last-step", self.client.get("/delete_account/confirm"))
        self.check("delete-account-bad-link", self.post("/delete_account/confirm", token="made-up"), 400)
        self.check("delete-account-done", self.post("/delete_account/confirm", token=token))
        self.check("delete-account-used-link", self.post("/delete_account/confirm", token=token), 400)

    def test_emails(self):
        sent = []
        # Without the background thread, up to the last step before Brevo
        with patch("emails._send", emails._deliver), app.app_context(), \
                patch("emails._post", side_effect=lambda body: sent.append(body) or "1"):
            emails.send_verification_email(EMAIL, "secret-code")
            emails.send_reset_password_email(EMAIL, "secret-code")
            emails.send_delete_account_email(EMAIL, "secret-code")
            emails.send_account_exists_email(EMAIL)
            emails.send_two_factor_on_email(EMAIL)
            emails.send_recovery_code_used_email(EMAIL, 9)
            emails.send_many_wrong_codes_email(EMAIL)
            emails.send_password_changed_email(EMAIL)
            emails.send_two_factor_reset_email(EMAIL)
        self.check_text("emails", "\n".join(
            f"To: {m['to'][0]['email']}\nFrom: {m['sender']['name']} <{m['sender']['email']}>\nSubject: {m['subject']}\n{m['htmlContent']}\n"
            for m in sent))

    def test_security_headers(self):
        """The content security policy decides which styles and scripts a browser accepts."""
        headers = self.client.get("/login").headers
        self.check_text("headers", "".join(
            f"{name}: {value}\n" for name, value in sorted(headers) if name not in ("Content-Length", "Set-Cookie")))


class StaticFilesTests(LookTestCase):
    def test_styles_script_fonts_and_icons(self):
        root = Path(app.root_path)
        files = subprocess.run(["git", "ls-files", "static"], cwd=root, check=True, capture_output=True, text=True)
        self.check_text("static", "".join(
            f"{hashlib.sha256((root / name).read_bytes()).hexdigest()}  {name}\n" for name in files.stdout.split()))


class EntryPagesTests(LookTestCase):
    def setUp(self):
        super().setUp()
        self.fill()

    def get(self, url, **args):
        return self.client.get(url, query_string=args)

    def search(self, text):
        return self.client.post("/search", data={"q": text})

    def test_month(self):
        self.check("month-full", self.get("/", year=2026, month=3))
        self.check("month-full", self.get("/"))  # today is in March
        self.check("month-full", self.get("/report"))
        self.check("month-overspent", self.get("/", month=2))  # today is the 31st, February has no such day
        self.check("month-something-left", self.get("/", year=2026, month=1))
        self.check("month-empty", self.get("/", year=2026, month=5))

    def test_day(self):
        self.check("day-full", self.get("/", year=2026, month=3, day=31))
        self.check("day-full", self.get("/", day=31))
        self.check("day-one-entry", self.get("/", year=2026, month=1, day=15))
        self.check("day-empty", self.get("/", year=2026, month=5, day=10))
        self.check("day-leap-year", self.get("/", year=2028, month=2, day=29))

    def test_year(self):
        self.check("year-full", self.get("/annual_report", year=2026))
        self.check("year-full", self.get("/annual_report"))
        self.check("year-empty", self.get("/annual_report", year=2024))

    def test_lists_on_the_year_page(self):
        url = "/transactions_by_categories_year"
        self.check("year-list-grocery", self.get(url, type="expense", category="grocery", year=2026))
        self.check("year-list-salary", self.get(url, type="income", category="salary", year=2026))
        self.check("year-list-old-category", self.get(url, type="expense", category="old_stuff", year=2026))

    def test_search(self):
        self.check("search", self.get("/search"))
        self.check("search-too-short", self.search("c"))
        self.check("search-too-long", self.search("c" * 81))
        self.check("search-nothing-found", self.search("<b>nowhere"))
        self.check("search-one-result", self.search("landlord"))
        self.check("search-any-letter-case", self.search("Caf"))
        # Ordinary characters, not "any letters" as in LIKE
        self.check("search-percent-sign", self.search("10%"))
        self.check("search-underscore", self.search("M_rket"))
        self.check("search-other-alphabet", self.search("łódź"))
        self.check("search-backslash", self.search("back\\s"))

    def test_search_shows_at_most_100(self):
        for number in range(100):
            self.add("2026-07-01 10:00", "expense", "other", "1", "Bulk", f"Number {number}")
        self.add("2026-06-30 10:00", "expense", "other", "1", "Bulk", "Entered last, but older")
        page = self.search("bulk").get_data(as_text=True)
        self.assertIn("100 results for", page)
        # Newest first, and in the same minute the one entered last comes first. The older one is left out.
        self.assertEqual(re.findall(r"<small>(Number \d+|Entered last[^<]*)</small>", page),
                         [f"Number {number}" for number in reversed(range(100))])

    def test_messages_in_the_entry_form(self):
        good = {"type": "expense", "expense-category": "grocery", "amount": "5", "tx_time": "10:00",
                "tx_id": "1", "year": 2026, "month": 3, "day": 4}
        answers = []
        for url, change in [("/", {"type": "hack"}), ("/", {"expense-category": "made_up"}), ("/", {"amount": "abc"}),
                            ("/", {"amount": "0"}), ("/", {"amount": "1000000000.01"}), ("/", {"place": "x" * 101}),
                            ("/", {"comment": "x" * 251}), ("/", {"tx_time": "25:99"}),
                            ("/update_tx", {"month": 13}), ("/update_tx", {})]:
            response = self.client.post(url, data={**good, **change})
            shown = ", ".join(f"{key}={str(value)[:20]}" for key, value in change.items()) or "someone else's entry"
            answers.append(f"{url} {shown}: {response.status_code} {response.json['error']}\n")
        self.check_text("entry-form-messages", "".join(answers))

    def test_other_people_never_appear(self):
        self.assertIn("0 results", self.search("Not mine").get_data(as_text=True))
        for path in SAVED.iterdir():
            self.assertNotIn("Not mine", path.read_text(), path.name)

    def test_signed_out_people_go_to_login(self):
        self.client.post("/logout")
        for url in ("/", "/?day=1", "/report", "/annual_report", "/search", "/change_password", "/delete_account"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).headers.get("Location"), "/login")


# These two stay last in the file: they look at what the tests above have compared.
@pytest.fixture
def whole_file(request):
    option = request.config.option
    if option.keyword or option.lf or any("::" in arg for arg in request.config.args):
        pytest.skip("only some of the tests were chosen")


def test_every_saved_file_was_compared(whole_file):
    assert {path.name for path in SAVED.iterdir() if not path.name.startswith(".")} - COMPARED == set()


def test_every_template_was_compared(whole_file):
    templates = {path.name: path.read_text() for path in Path(app.root_path, "templates").glob("*.html")}
    parts = set(re.findall(r'"([^"]+\.html)"', "".join(templates.values())))  # extended, included or imported
    assert set(templates) - RENDERED - parts == set()
