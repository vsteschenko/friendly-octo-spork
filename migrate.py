"""Bring the database in $DATABASE_URL up to date with the files in migrations/.

    python migrate.py           run the files that have not run yet
    python migrate.py --check   run them and undo everything, to see whether they would work

Runs as ledger_owner while deploying, never in the app. If a new version has to be taken back,
the previous one runs on the changed tables, so a migration must leave it working.
"""
import hashlib
import os
import sys
from pathlib import Path

import psycopg

FOLDER = Path(__file__).parent / "migrations"


class MigrationError(Exception):
    """The database was left as it was."""


def migrate(con, folder=FOLDER, check=False):
    """Returns the names of the files that ran. Each file is one transaction: all of it or nothing."""
    con.execute("SELECT pg_advisory_lock(7401)")  # two deploys at once: the second one waits
    if not con.execute("SELECT 'Łódź' ILIKE 'łódź'").fetchone()[0]:
        con.rollback()
        raise MigrationError("This database does not know upper and lower case. Create it with LC_CTYPE 'C.UTF-8'.")
    try:
        con.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
            name text PRIMARY KEY, sha256 text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())""")
        done = dict(con.execute("SELECT name, sha256 FROM schema_migrations").fetchall())
        ran = []
        for path in sorted(folder.glob("[0-9]*.sql")):
            text = path.read_text()
            digest = hashlib.sha256(text.encode()).hexdigest()
            if path.name in done:
                if done[path.name] != digest:
                    raise MigrationError(f"{path.name} changed after it ran. Put it back and add a new file instead.")
                continue
            con.execute(text)
            con.execute("INSERT INTO schema_migrations(name, sha256) VALUES (%s, %s)", (path.name, digest))
            if not check:
                con.commit()
            ran.append(path.name)
        if check:
            con.rollback()
        else:
            con.commit()
        return ran
    except BaseException:
        con.rollback()
        raise


if __name__ == "__main__":
    checking = "--check" in sys.argv
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=10) as connection:
        names = migrate(connection, check=checking)
    print(f"{'Would run' if checking else 'Ran'}: {', '.join(names)}" if names else "The database is up to date")
