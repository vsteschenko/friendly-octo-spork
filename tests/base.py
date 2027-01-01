import re
import unittest
from unittest.mock import patch

import psycopg

import tests.conftest  # noqa: F401  (sets env vars before the app is imported)
from app import app
from tests import pg

PASSWORD = "goodpassword1"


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
        ] + [patch("CRUD.user.send_account_exists_email",
                   side_effect=lambda email: self.sent.append(("account_exists", email, None)))]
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
        return (client or self.client).post(
            "/login", data=dict(email=email, password=password), headers={"X-Forwarded-For": ip})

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
