import os
import sys

# Settings must exist before the app is imported.
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("BCRYPT_ROUNDS", "4")  # fast hashing in tests
os.environ.setdefault("FLASK_ENV", "development")

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import psycopg  # noqa: E402

import migrate  # noqa: E402
from tests import pg  # noqa: E402

pg.create_database()
with psycopg.connect(pg.url("ledger_owner")) as con:
    migrate.migrate(con)
os.environ["DATABASE_URL"] = pg.url()  # the app connects with the same few rights as on the server
