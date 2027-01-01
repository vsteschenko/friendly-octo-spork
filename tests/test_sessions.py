from datetime import datetime, timedelta, timezone

import bcrypt

from tests.base import AppTestCase, PASSWORD, app

EMAIL = "me@vsteschenko.me"


class SessionTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.create_verified_user(EMAIL)
        self.response = self.login(EMAIL)

    def shift(self, column, **ago):
        self.query(f"UPDATE sessions SET {column} = %s", datetime.now(timezone.utc) - timedelta(**ago))

    def test_copied_cookie_stops_working_after_logout(self):
        thief = app.test_client()
        thief.set_cookie("session", self.client.get_cookie("session").value)
        self.assertEqual(thief.get("/").status_code, 200)
        self.client.get("/logout")
        self.assertEqual(thief.get("/").status_code, 302)

    def test_logout_keeps_other_devices_signed_in(self):
        other = app.test_client()
        self.login(EMAIL, client=other)
        self.client.get("/logout")
        self.assertEqual(other.get("/").status_code, 200)

    def test_cookie_ends_with_the_browser(self):
        cookie = next(c for c in self.response.headers.getlist("Set-Cookie") if c.startswith("session="))
        self.assertNotIn("Expires", cookie)
        self.assertNotIn("Max-Age", cookie)

    def test_idle_and_total_limits(self):
        self.shift("last_seen", minutes=29)
        self.assertEqual(self.client.get("/").status_code, 200)
        self.shift("last_seen", minutes=31)
        self.assertEqual(self.client.get("/").status_code, 302)
        self.login(EMAIL)
        self.shift("created_at", hours=8, minutes=1)
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_activity_extends_the_session(self):
        self.shift("last_seen", minutes=20)
        self.client.get("/")
        last_seen = self.query("SELECT last_seen FROM sessions")[0][0]
        self.assertLess(datetime.now(timezone.utc) - last_seen, timedelta(minutes=1))

    def test_expired_session_explains_itself_to_the_entry_form(self):
        self.shift("last_seen", minutes=31)
        r = self.client.post("/", data={}, headers={"Accept": "application/json"})
        self.assertEqual(r.status_code, 401)
        self.assertIn("signed out", r.get_json()["error"])

    def test_wrong_current_password_is_limited(self):
        def change(current):
            return self.client.post("/change_password", data=dict(
                current_password=current, new_password="changedpass22", confirm_password="changedpass22"))
        for _ in range(5):
            self.assertIn("incorrect", change("wrong").get_data(as_text=True))
        self.assertEqual(change(PASSWORD).status_code, 429)
        self.query("UPDATE rate_events SET happened_at = %s", datetime.now(timezone.utc) - timedelta(minutes=16))
        self.assertIn("changed successfully", change(PASSWORD).get_data(as_text=True))

    def test_too_long_new_password_is_refused(self):
        for password in ("a1" * 37, "пароль1" * 6):
            with self.subTest(password=password):
                r = self.signup("long@vsteschenko.me", password)
                self.assertIn("too long", r.get_data(as_text=True))
        self.assertEqual(self.signup("long@vsteschenko.me", "a1" * 36).status_code, 302)

    def test_existing_long_password_still_works(self):
        long = "a1" * 50
        self.query("UPDATE users SET password_hash = %s", bcrypt.hashpw(long.encode()[:72], bcrypt.gensalt(4)).decode())
        self.assertEqual(self.login(EMAIL, long, client=app.test_client()).status_code, 302)
