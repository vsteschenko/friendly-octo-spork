"""Signed-in browsers. The cookie holds a random secret, everything else is here, so signing out really ends it."""
from datetime import datetime, timedelta, timezone

from store.db import transaction
from tokens import generate_token, hash_token

IDLE_LIMIT = timedelta(minutes=30)
TOTAL_LIMIT = timedelta(hours=8)


def start(user_id, password_hash, device_id):
    """Returns the secret for the browser's cookie, or None if the password is not the one that was checked any more."""
    now = datetime.now(timezone.utc)
    token = generate_token()
    with transaction() as con:
        # Waits for a password change that is being saved right now, and makes a later one wait
        if not con.execute("SELECT 1 FROM users WHERE id = %s AND password_hash = %s FOR SHARE", (user_id, password_hash)).fetchone():
            return None
        con.execute("DELETE FROM sessions WHERE last_seen < %s OR created_at < %s", (now - IDLE_LIMIT, now - TOTAL_LIMIT))
        con.execute("INSERT INTO sessions(token_hash, user_id, created_at, last_seen, device_id) VALUES (%s, %s, %s, %s, %s)",
                    (hash_token(token), user_id, now, now, device_id))
    return token


def find(token):
    """Whose session it is: user_id, email and device_id. None if it ended, or if this person has no second step yet.
    Sessions without a device come from the version before the second step, should it have to run again."""
    now = datetime.now(timezone.utc)
    key = hash_token(token)
    with transaction() as con:
        row = con.execute("""SELECT s.user_id, u.email, s.device_id, s.last_seen
                             FROM sessions s JOIN users u ON u.id = s.user_id JOIN two_factor t ON t.user_id = s.user_id
                             WHERE s.token_hash = %s AND s.device_id IS NOT NULL AND s.last_seen >= %s AND s.created_at >= %s""",
                          (key, now - IDLE_LIMIT, now - TOTAL_LIMIT)).fetchone()
        if row and now - row["last_seen"] > timedelta(minutes=1):
            con.execute("UPDATE sessions SET last_seen = %s WHERE token_hash = %s", (now, key))
            con.execute("UPDATE devices SET last_seen = %s WHERE id = %s", (now, row["device_id"]))
    return row


def end(token):
    with transaction() as con:
        con.execute("DELETE FROM sessions WHERE token_hash = %s", (hash_token(token),))


def end_all(con, user_id):
    con.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
