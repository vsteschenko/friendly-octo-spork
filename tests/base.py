import re
import time
import unittest
from unittest.mock import patch

import psycopg

import tests.conftest  # noqa: F401  (sets env vars before the app is imported)
import emails
from app import app
from store import two_factor as second_step, users
from tests import pg
from utils import two_factor

PASSWORD = "goodpassword1"
PHONE = b"12345678901234567890"  # the secret in everyone's authenticator app
_really_post = emails._post


class AppTestCase(unittest.TestCase):
    """Empty database and a fresh test client for every test. Emails are captured, not sent."""

    def setUp(self):
        pg.empty()
        app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        self.client = app.test_client()
        self.sent = []  # (kind, email, token)
        self._patches = [
            patch(f"CRUD.user.send_{kind}_email",
                  side_effect=lambda email, token, kind=kind: self.sent.append((kind, email, token)))
            for kind in ("verification", "reset_password", "delete_account")
        ] + [
            patch(f"{module}.send_{kind}_email",
                  side_effect=lambda email, value=None, kind=kind: self.sent.append((kind, email, value)))
            for module, kind in (("CRUD.user", "account_exists"), ("CRUD.user", "password_changed"), ("CRUD.two_factor", "two_factor_on"),
                                 ("CRUD.two_factor", "recovery_code_used"), ("CRUD.two_factor", "many_wrong_codes"),
                                 ("reset_2fa", "two_factor_reset"))
        ] + [
            # A developer's .env may hold a real key, so an email that isn't captured above must not get out
            patch("emails._post", side_effect=AssertionError("A test tried to send a real email"))]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()

    # helpers
    def query(self, sql, *args):
        """Runs as an administrator, so it sees the rows of everyone."""
        with psycopg.connect(pg.admin_url(pg.DATABASE)) as con:
            result = con.execute(sql, args)
            return result.fetchall() if result.description else None

    def signup(self, email, password=PASSWORD, client=None, ip="10.0.0.1"):
        return (client or self.client).post(
            "/signup", data=dict(email=email, password=password, confirm_password=password),
            headers={"X-Forwarded-For": ip})

    def verify(self, password=PASSWORD, token=None):
        token = token or self.last_token("verification")
        return self.client.post("/verify", data=dict(token=token, password=password))

    def create_verified_user(self, email, password=PASSWORD):
        self.signup(email, password)
        self.verify(password)

    def login(self, email, password=PASSWORD, ip="10.0.0.1", client=None):
        """Both steps. tests/test_login_steps.py goes through them one by one."""
        self.set_up_phone(email)
        client, headers = client or self.client, {"X-Forwarded-For": ip}
        r = client.post("/login", data=dict(email=email, password=password), headers=headers)
        if r.headers.get("Location") == "/login/code":
            self.query("UPDATE two_factor SET last_step = 0")  # the same code again, without waiting 30 seconds
            r = client.post("/login/code", data=dict(code=two_factor.code_for(PHONE, int(time.time() // 30))), headers=headers)
        return r

    def set_up_phone(self, email):
        user = users.by_email(email.strip().lower().replace("\0", ""))
        if user and user["is_verified"] and not second_step.is_on(user["id"]):
            second_step.turn_on(user["id"], user["password_hash"], PHONE, 0)

    def add_old_entry(self, email, amount_cents, timestamp, category, type, place, comment):
        """An entry from before the form checked everything, so it has to go straight into the database."""
        self.query("""INSERT INTO entries(user_id, amount_cents, occurred_at, category, type, place, comment)
                      SELECT id, %s, %s, %s, %s, %s, %s FROM users WHERE email = %s""",
                   amount_cents, timestamp, category, type, place, comment, email)

    def last_token(self, kind):
        return [t for k, _, t in self.sent if k == kind][-1]

    def count_sent(self, kind):
        return sum(1 for k, _, _ in self.sent if k == kind)

    @staticmethod
    def token_in(html):
        return re.search(r'name="token" value="([^"]+)"', html).group(1)
