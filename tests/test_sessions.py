import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import psycopg
from flask.sessions import SecureCookieSessionInterface

from config import ProductionConfig
from store import sessions, users
from tests import pg
from tests.base import AppTestCase, PASSWORD, app
from utils.passwords import hash_password

EMAIL = "me@vsteschenko.me"


class SessionTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.create_verified_user(EMAIL)
        self.response = self.login(EMAIL)

    def shift(self, column, **ago):
        self.query(f"UPDATE sessions SET {column} = %s", datetime.now(timezone.utc) - timedelta(**ago))

    def cookie(self, client=None):
        return (client or self.client).get_cookie("ledger").value

    def inside(self, client=None):
        return SecureCookieSessionInterface().get_signing_serializer(app).loads(self.cookie(client))

    def change_password(self, new="changed password"):
        return self.client.post("/change_password", data=dict(current_password=PASSWORD, new_password=new, confirm_password=new))

    def test_cookie_holds_only_random_values(self):
        self.assertEqual(set(self.inside()) - {"csrf_token"}, {"sid"})
        self.assertGreaterEqual(len(self.inside()["sid"]), 43)

    def test_cookie_on_the_real_site_belongs_to_it_alone(self):
        names = [name for name in dir(ProductionConfig) if name.startswith("SESSION_COOKIE")]
        with patch.dict(app.config, {name: getattr(ProductionConfig, name) for name in names}):
            r = app.test_client().post("/login", data=dict(email=EMAIL, password=PASSWORD), base_url="https://ledger.vsteschenko.me")
        cookie = next(c for c in r.headers.getlist("Set-Cookie") if c.startswith("__Host-ledger="))
        for part in ("Secure", "HttpOnly", "Path=/", "SameSite=Lax"):
            self.assertIn(part, cookie.split("; "))
        self.assertNotIn("Domain", cookie)

    def test_every_login_and_password_change_gets_a_new_id(self):
        first = self.inside()["sid"]
        self.login(EMAIL)
        second = self.inside()["sid"]
        self.assertIn("changed successfully", self.change_password().get_data(as_text=True))
        third = self.inside()["sid"]
        self.assertEqual(len({first, second, third}), 3)
        self.assertEqual(self.query("SELECT count(*) FROM sessions")[0][0], 1)
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_password_reset_signs_out_everywhere(self):
        other = app.test_client()
        other.post("/forgot_password", data=dict(email=EMAIL))
        other.post("/reset_password", data=dict(token=self.last_token("reset_password"), new_password="changed password",
                                                confirm_password="changed password"))
        self.assertEqual(self.query("SELECT count(*) FROM sessions")[0][0], 0)
        self.assertEqual(self.client.get("/").headers["Location"], "/login")

    def test_password_changed_during_a_login(self):
        """The old password was right when it was checked, but not any more when the session starts."""
        new = hash_password("changed password")

        def check_then_change(*args):
            self.query("UPDATE users SET password_hash = %s", new)
            return True

        other = app.test_client()
        with patch("CRUD.user.check_password", check_then_change):
            self.assertIn("Invalid email or password", self.login(EMAIL, client=other).get_data(as_text=True))
        self.assertEqual(other.get("/").headers["Location"], "/login")

    def test_a_login_waits_for_a_password_change_that_is_being_saved(self):
        """Otherwise the new session could slip past the sign-out that belongs to the change."""
        user = users.by_email(EMAIL)
        with ThreadPoolExecutor(1) as thread:
            with psycopg.connect(pg.admin_url(pg.DATABASE)) as con:
                con.execute("UPDATE users SET password_hash = 'new'")
                login = thread.submit(sessions.start, user["id"], user["password_hash"], None)
                time.sleep(0.3)
                self.assertFalse(login.done())
            self.assertIsNone(login.result())

    def test_two_password_changes_at_once(self):
        """The second one checked a password that is already gone."""
        new = hash_password("first new password")
        with patch("CRUD.user.hash_password", side_effect=lambda p: self.query("UPDATE users SET password_hash = %s", new) or hash_password(p)):
            self.assertIn("Current password is incorrect", self.change_password().get_data(as_text=True))
        self.assertEqual(self.query("SELECT password_hash FROM users")[0][0], new)

    def test_an_ended_session_does_not_get_in_the_way_of_public_pages(self):
        self.query("DELETE FROM sessions")
        self.assertEqual(self.client.get("/signup").status_code, 200)
        self.assertEqual(self.client.get("/").headers["Location"], "/login")

    def test_copied_cookie_stops_working_after_logout(self):
        thief = app.test_client()
        thief.set_cookie("ledger", self.cookie())
        self.assertEqual(thief.get("/").status_code, 200)
        self.client.post("/logout")
        self.assertEqual(thief.get("/").status_code, 302)

    def test_logout_keeps_other_devices_signed_in(self):
        other = app.test_client()
        self.login(EMAIL, client=other)
        self.client.post("/logout")
        self.assertEqual(other.get("/").status_code, 200)

    def test_cookie_ends_with_the_browser(self):
        cookie = next(c for c in self.response.headers.getlist("Set-Cookie") if c.startswith("ledger="))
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
