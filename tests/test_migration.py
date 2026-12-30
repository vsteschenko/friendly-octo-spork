import glob
import os
import sqlite3
import tempfile
import unittest

import tests.conftest  # noqa: F401
from db import MigrationError, check_migration, init_db

# The transactions table as it was while amounts were stored as REAL euros.
OLD_SCHEMA = """
CREATE TABLE transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, amount REAL, timestamp TEXT,
    category TEXT, type TEXT, place TEXT, comment TEXT, FOREIGN KEY(user_id) REFERENCES users(id));
CREATE INDEX idx_transactions_user_ts ON transactions(user_id, timestamp);
"""
OLD_COLUMNS = "id, user_id, amount, timestamp, category, type, place, comment"
NEW_COLUMNS = "id, user_id, amount_cents, timestamp, category, type, place, comment"


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "ledger.db")
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript(OLD_SCHEMA)

    def add(self, *amounts):
        for amount in amounts:
            self.db.execute("INSERT INTO transactions(user_id, amount, timestamp, category, type, place, comment) "
                            "VALUES (1, ?, '2026-03-04 10:00:00', 'grocery', 'expense', 'shop', NULL)", (amount,))
        self.db.commit()

    def rows(self, columns, db=None):
        return (db or self.db).execute(f"SELECT {columns} FROM transactions ORDER BY id").fetchall()

    def backups(self):
        return glob.glob(os.path.join(self.dir.name, "*before-cents*"))

    def test_every_row_is_kept_and_only_the_amount_changes(self):
        self.add(-0.29, -1.15, 1234.5, -1e9)
        old = self.rows(OLD_COLUMNS)
        init_db(self.db)
        new = self.rows(NEW_COLUMNS)
        self.assertEqual([row[2] for row in new], [-29, -115, 123450, -100_000_000_000])
        self.assertEqual([row[:2] + row[3:] for row in new], [row[:2] + row[3:] for row in old])

    def test_odd_old_amounts_become_what_the_app_was_showing(self):
        self.add(None, 0.001, 2.999)
        init_db(self.db)
        self.assertEqual(self.rows("amount_cents"), [(0,), (0,), (300,)])

    def test_old_amounts_above_todays_limit_are_kept(self):
        self.add(15555555555.0, 999999999999.99)
        init_db(self.db)
        self.assertEqual(self.rows("amount_cents"), [(1555555555500,), (99999999999999,)])

    def test_the_original_database_is_backed_up_once(self):
        self.add(-0.29, 0.001)
        old = self.rows(OLD_COLUMNS)
        init_db(self.db)
        init_db(self.db)
        self.assertEqual(len(self.backups()), 1)
        backup = sqlite3.connect(self.backups()[0])
        self.addCleanup(backup.close)
        self.assertEqual(self.rows(OLD_COLUMNS, backup), old)

    def test_ids_of_deleted_entries_are_not_reused(self):
        self.add(-1, -2, -3)
        self.db.execute("DELETE FROM transactions WHERE id = 3")
        self.db.commit()
        init_db(self.db)
        cur = self.db.execute("INSERT INTO transactions(amount_cents) VALUES (100)")
        self.assertEqual(cur.lastrowid, 4)

    def test_index_survives(self):
        init_db(self.db)
        names = [row[1] for row in self.db.execute("PRAGMA index_list(transactions)")]
        self.assertIn("idx_transactions_user_ts", names)

    def test_unreadable_amount_stops_the_migration_and_changes_nothing(self):
        for bad in ("abc", float("inf")):
            with self.subTest(bad=bad):
                self.db.execute("DELETE FROM transactions")
                self.add(-5, bad)
                old = self.rows(OLD_COLUMNS)
                with self.assertRaises(MigrationError):
                    init_db(self.db)
                self.assertEqual(self.rows(OLD_COLUMNS), old)
                self.assertEqual(self.backups(), [])

    def test_extra_columns_and_constraints_are_kept(self):
        self.db.execute("ALTER TABLE transactions ADD COLUMN receipt TEXT CHECK (length(receipt) <= 3)")
        self.add(-5)
        self.db.execute("UPDATE transactions SET receipt = 'abc'")
        self.db.commit()
        init_db(self.db)
        self.assertEqual(self.rows("amount_cents, receipt"), [(-500, "abc")])
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE transactions SET receipt = 'abcd'")

    def test_failure_halfway_rolls_everything_back(self):
        self.add(-5)
        old = self.rows(OLD_COLUMNS)
        # An index on the old column makes the last step (DROP COLUMN) fail.
        self.db.execute("CREATE INDEX i ON transactions(amount)")
        with self.assertRaises(sqlite3.OperationalError):
            init_db(self.db)
        self.assertEqual(self.rows(OLD_COLUMNS), old)
        self.assertNotIn("amount_cents", [row[1] for row in self.db.execute("PRAGMA table_info(transactions)")])
        self.assertEqual(self.backups(), [])

    def test_check_reports_without_touching_the_file(self):
        self.add(-5, 0.001)
        with open(self.path, "rb") as f:
            before = f.read()
        self.assertEqual(check_migration(self.path), {"rows": 2, "rounded": 1})
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(self.backups(), [])

    def test_check_has_nothing_to_do_on_a_current_database(self):
        init_db(self.db)
        self.assertIsNone(check_migration(self.path))

    def test_database_refuses_amounts_that_are_not_whole_cents(self):
        init_db(self.db)
        for bad in (12.5, "abc", None):
            with self.subTest(bad=bad), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("INSERT INTO transactions(amount_cents) VALUES (?)", (bad,))
