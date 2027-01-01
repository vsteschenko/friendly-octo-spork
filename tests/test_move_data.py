"""The one-time move from SQLite: nothing may be lost or changed on the way."""
import contextlib
import hashlib
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

import migrate
import move_data
from tests import pg

NAME = f"{pg.DATABASE}_move"
NOW = datetime.now(timezone.utc).replace(tzinfo=None)  # the old app wrote UTC without saying so
LATER = (NOW + timedelta(hours=1)).isoformat()
EARLIER = (NOW - timedelta(hours=1)).isoformat()
EMOJI = "  Zoë's \"Łódź\" 🍕 \\ %_  "

USERS = [
    (3, "anna@vsteschenko.me", b"$2b$12$anna", 1, None, None, "reset-hash", LATER, "delete-hash", EARLIER),
    (7, "boris@vsteschenko.me", "$2b$12$boris", 0, "verify-hash", LATER, "no-expiry", None, None, None),
]
ENTRIES = [
    (1, 3, -1250, "2026-03-04 10:00:00", "grocery", "expense", EMOJI, None),
    (2, 3, 10**13, "1997-12-31 23:59:59", "salary", "income", None, ""),
    (5, 7, -1, "2026-02-28 00:00:00", "no longer used", "expense", "", "two\nlines"),
    (6, 99, -500, "2025-01-01 10:00:00", "grocery", "expense", "gone", "gone"),
    (8, None, 0, "someday", None, "odd", None, None),
]


class MoveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pg.create_database(NAME)
        cls.url = pg.url("ledger_owner", NAME)
        with psycopg.connect(cls.url) as con:
            migrate.migrate(con)

    def setUp(self):
        pg.empty(NAME)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.old = Path(folder.name) / "old #1?.db"
        with closing(sqlite3.connect(self.old)) as con, con:
            con.executescript((pg.ROOT / "tests/old_schema.sql").read_text())
            con.executemany("INSERT INTO users VALUES (?,?,?,?,?,?,?,?,?,?)", USERS)
            con.executemany("INSERT INTO transactions VALUES (?,?,?,?,?,?,?,?)", ENTRIES)
            con.execute("INSERT INTO sessions VALUES ('session-hash', 3, ?, ?)", (EARLIER, NOW.isoformat()))
            con.executemany("INSERT INTO login_attempts VALUES (?,?,?,?)",
                            [("anna@vsteschenko.me", "1.2.3.4", EARLIER, 0)] * 2 + [(None, None, "2026-01-01 10:00:00", 1)])
            con.execute("INSERT INTO rate_events VALUES ('signup_ip', '1.2.3.4', ?)", (EARLIER,))
            con.execute("UPDATE sqlite_sequence SET seq = 40 WHERE name = 'transactions'")  # entries 9-40 were deleted

    def change_old(self, sql, *args):
        with closing(sqlite3.connect(self.old)) as con, con:
            con.execute(sql, args)

    def new(self, sql, *args):
        with psycopg.connect(pg.admin_url(NAME)) as con:
            result = con.execute(sql, args)
            return result.fetchall() if result.description else None

    def run_command(self, command):
        """Returns the exit code and everything it printed."""
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            code = move_data.main([command, str(self.old)], self.url)
        return code, printed.getvalue()

    def copy(self):
        code, printed = self.run_command("copy")
        self.assertEqual(code, 0, printed)
        return printed

    def test_every_field_arrives(self):
        before = hashlib.sha256(self.old.read_bytes()).hexdigest()
        printed = self.copy()
        self.assertEqual(self.new("SELECT * FROM users ORDER BY id"), [
            (3, "anna@vsteschenko.me", "$2b$12$anna", True), (7, "boris@vsteschenko.me", "$2b$12$boris", False)])
        self.assertEqual(self.new("SELECT id, user_id, amount_cents, occurred_at::text, category, type, place, comment FROM entries ORDER BY id"),
                         ENTRIES[:3])
        self.assertEqual(self.new("SELECT * FROM ownerless_entries ORDER BY id"), ENTRIES[3:])
        utc = {text: datetime.fromisoformat(text).replace(tzinfo=timezone.utc) for text in (EARLIER, LATER, NOW.isoformat())}
        self.assertEqual(self.new("SELECT * FROM tokens ORDER BY hash"),
                         [("reset-hash", 3, "reset", utc[LATER]), ("verify-hash", 7, "verify", utc[LATER])])
        self.assertEqual(self.new("SELECT token_hash, user_id, created_at, last_seen FROM sessions"), [("session-hash", 3, utc[EARLIER], utc[NOW.isoformat()])])
        self.assertEqual(self.new("SELECT * FROM login_attempts ORDER BY attempted_at"), [
            (None, None, datetime(2026, 1, 1, 10, tzinfo=timezone.utc), True)] + [("anna@vsteschenko.me", "1.2.3.4", utc[EARLIER], False)] * 2)
        self.assertEqual(self.new("SELECT * FROM rate_events"), [("signup_ip", "1.2.3.4", utc[EARLIER])])
        self.assertEqual(hashlib.sha256(self.old.read_bytes()).hexdigest(), before)
        self.assertIn("2 codes that no longer work", printed)
        for private in ("anna", "boris", "Zoë", "hash", "1.2.3.4", "1250"):
            self.assertNotIn(private, printed)
        code, printed = self.run_command("compare")
        self.assertEqual(code, 0, printed)
        self.assertIn("No differences", printed)

    def test_ids_continue_after_the_highest_ever_used(self):
        self.copy()
        new_entry = "INSERT INTO entries(user_id, amount_cents, occurred_at, type) VALUES (3, -1, now(), 'expense') RETURNING id"
        self.assertEqual(self.new(new_entry), [(41,)])
        self.assertEqual(self.new("INSERT INTO users(email, password_hash) VALUES ('c@vsteschenko.me', 'x') RETURNING id"), [(8,)])

    def test_an_empty_old_database(self):
        for table in ("users", "transactions", "sessions", "login_attempts", "rate_events", "sqlite_sequence"):
            self.change_old(f"DELETE FROM {table}")
        self.copy()
        self.assertEqual(self.run_command("compare")[0], 0)

    def test_never_copies_into_a_database_with_rows(self):
        self.copy()
        code, printed = self.run_command("copy")
        self.assertEqual(code, 1)
        self.assertIn("not empty", printed)
        self.assertEqual(self.new("SELECT count(*) FROM entries"), [(3,)])

    def test_refused_rows_stop_everything(self):
        changes = {
            "zero": ("UPDATE transactions SET amount_cents = 0 WHERE id = 2", "transactions 2"),
            "wrong sign": ("UPDATE transactions SET amount_cents = 5 WHERE id = 1", "transactions 1"),
            "unknown type": ("UPDATE transactions SET type = 'gift' WHERE id = 2", "transactions 2"),
            "no time": ("UPDATE transactions SET timestamp = NULL WHERE id = 2", "transactions 2"),
            "other time": ("UPDATE transactions SET timestamp = '2026-03-04 10:00' WHERE id = 2", "transactions 2"),
            "impossible day": ("UPDATE transactions SET timestamp = '2026-02-30 10:00:00' WHERE id = 2", "transactions 2"),
            "NUL": ("UPDATE transactions SET place = 'a' || char(0) || 'b' WHERE id = 5", "transactions 5"),
            "broken letters": ("UPDATE transactions SET place = CAST(x'ff41' AS TEXT) WHERE id = 5", "transactions 5"),
            "bytes": ("UPDATE transactions SET place = x'41' WHERE id = 5", "transactions 5"),
            "ownerless NUL": ("UPDATE transactions SET place = 'a' || char(0) WHERE id = 6", "transactions 6"),
            "capitals": ("UPDATE users SET email = 'Anna@vsteschenko.me' WHERE id = 3", "users 3"),
            "equal emails": ("UPDATE users SET email = 'anna@vsteschenko.me'", "users 7"),
            "verified": ("UPDATE users SET is_verified = NULL WHERE id = 7", "users 7"),
            "attempt": ("UPDATE login_attempts SET timestamp = 'x' WHERE rowid = 2", "login_attempts 2"),
            "new column": ("ALTER TABLE users ADD COLUMN phone TEXT", "users"),
            "new table": ("CREATE TABLE notes (id INTEGER)", "notes"),
        }
        original = self.old.read_bytes()
        for name, (sql, place) in changes.items():
            with self.subTest(name):
                self.old.write_bytes(original)
                self.change_old(sql)
                code, printed = self.run_command("copy")
                self.assertEqual(code, 1, printed)
                self.assertIn(place, printed)
                self.assertNotIn("vsteschenko", printed)
                for table in ("users", "entries", "ownerless_entries", "tokens", "sessions", "login_attempts", "rate_events"):
                    self.assertEqual(self.new(f"SELECT count(*) FROM {table}"), [(0,)], table)

    def test_compare_notices_every_difference(self):
        changes = {
            "missing entry": "DELETE FROM entries WHERE id = 5",
            "extra entry": "INSERT INTO entries(id, user_id, amount_cents, occurred_at, type) VALUES (30, 3, -1, now(), 'expense')",
            "one cent": "UPDATE entries SET amount_cents = amount_cents - 1 WHERE id = 1",
            "one second": "UPDATE entries SET occurred_at = occurred_at + interval '1 second' WHERE id = 1",
            "part of a second": "UPDATE entries SET occurred_at = occurred_at + interval '1 microsecond' WHERE id = 1",
            "one letter": "UPDATE entries SET place = replace(place, 'Z', 'z') WHERE id = 1",
            "a space at the end": "UPDATE entries SET place = rtrim(place) WHERE id = 1",
            "NULL instead of empty": "UPDATE entries SET comment = NULL WHERE id = 2",
            "empty instead of NULL": "UPDATE entries SET comment = '' WHERE id = 1",
            "swapped owner": "UPDATE entries SET user_id = 7 WHERE id = 1",
            "category": "UPDATE entries SET category = 'dining' WHERE id = 1",
            "type": "UPDATE entries SET type = 'income', amount_cents = 1250 WHERE id = 1",
            "ownerless": "UPDATE ownerless_entries SET amount_cents = 1 WHERE id = 8",
            "ownerless missing": "DELETE FROM ownerless_entries WHERE id = 6",
            "password": "UPDATE users SET password_hash = 'x' WHERE id = 3",
            "email": "UPDATE users SET email = 'other@vsteschenko.me' WHERE id = 3",
            "verified": "UPDATE users SET is_verified = true WHERE id = 7",
            "missing code": "DELETE FROM tokens WHERE purpose = 'verify'",
            "code of another person": "UPDATE tokens SET user_id = 7 WHERE purpose = 'reset'",
            "expired code came along": "INSERT INTO tokens VALUES ('delete-hash', 3, 'delete', now() + interval '1 hour')",
            "session": "UPDATE sessions SET last_seen = last_seen + interval '1 second'",
            "one of two equal attempts": "DELETE FROM login_attempts WHERE ctid = (SELECT min(ctid) FROM login_attempts WHERE ip IS NOT NULL)",
            "limit": "UPDATE rate_events SET key = 'x'",
            "ids start too low": "ALTER TABLE entries ALTER COLUMN id RESTART WITH 40",
        }
        for name, sql in changes.items():
            with self.subTest(name):
                pg.empty(NAME)
                self.copy()
                self.new(sql)
                code, printed = self.run_command("compare")
                self.assertEqual(code, 3, printed)
                self.assertIn("DIFFERENT", printed)
                self.assertNotIn("No differences", printed)


if __name__ == "__main__":
    unittest.main()
