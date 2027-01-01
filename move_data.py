"""The one-time move of all rows from the old SQLite file to PostgreSQL.

    python move_data.py copy OLD.db       everything or nothing, only into an empty database
    python move_data.py compare OLD.db    reads both sides again and compares every field

$DATABASE_URL is the new database, as ledger_owner. OLD.db is opened read-only. Prints only counts
and ids, never what is in the rows. Can be deleted once the move is done.
"""
import os
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg import sql

OLD_COLUMNS = {
    "users": {"id", "email", "password", "is_verified", "verification_token", "verification_token_expires_at",
              "reset_token", "reset_token_expires_at", "delete_token", "delete_token_expires_at"},
    "transactions": {"id", "user_id", "amount_cents", "timestamp", "category", "type", "place", "comment"},
    "login_attempts": {"email", "ip", "timestamp", "success"},
    "sessions": {"token_hash", "user_id", "created_at", "last_seen"},
    "rate_events": {"action", "key", "timestamp"},
}
CODES = {"verify": "verification_token", "reset": "reset_token", "delete": "delete_token"}
NEW_TABLES = ("users", "tokens", "entries", "ownerless_entries", "sessions", "login_attempts", "rate_events")


class Refused(Exception):
    """Something in the old file that can't be moved unchanged. Nothing was saved."""


def open_old(path):
    con = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    # Broken letters must not stop the reading before we know in which row they are
    con.text_factory = lambda value: value.decode("utf-8", "surrogateescape")
    con.execute("BEGIN")  # one moment in time, even if Ledger is still writing
    return con


def check_old(old):
    """Refuse a file that is damaged or has anything this script doesn't know about."""
    if [row[0] for row in old.execute("PRAGMA integrity_check")] != ["ok"]:
        raise Refused("The old file is damaged")
    tables = {row[0] for row in old.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name != 'sqlite_sequence'")}
    if tables != set(OLD_COLUMNS):
        raise Refused(f"Unexpected tables: {', '.join(sorted(tables ^ set(OLD_COLUMNS)))}")
    for table, expected in OLD_COLUMNS.items():
        columns = {row["name"] for row in old.execute(f"PRAGMA table_info({table})")}
        if table == "login_attempts":
            columns.discard("id")  # only older files have it, and nothing ever used it
        if columns != expected:
            raise Refused(f"Unexpected columns in {table}: {', '.join(sorted(columns ^ expected))}")


# ---------------------------------------------------------------- copy

def _utc(text):
    """The old app wrote the server's clock, which is UTC, without saying so."""
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def _clock(text):
    value = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    if str(value) != text:
        raise ValueError("another way to write the time")
    return value


def _password(value):
    return value.decode("ascii") if isinstance(value, bytes) else value


def _yes_or_no(value):
    if value not in (0, 1):
        raise ValueError("neither 0 nor 1")
    return bool(value)


def _works(expires_at, now):
    """The rule of the old app: a code without a readable time has expired."""
    try:
        return _utc(expires_at) >= now
    except (TypeError, ValueError):
        return False


def copy(old, new):
    check_old(old)
    new.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(sql.SQL(", ").join(map(sql.Identifier, NEW_TABLES))))
    for table in NEW_TABLES:
        if new.execute(sql.SQL("SELECT EXISTS (SELECT FROM {})").format(sql.Identifier(table))).fetchone()[0]:
            raise Refused(f"The new database is not empty: {table} has rows")

    now = datetime.now(timezone.utc)
    counts = Counter()

    def insert(table, source, number, make_row):
        """Names the row if Python or the rules of the new tables refuse it."""
        try:
            row = make_row()
            if any(isinstance(value, bytes) for value in row.values()):
                raise ValueError("bytes instead of text")
            new.execute(sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, row)),
                sql.SQL(", ").join(sql.Placeholder() * len(row))), list(row.values()))
        except psycopg.OperationalError:
            raise  # the connection, not the row
        except (psycopg.Error, TypeError, ValueError) as error:
            rule = getattr(getattr(error, "diag", None), "constraint_name", None)
            raise Refused(f"{source} {number}: {rule or type(error).__name__}") from None
        counts[table] += 1

    people = set()
    for user in old.execute("SELECT * FROM users ORDER BY id").fetchall():
        people.add(user["id"])
        insert("users", "users", user["id"], lambda: {
            "id": user["id"], "email": user["email"], "password_hash": _password(user["password"]),
            "is_verified": _yes_or_no(user["is_verified"])})
        for purpose, column in CODES.items():
            if user[column] is None:
                continue
            if _works(user[f"{column}_expires_at"], now):
                insert("tokens", "users", user["id"], lambda: {
                    "hash": user[column], "user_id": user["id"], "purpose": purpose,
                    "expires_at": _utc(user[f"{column}_expires_at"])})
            else:
                counts["expired"] += 1

    for entry in old.execute("SELECT * FROM transactions ORDER BY id").fetchall():
        same = {name: entry[name] for name in ("id", "user_id", "amount_cents", "category", "type", "place", "comment")}
        if entry["user_id"] in people:
            insert("entries", "transactions", entry["id"], lambda: {**same, "occurred_at": _clock(entry["timestamp"])})
        else:
            insert("ownerless_entries", "transactions", entry["id"], lambda: {**same, "timestamp": entry["timestamp"]})

    for row in old.execute("SELECT rowid AS number, * FROM sessions").fetchall():
        if row["user_id"] not in people:
            counts["ownerless sessions"] += 1
            continue
        insert("sessions", "sessions", row["number"], lambda: {
            "token_hash": row["token_hash"], "user_id": row["user_id"],
            "created_at": _utc(row["created_at"]), "last_seen": _utc(row["last_seen"])})
    for row in old.execute("SELECT rowid AS number, * FROM login_attempts ORDER BY rowid").fetchall():
        insert("login_attempts", "login_attempts", row["number"], lambda: {
            "email": row["email"], "ip": row["ip"], "attempted_at": _utc(row["timestamp"]), "success": _yes_or_no(row["success"])})
    for row in old.execute("SELECT rowid AS number, * FROM rate_events ORDER BY rowid").fetchall():
        insert("rate_events", "rate_events", row["number"], lambda: {
            "action": row["action"], "key": row["key"], "happened_at": _utc(row["timestamp"])})

    # An id that was ever used, also by a deleted row, is not given out again
    for table, old_table in (("users", "users"), ("entries", "transactions")):
        new.execute(sql.SQL("ALTER TABLE {} ALTER COLUMN id RESTART WITH {}").format(
            sql.Identifier(table), sql.Literal(highest_id(old, old_table) + 1)))

    for table in NEW_TABLES:
        print(f"{table}: {counts[table]}")
    print(f"Left behind: {counts['expired']} codes that no longer work, {counts['ownerless sessions']} sessions without an account")


def highest_id(old, table):
    return old.execute(f"""SELECT max(coalesce((SELECT max(id) FROM {table}), 0),
                                      coalesce((SELECT max(seq) FROM sqlite_sequence WHERE name = ?), 0))""", (table,)).fetchone()[0]


# ---------------------------------------------------------------- compare
# On purpose shares no conversions with copy: here the new rows are turned back into what the old app wrote.

def _as_text(value):
    return value.decode("ascii") if isinstance(value, bytes) else value


def _old_time(text):
    """Six digits after the second; the old app left them out when they were zero."""
    date, _, clock = text.replace("T", " ").partition(" ")
    clock, _, fraction = clock.partition(".")
    return f"{date} {clock}.{fraction:0<6}"


def _rows(con, query, *args):
    return Counter(tuple(row) for row in con.execute(query, *args))


def compare(old, new):
    """Returns True if nothing differs."""
    check_old(old)
    new.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    new.execute("SET LOCAL TIME ZONE 'UTC'")
    new.execute("SET LOCAL DateStyle = 'ISO'")
    stamp = "to_char({}, 'YYYY-MM-DD HH24:MI:SS.US')"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")

    users = old.execute("SELECT * FROM users").fetchall()
    pairs = {
        "users": (Counter((u["id"], u["email"], _as_text(u["password"]), u["is_verified"]) for u in users),
                  _rows(new, "SELECT id, email, password_hash, is_verified::int FROM users")),
        "entries": (_rows(old, """SELECT id, user_id, amount_cents, timestamp || '.000000', category, type, place, comment
                                  FROM transactions WHERE user_id IN (SELECT id FROM users)"""),
                    _rows(new, f"""SELECT id, user_id, amount_cents, {stamp.format('occurred_at')}, category, type, place, comment
                                   FROM entries""")),
        "ownerless_entries": (_rows(old, """SELECT id, user_id, amount_cents, timestamp, category, type, place, comment FROM transactions
                                            WHERE user_id IS NULL OR user_id NOT IN (SELECT id FROM users)"""),
                              _rows(new, """SELECT id, user_id, amount_cents, "timestamp", category, type, place, comment
                                            FROM ownerless_entries""")),
        "sessions": (Counter((r[0], r[1], _old_time(r[2]), _old_time(r[3])) for r in old.execute(
                         "SELECT token_hash, user_id, created_at, last_seen FROM sessions WHERE user_id IN (SELECT id FROM users)")),
                     _rows(new, f"SELECT token_hash, user_id, {stamp.format('created_at')}, {stamp.format('last_seen')} FROM sessions")),
        "login_attempts": (Counter((r[0], r[1], _old_time(r[2]), r[3]) for r in old.execute(
                               "SELECT email, ip, timestamp, success FROM login_attempts")),
                           _rows(new, f"SELECT email, ip, {stamp.format('attempted_at')}, success::int FROM login_attempts")),
        "rate_events": (Counter((r[0], r[1], _old_time(r[2])) for r in old.execute("SELECT action, key, timestamp FROM rate_events")),
                        _rows(new, f"SELECT action, key, {stamp.format('happened_at')} FROM rate_events")),
    }
    # A code may have run out since the copy, so codes that are out of time may be on either side or not
    codes = Counter((u[column], u["id"], purpose, _old_time(u[f"{column}_expires_at"])) for u in users
                    for purpose, column in CODES.items() if u[column] is not None and u[f"{column}_expires_at"])
    moved = _rows(new, f"SELECT hash, user_id, purpose, {stamp.format('expires_at')} FROM tokens")
    pairs["tokens"] = (Counter(code for code in codes if code[3] >= now or code in moved), moved)

    same = True
    for table, (before, after) in pairs.items():
        missing, extra = (before - after).total(), (after - before).total()
        if missing or extra:
            same = False
            print(f"DIFFERENT {table}: {before.total()} old, {after.total()} new, {missing} missing or changed, {extra} extra or changed")
        else:
            print(f"{table}: {after.total()} the same")
    for table, old_table in (("users", "users"), ("entries", "transactions")):
        last, used = new.execute(f"SELECT last_value, is_called FROM {table}_id_seq").fetchone()
        if last + used <= highest_id(old, old_table):
            same = False
            print(f"DIFFERENT {table}: new ids would repeat old ones")
    print("No differences" if same else "The two databases are not the same")
    return same


def main(args, url):
    if len(args) != 2 or args[0] not in ("copy", "compare"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        with closing(open_old(args[1])) as old, psycopg.connect(url, connect_timeout=10) as new:
            if args[0] == "compare":
                return 0 if compare(old, new) else 3  # 3 only for real differences, not for other problems
            copy(old, new)
        print("Copied")
        return 0
    except Refused as problem:
        print(f"Stopped. {problem}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ["DATABASE_URL"]))
