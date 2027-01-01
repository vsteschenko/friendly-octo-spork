"""Secret codes and search text must not be part of an address: servers and proxies write addresses down."""
import unittest
from unittest.mock import patch

import emails
from tests.base import AppTestCase, PASSWORD, app

EMAIL = "me@vsteschenko.me"
PAGES = {"verification": "/verify", "reset_password": "/reset_password", "delete_account": "/delete_account/confirm"}


class EmailLinkTests(unittest.TestCase):
    def test_codes_go_after_the_hash_sign(self):
        """Browsers keep that part to themselves."""
        for kind, page in PAGES.items():
            with patch("emails._send", emails._deliver), app.app_context(), patch("emails._post", return_value="1") as post:
                getattr(emails, f"send_{kind}_email")(EMAIL, "secret-code")
            self.assertIn(f'href="{app.config["BASE_URL"]}{page}#secret-code"', post.call_args[0][0]["htmlContent"])


class LinkPagesTests(AppTestCase):
    def test_pages_open_without_a_code_and_say_what_is_missing(self):
        for page in PAGES.values():
            html = self.client.get(page).get_data(as_text=True)
            self.assertIn('name="token" value=""', html)
            self.assertIn("needs JavaScript and the whole link", html)
            self.assertIn("link.js", html)

    def test_wrong_codes_are_refused(self):
        form = dict(password=PASSWORD, new_password=PASSWORD, confirm_password=PASSWORD)
        for page in PAGES.values():
            for code in ("", "made-up"):
                r = self.client.post(page, data=dict(form, token=code))
                self.assertIn(r.status_code, (400, 404))
                self.assertIn("invalid or has expired", r.get_data(as_text=True))

    def test_links_from_older_emails_still_work(self):
        for old, new in (("/verify", "/verify"), ("/reset_password", "/reset_password"), ("/delete_account", "/delete_account/confirm")):
            self.assertEqual(self.client.get(f"{old}?token=a-code_1").headers["Location"], f"{new}#a-code_1")


class SearchTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.create_verified_user(EMAIL)
        self.login(EMAIL)
        self.client.post("/", data={"type": "expense", "expense-category": "grocery", "place": "Secret clinic", "tx_time": "10:00", "amount": "5"})

    def test_text_is_sent_in_the_form_only(self):
        self.assertIn("Secret clinic", self.client.post("/search", data=dict(q="secret")).get_data(as_text=True))
        html = self.client.get("/search?q=secret").get_data(as_text=True)
        self.assertNotIn("Secret clinic", html)
        self.assertIn('<form method="post" action="/search"', html)


class SignOutTests(AppTestCase):
    def test_a_link_or_picture_cannot_sign_anyone_out(self):
        self.create_verified_user(EMAIL)
        self.login(EMAIL)
        self.assertEqual(self.client.get("/logout").headers["Location"], "/")
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.post("/logout").headers["Location"], "/login")
        self.assertEqual(self.client.get("/").status_code, 302)
