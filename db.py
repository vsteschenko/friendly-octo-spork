import math
import os
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from flask import g, current_app

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")


class MigrationError(Exception):
    """The old data can't be converted safely. The database was left as it was."""


def init_db(db):
    """Upgrade an old database and create any missing tables/indexes. Safe to run again."""
    migrate_to_cents(db)
    with open(SCHEMA_PATH) as f:
        db.executescript(f.read())
    db.commit()


def needs_cents(db):
    return "amount" in [row[1] for row in db.execute("PRAGMA table_info(transactions)")]


def old_amount_to_cents(amount):
    """REAL euros -> cents, rounded the way the app has always displayed them."""
    return int(Decimal(f"{amount or 0:.2f}") * 100)


def migrate_to_cents(db):
    """Replace transactions.amount (REAL euros) with amount_cents (whole cents).

    All or nothing: a copy of the database is saved next to it first, and any
    problem rolls everything back. Returns None if there was nothing to do.
    """
    if not needs_cents(db):
        return None
    backup = None
    db.execute("BEGIN IMMEDIATE")  # nobody else can write until this is finished
    try:
        if not needs_cents(db):  # another process did it while we waited
            db.rollback()
            return None
        rows = db.execute("SELECT id, amount FROM transactions").fetchall()
        # Up to 1e12 a REAL still holds cents exactly enough to convert and compare.
        bad = [tx_id for tx_id, amount in rows if amount is not None
               and not (isinstance(amount, (int, float)) and math.isfinite(amount) and abs(amount) <= 1e12)]
        if bad:
            raise MigrationError(f"Unreadable amounts in transactions with id: {bad[:20]}")

        backup = back_up(db)
        db.execute("ALTER TABLE transactions ADD COLUMN amount_cents INTEGER NOT NULL DEFAULT 0 "
                   "CHECK (typeof(amount_cents) = 'integer')")
        db.executemany("UPDATE transactions SET amount_cents = ? WHERE id = ?",
                       [(old_amount_to_cents(amount), tx_id) for tx_id, amount in rows])

        # Compare every row with its old amount before the old column goes away.
        count, wrong = db.execute("""
            SELECT COUNT(*), COALESCE(SUM(ABS(amount_cents - COALESCE(amount, 0) * 100.0) > 0.501), 0)
            FROM transactions""").fetchone()
        if count != len(rows) or wrong:
            raise MigrationError(f"Check failed: {len(rows)} rows before, {count} after, {wrong} wrong amounts")
        rounded = sum(abs(old_amount_to_cents(amount) - (amount or 0) * 100) > 1e-3 for _, amount in rows)

        db.execute("ALTER TABLE transactions DROP COLUMN amount")
        db.commit()
    except BaseException:
        db.rollback()
        if backup:
            os.unlink(backup)
        raise
    return {"rows": len(rows), "rounded": rounded}


def back_up(db):
    """Copy the database file to <name>.before-cents-<time>.db. Returns the path (None if in memory)."""
    path = db.execute("PRAGMA database_list").fetchone()[2]
    if not path:
        return None
    target = f"{os.path.splitext(path)[0]}.before-cents-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
    try:
        with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(target)) as copy:
            shutil.copymode(path, target)  # it holds the same private data
            source.backup(copy)
            if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise MigrationError("The backup copy is damaged")
    except BaseException:
        if os.path.exists(target):
            os.unlink(target)
        raise
    return target


def check_migration(path):
    """Try the migration on a copy in memory. The file is opened read-only."""
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as source, \
            closing(sqlite3.connect(":memory:")) as copy:
        source.backup(copy)
        return migrate_to_cents(copy)


def get_db():
    db = getattr(g, '_database', None)
    if db is None:
        path = current_app.config["DATABASE"]
        db = g._database = sqlite3.connect(path)
        # Cheap (every statement is IF NOT EXISTS) and always correct, even if
        # the database file is replaced while the app is running.
        init_db(db)
    return db
