"""A PostgreSQL server for the tests.

Uses the one in TEST_DATABASE_URL (an administrator's address, for example
"host=127.0.0.1 user=postgres"), or starts a temporary one from the installed programs.
"""
import atexit
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).parent.parent
DATABASE = f"ledger_test_{os.getpid()}"
_admin = None


def _start_server():
    if not shutil.which("initdb"):
        raise RuntimeError("The tests need PostgreSQL: install version 14 or set TEST_DATABASE_URL")
    folder = tempfile.mkdtemp(prefix="ledger-pg-", dir="/tmp")  # the path of a socket must be short
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    subprocess.run(["initdb", "-D", f"{folder}/data", "-U", "postgres", "-A", "trust", "-E", "UTF8", "--no-sync"],
                   check=True, capture_output=True)
    options = f"-c listen_addresses='' -c unix_socket_directories={folder} -c fsync=off -c max_connections=30"
    pg_ctl = ["pg_ctl", "-D", f"{folder}/data", "-l", f"{folder}/log", "-w"]
    subprocess.run([*pg_ctl, "-o", options, "start"], check=True, capture_output=True)
    atexit.register(subprocess.run, [*pg_ctl, "-m", "immediate", "stop"], capture_output=True)
    return f"host={folder} user=postgres"


def admin_url(database="postgres"):
    global _admin
    if _admin is None:
        _admin = os.getenv("TEST_DATABASE_URL") or _start_server()
    return make_conninfo(_admin, dbname=database)


def url(role="ledger_app", database=DATABASE):
    return make_conninfo(admin_url(database), user=role)


def create_database(name=DATABASE):
    """An empty database, set up the way the server does it."""
    with psycopg.connect(admin_url(), autocommit=True) as con:
        locales = [row[0] for row in con.execute("SELECT collname FROM pg_collation WHERE collname ~* '^(C|en_US)\\.utf-?8$'")]
        locale = next(name for name in ("C.UTF-8", "C.utf8", "en_US.UTF-8", "en_US.utf8") if name in locales)
        con.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE {}")
                    .format(sql.Identifier(name), locale))
    atexit.register(drop_database, name)
    with psycopg.connect(admin_url(name), autocommit=True) as con:
        con.execute((ROOT / "migrations/roles.sql").read_text())


def drop_database(name):
    with psycopg.connect(admin_url(), autocommit=True) as con:
        con.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def empty(name=DATABASE):
    """Remove all rows; ids start at 1 again."""
    with psycopg.connect(admin_url(name), autocommit=True) as con:
        tables = [row[0] for row in con.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename != 'schema_migrations'")]
        con.execute(sql.SQL("TRUNCATE {} RESTART IDENTITY CASCADE").format(sql.SQL(", ").join(map(sql.Identifier, tables))))
