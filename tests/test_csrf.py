import re
import time
from unittest.mock import patch

from tests.base import AppTestCase, PASSWORD, app

EMAIL = "me@vsteschenko.me"


class CsrfTests(AppTestCase):
    """The other tests switch CSRF protection off; here it works like on the real site."""

    def setUp(self):
        super().setUp()
        self.create_verified_user(EMAIL)
        app.config["WTF_CSRF_ENABLED"] = True

    def tearDown(self):
        app.config["WTF_CSRF_ENABLED"] = False
        super().tearDown()

    def token(self, html):
        return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def open_login(self):
        return self.token(self.client.get("/login").get_data(as_text=True))

    def log_in(self, token):
        return self.client.post("/login", data=dict(email=EMAIL, password=PASSWORD, csrf_token=token))

    def later(self, hours):
        return patch("itsdangerous.timed.time.time", return_value=time.time() + hours * 3600)

    def test_login_page_left_open_for_two_hours_still_works(self):
        token = self.open_login()
        with self.later(hours=2):
            self.assertEqual(self.log_in(token).status_code, 302)

    def test_login_page_restored_without_its_cookie_offers_a_working_form(self):
        token = self.open_login()
        self.client.delete_cookie("session")
        response = self.log_in(token)
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Log in once more", html)
        self.assertEqual(self.log_in(self.token(html)).status_code, 302)

    def test_forged_login_is_still_refused(self):
        self.open_login()
        self.assertEqual(self.log_in("forged").status_code, 400)
        self.assertEqual(self.query("SELECT COUNT(*) FROM sessions")[0][0], 0)

    def test_entry_form_gets_a_readable_error(self):
        self.log_in(self.open_login())
        response = self.client.post("/", data={}, headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Reload the page", response.get_json()["error"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM transactions")[0][0], 0)
