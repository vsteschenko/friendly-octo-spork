"""Server-side record of signed-in browsers, so signing out really ends the session."""
from datetime import datetime, timedelta, timezone

from store.db import transaction
from tokens import generate_token, hash_token

IDLE_LIMIT = timedelta(minutes=30)
TOTAL_LIMIT = timedelta(hours=8)


def start(user_id):
    """Returns the secret that goes into the browser's cookie."""
    now = datetime.now(timezone.utc)
    token = generate_token()
    with transaction() as con:
        con.execute("DELETE FROM sessions WHERE last_seen < %s OR created_at < %s", (now - IDLE_LIMIT, now - TOTAL_LIMIT))
        con.execute("INSERT INTO sessions(token_hash, user_id, created_at, last_seen) VALUES (%s, %s, %s, %s)",
                    (hash_token(token), user_id, now, now))
    return token


def is_active(token, user_id):
    if not token:
        return False
    now = datetime.now(timezone.utc)
    key = hash_token(token)
    with transaction() as con:
        row = con.execute("SELECT created_at, last_seen FROM sessions WHERE token_hash = %s AND user_id = %s",
                          (key, user_id)).fetchone()
        if row is None:
            return False
        if now - row["last_seen"] > IDLE_LIMIT or now - row["created_at"] > TOTAL_LIMIT:
            con.execute("DELETE FROM sessions WHERE token_hash = %s", (key,))
            return False
        if now - row["last_seen"] > timedelta(minutes=1):
            con.execute("UPDATE sessions SET last_seen = %s WHERE token_hash = %s", (now, key))
    return True


def end(token):
    if token:
        with transaction() as con:
            con.execute("DELETE FROM sessions WHERE token_hash = %s", (hash_token(token),))


def end_others(user_id, token):
    with transaction() as con:
        con.execute("DELETE FROM sessions WHERE user_id = %s AND token_hash != %s", (user_id, hash_token(token or "")))
