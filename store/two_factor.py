"""Who has an authenticator app, and their recovery codes."""
import time

from store import sessions
from store.db import transaction
from utils import two_factor


def is_on(user_id):
    with transaction() as con:
        return con.execute("SELECT 1 FROM two_factor WHERE user_id = %s", (user_id,)).fetchone() is not None


def check_key():
    """Raises CryptoError if TWO_FACTOR_KEY is not the one the secrets were stored with."""
    with transaction() as con:
        row = con.execute("SELECT user_id, secret FROM two_factor ORDER BY created_at LIMIT 1").fetchone()
    if row:
        two_factor.decrypt(row["secret"], row["user_id"])


def turn_on(user_id, password_hash, secret, step, replace=False):
    """Returns the new recovery codes; only their hashes are stored. Signs out everywhere and forgets
    the known devices: their permission came from the earlier phone.
    `step` belongs to the code that was typed to prove that the app works, so that code can't be used again.
    Returns None if the password is not the one that was checked any more, or if there already is an authenticator
    and this is not meant to replace it: someone else who knows the password may have been faster."""
    with transaction() as con:
        if not con.execute("SELECT 1 FROM users WHERE id = %s AND password_hash = %s FOR SHARE", (user_id, password_hash)).fetchone():
            return None
        if con.execute("""
                INSERT INTO two_factor(user_id, secret, last_step) VALUES (%s, %s, %s)
                ON CONFLICT (user_id) DO UPDATE SET secret = excluded.secret, last_step = excluded.last_step, created_at = now()
                WHERE %s
                """, (user_id, two_factor.encrypt(secret, user_id), step, replace)).rowcount != 1:
            return None
        for table in ("pending_logins", "devices"):
            con.execute(f"DELETE FROM {table} WHERE user_id = %s", (user_id,))
        sessions.end_all(con, user_id)
        return _new_recovery_codes(con, user_id)


def use_code(user_id, code):
    """True if the code is right and was not used before."""
    with transaction() as con:
        row = con.execute("SELECT secret FROM two_factor WHERE user_id = %s", (user_id,)).fetchone()
        if not row:
            return False
        step = two_factor.matching_step(two_factor.decrypt(row["secret"], user_id), code, time.time())
        # Two requests with the same code: the second one waits here and then finds a newer last_step.
        # The secret is compared too, in case a new authenticator was set up in between.
        return step is not None and con.execute(
            "UPDATE two_factor SET last_step = %s WHERE user_id = %s AND last_step < %s AND secret = %s",
            (step, user_id, step, row["secret"])).rowcount == 1


def use_recovery_code(user_id, code):
    """How many codes are left, or None if this one is wrong or used."""
    with transaction() as con:
        if con.execute("DELETE FROM recovery_codes WHERE user_id = %s AND hash = %s",
                       (user_id, two_factor.hash_recovery_code(code))).rowcount != 1:
            return None
        return con.execute("SELECT count(*) AS left FROM recovery_codes WHERE user_id = %s", (user_id,)).fetchone()["left"]


def recovery_codes_left(user_id):
    with transaction() as con:
        return con.execute("SELECT count(*) AS left FROM recovery_codes WHERE user_id = %s", (user_id,)).fetchone()["left"]


def _new_recovery_codes(con, user_id):
    codes = two_factor.new_recovery_codes()
    con.execute("DELETE FROM recovery_codes WHERE user_id = %s", (user_id,))
    con.cursor().executemany("INSERT INTO recovery_codes(hash, user_id) VALUES (%s, %s)",
                             [(two_factor.hash_recovery_code(code), user_id) for code in codes])
    return codes


def replace_recovery_codes(user_id):
    with transaction() as con:
        # Two requests at once: one after the other, so that only one list stays valid
        con.execute("SELECT 1 FROM two_factor WHERE user_id = %s FOR UPDATE", (user_id,))
        return _new_recovery_codes(con, user_id)


def turn_off(user_id):
    """For a lost phone. Also forgets the devices and signs out everywhere. Entries and the password stay."""
    with transaction() as con:
        for table in ("two_factor", "recovery_codes", "pending_logins", "devices"):
            con.execute(f"DELETE FROM {table} WHERE user_id = %s", (user_id,))
        sessions.end_all(con, user_id)
