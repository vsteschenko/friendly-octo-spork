"""The rules the database itself enforces, whatever the app does."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import psycopg
from psycopg import errors

import migrate
from store import db
from tests import pg

NAME = f"{pg.DATABASE}_rules"
ENTRY = "INSERT INTO entries(user_id, amount_cents, occurred_at, category, type) VALUES (%s, %s, '2026-03-04 10:00', 'grocery', %s)"


def setUpModule():
    pg.create_database(NAME)
    with psycopg.connect(pg.url("ledger_owner", NAME)) as con:
        migrate.migrate(con)


class DatabaseTestCase(unittest.TestCase):
    def setUp(self):
        pg.empty(NAME)
        db.close_pool()
        address = patch.dict(os.environ, DATABASE_URL=pg.url(database=NAME))
        address.start()
        self.addCleanup(address.stop)
        self.addCleanup(db.close_pool)
        with db.transaction() as con:
            self.anna, self.boris = [con.execute(
                "INSERT INTO users(email, password_hash, is_verified) VALUES (%s, 'x', true) RETURNING id", (email,)
            ).fetchone()["id"] for email in ("anna@vsteschenko.me", "boris@vsteschenko.me")]
        for user in (self.anna, self.boris):
            with db.transaction(user) as con:
                con.execute(ENTRY, (user, -100, "expense"))

    def admin(self, query, *args):
        with psycopg.connect(pg.admin_url(NAME)) as con:
            result = con.execute(query, args)
            return result.fetchall() if result.description else None


    def add_device(self, con, user_id):
        return con.execute("""INSERT INTO devices(user_id, token_hash, name, created_at, last_seen)
                              VALUES (%s, 'd', 'Firefox on Mac', now(), now()) RETURNING id""", (user_id,)).fetchone()["id"]


class OwnRowsOnlyTests(DatabaseTestCase):
    def owners(self, user_id=None):
        with db.transaction(user_id) as con:
            return [row["user_id"] for row in con.execute("SELECT user_id FROM entries")]

    def test_without_a_person_there_are_no_entries(self):
        self.assertEqual(self.owners(), [])

    def test_everyone_sees_only_their_own(self):
        self.assertEqual(self.owners(self.anna), [self.anna])
        self.assertEqual(self.owners(self.boris), [self.boris])

    def test_foreign_rows_cannot_be_changed_or_deleted(self):
        with db.transaction(self.anna) as con:
            self.assertEqual(con.execute("UPDATE entries SET amount_cents = -1 WHERE user_id = %s", (self.boris,)).rowcount, 0)
            self.assertEqual(con.execute("DELETE FROM entries WHERE user_id = %s", (self.boris,)).rowcount, 0)
        self.assertEqual(self.admin("SELECT amount_cents FROM entries ORDER BY user_id"), [(-100,), (-100,)])

    def test_rows_cannot_be_given_to_someone_else(self):
        with self.assertRaises(errors.InsufficientPrivilege), db.transaction(self.anna) as con:
            con.execute(ENTRY, (self.boris, -100, "expense"))
        with self.assertRaises(errors.InsufficientPrivilege), db.transaction(self.anna) as con:
            con.execute("UPDATE entries SET user_id = %s", (self.boris,))

    def test_a_reused_connection_forgets_the_person(self):
        with patch.object(db, "POOL_SIZE", (1, 1)):
            with db.transaction(self.anna) as con:
                first = con.info.backend_pid
            self.assertEqual(self.owners(), [])
            with self.assertRaises(ZeroDivisionError), db.transaction(self.anna):
                1 / 0
            with self.assertRaises(errors.UndefinedTable), db.transaction(self.anna) as con:
                con.execute("SELECT * FROM no_such_table")
            self.assertEqual(self.owners(), [])
            self.assertEqual(self.owners(self.boris), [self.boris])
            with db.transaction() as con:
                self.assertEqual(con.info.backend_pid, first)  # it really was the same connection

    def test_a_failed_transaction_saves_nothing(self):
        with self.assertRaises(ZeroDivisionError), db.transaction(self.anna) as con:
            con.execute(ENTRY, (self.anna, -200, "expense"))
            1 / 0
        self.assertEqual(self.owners(self.anna), [self.anna])

    def test_deleting_an_account_removes_everything_it_owned(self):
        with db.transaction() as con:
            con.execute("INSERT INTO tokens(hash, user_id, purpose, expires_at) VALUES ('h', %s, 'reset', now())", (self.anna,))
            con.execute("INSERT INTO two_factor(user_id, secret, last_step) VALUES (%s, 'x', 1)", (self.anna,))
            con.execute("INSERT INTO recovery_codes(hash, user_id) VALUES ('r', %s)", (self.anna,))
            con.execute("INSERT INTO pending_logins(token_hash, user_id, password_hash, expires_at) VALUES ('p', %s, 'x', now())", (self.anna,))
            device = self.add_device(con, self.anna)
            con.execute("INSERT INTO sessions(token_hash, user_id, created_at, last_seen, device_id) VALUES ('s', %s, now(), now(), %s)",
                        (self.anna, device))
            con.execute("DELETE FROM users WHERE id = %s", (self.anna,))
        for table in ("entries", "tokens", "sessions", "two_factor", "recovery_codes", "pending_logins", "devices"):
            self.assertEqual(self.admin(f"SELECT count(*) FROM {table} WHERE user_id = %s", self.anna), [(0,)], table)
        self.assertEqual(self.owners(self.boris), [self.boris])


class RightsTests(DatabaseTestCase):
    def test_the_app_cannot_go_around_the_rules(self):
        for query in ("SELECT * FROM ownerless_entries", "INSERT INTO ownerless_entries(id) VALUES (1)",
                      "CREATE TABLE mine(x int)", "ALTER TABLE entries DISABLE ROW LEVEL SECURITY", "DROP TABLE entries",
                      "TRUNCATE entries", "DROP POLICY own_entries ON entries", "SET ROLE ledger_owner",
                      "DELETE FROM schema_migrations", "CREATE TEMP TABLE t(x int)"):
            with self.subTest(query=query), self.assertRaises(psycopg.Error) as refused, db.transaction(self.anna) as con:
                con.execute(query)
            self.assertIn(type(refused.exception), (errors.InsufficientPrivilege,), query)

    def test_backups_read_everything_and_change_nothing(self):
        with psycopg.connect(pg.url("ledger_backup", NAME)) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM entries").fetchone(), (2,))
            con.execute("SELECT count(*) FROM ownerless_entries")
        for query in ("DELETE FROM entries", "INSERT INTO rate_events VALUES ('a', 'b', now())", "CREATE TABLE mine(x int)"):
            with self.subTest(query=query), self.assertRaises((errors.InsufficientPrivilege, errors.ReadOnlySqlTransaction)), \
                    psycopg.connect(pg.url("ledger_backup", NAME)) as con:
                con.execute("SET TRANSACTION READ WRITE")
                con.execute(query)

    def test_no_query_may_run_for_long(self):
        with db.transaction() as con:
            self.assertEqual(con.execute("SHOW statement_timeout").fetchone()["statement_timeout"], "5s")
            self.assertEqual(con.execute("SHOW idle_in_transaction_session_timeout").fetchone()["idle_in_transaction_session_timeout"], "10s")


class RowRulesTests(DatabaseTestCase):
    def test_entries(self):
        for amount, kind in ((0, "expense"), (100, "expense"), (-100, "income"), (0, "income"), (-100, "hack"), (None, "expense"), (-100, None)):
            with self.subTest(amount=amount, kind=kind), self.assertRaises(psycopg.IntegrityError), db.transaction(self.anna) as con:
                con.execute(ENTRY, (self.anna, amount, kind))
        with db.transaction(self.anna) as con:
            con.execute(ENTRY, (self.anna, 10**15, "income"))  # no upper limit here
        with self.assertRaises(psycopg.IntegrityError), psycopg.connect(pg.admin_url(NAME)) as con:
            con.execute(ENTRY, (999, -100, "expense"))  # nobody has this id

    def test_emails_are_unique_and_lowercase(self):
        for email in ("anna@vsteschenko.me", "Carl@vsteschenko.me", None):
            with self.subTest(email=email), self.assertRaises(psycopg.IntegrityError), db.transaction() as con:
                con.execute("INSERT INTO users(email, password_hash) VALUES (%s, 'x')", (email,))

    def test_one_code_per_person_and_purpose(self):
        add = "INSERT INTO tokens(hash, user_id, purpose, expires_at) VALUES (%s, %s, %s, now())"
        with db.transaction() as con:
            con.execute(add, ("1", self.anna, "reset"))
            con.execute(add, ("2", self.anna, "delete"))
        for values in (("3", self.anna, "reset"), ("1", self.boris, "reset"), ("4", self.anna, "other")):
            with self.subTest(values=values), self.assertRaises(psycopg.IntegrityError), db.transaction() as con:
                con.execute(add, values)

    def test_a_device_takes_its_sessions_with_it(self):
        add = "INSERT INTO sessions(token_hash, user_id, created_at, last_seen, device_id) VALUES (%s, %s, now(), now(), %s)"
        with db.transaction() as con:
            device = self.add_device(con, self.anna)
            self.add_device(con, self.boris)  # two people on one browser
            con.execute(add, ("1", self.anna, device))
            con.execute(add, ("2", self.anna, None))  # from the version before devices
            con.execute("DELETE FROM devices WHERE id = %s", (device,))
        self.assertEqual(self.admin("SELECT token_hash FROM sessions"), [("2",)])
        with self.assertRaises(psycopg.IntegrityError), db.transaction() as con:
            self.add_device(con, self.boris)

    def test_letter_case_is_known_for_all_alphabets(self):
        with db.transaction() as con:
            self.assertEqual(list(con.execute("SELECT 'Łódź' ILIKE 'łódź' AS a, 'Пятёрочка' ILIKE 'пятёрочка' AS b").fetchone().values()),
                             [True, True])


class MigrateTests(unittest.TestCase):
    def setUp(self):
        self.name = f"{pg.DATABASE}_migrate"
        pg.create_database(self.name)
        self.addCleanup(pg.drop_database, self.name)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.write("0001_a.sql", "CREATE TABLE a(x int);")
        self.write("0002_b.sql", "CREATE TABLE b(x int); INSERT INTO b VALUES (1);")

    def write(self, name, text):
        (self.folder / name).write_text(text)

    def migrate(self, **options):
        with psycopg.connect(pg.url("ledger_owner", self.name)) as con:
            return migrate.migrate(con, self.folder, **options)

    def tables(self):
        with psycopg.connect(pg.admin_url(self.name)) as con:
            return [row[0] for row in con.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")]

    def test_runs_each_file_once(self):
        self.assertEqual(self.migrate(), ["0001_a.sql", "0002_b.sql"])
        self.assertEqual(self.migrate(), [])
        self.write("0003_c.sql", "CREATE TABLE c(x int);")
        self.assertEqual(self.migrate(), ["0003_c.sql"])
        self.assertEqual(self.tables(), ["a", "b", "c", "schema_migrations"])

    def test_check_leaves_nothing_behind(self):
        self.assertEqual(self.migrate(check=True), ["0001_a.sql", "0002_b.sql"])
        self.assertEqual(self.tables(), [])

    def test_a_broken_file_changes_nothing(self):
        self.write("0002_b.sql", "CREATE TABLE b(x int); CREATE TABLE b(x int);")
        with self.assertRaisesRegex(migrate.MigrationError, "0002_b.sql: DuplicateTable"):
            self.migrate(check=True)
        self.assertEqual(self.tables(), [])
        with self.assertRaisesRegex(migrate.MigrationError, "0002_b.sql: DuplicateTable"):
            self.migrate()
        self.assertEqual(self.tables(), ["a", "schema_migrations"])
        self.write("0002_b.sql", "CREATE TABLE b(x int);")
        self.assertEqual(self.migrate(), ["0002_b.sql"])

    def test_an_error_does_not_show_what_is_in_a_row(self):
        """The output of a deploy is public on GitHub, and PostgreSQL quotes the whole row."""
        self.write("0002_b.sql", "CREATE TABLE b(x text CONSTRAINT short CHECK (length(x) < 3)); INSERT INTO b VALUES ('Secret clinic');")
        result = subprocess.run([sys.executable, "-c", "import sys, migrate; from pathlib import Path; "
                                 "migrate.FOLDER = Path(sys.argv[1]); sys.exit(migrate.main([]))", str(self.folder)], cwd=pg.ROOT,
                                env={**os.environ, "DATABASE_URL": pg.url("ledger_owner", self.name)}, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("0002_b.sql: CheckViolation, table b, rule short", result.stderr)
        self.assertNotIn("Secret", result.stdout + result.stderr)

    def test_an_old_file_must_not_change(self):
        self.migrate()
        self.write("0001_a.sql", "CREATE TABLE a(x bigint);")
        with self.assertRaisesRegex(migrate.MigrationError, "0001_a.sql"):
            self.migrate()

    def test_an_unknown_migration_in_the_database_is_fine(self):
        """The previous version of the app is put back after a newer one already changed the database."""
        self.migrate()
        (self.folder / "0002_b.sql").unlink()
        self.assertEqual(self.migrate(), [])

    def test_refuses_a_database_that_knows_only_english_letters(self):
        name = f"{pg.DATABASE}_ascii"
        with psycopg.connect(pg.admin_url(), autocommit=True) as con:
            con.execute(f'CREATE DATABASE "{name}" TEMPLATE template0 ENCODING \'UTF8\' LC_COLLATE \'C\' LC_CTYPE \'C\'')
        self.addCleanup(pg.drop_database, name)
        with psycopg.connect(pg.admin_url(name)) as con, self.assertRaisesRegex(migrate.MigrationError, "LC_CTYPE"):
            migrate.migrate(con, self.folder)
