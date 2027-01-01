"""The only way to the database: short transactions on a small pool of connections."""
import os
import threading
from contextlib import contextmanager

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

POOL_SIZE = (1, 5)
WAIT = 5  # seconds for a free connection before giving up

_pool = None
_lock = threading.Lock()


def _get_pool():
    global _pool
    with _lock:
        if _pool is None:
            _pool = ConnectionPool(
                os.environ["DATABASE_URL"], min_size=POOL_SIZE[0], max_size=POOL_SIZE[1], timeout=WAIT, open=True,
                kwargs={"row_factory": dict_row, "connect_timeout": WAIT},
                check=ConnectionPool.check_connection)  # replaces connections that broke when PostgreSQL restarted
        return _pool


def close_pool():
    global _pool
    with _lock:
        if _pool is not None:
            _pool.close()
            _pool = None


@contextmanager
def transaction(user_id=None):
    """A connection for one transaction: saved at the end, undone if anything fails.

    Entries are visible only with a user_id, and only that person's. PostgreSQL forgets it when the
    transaction ends. Don't do slow work (passwords, emails) inside: others wait for the connection.
    """
    with _get_pool().connection() as con:
        if user_id is not None:
            con.execute("SELECT set_config('app.user_id', %s, true)", (str(user_id),))
        yield con
