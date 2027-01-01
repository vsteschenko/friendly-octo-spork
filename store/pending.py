"""Logins that passed the password and still wait for the second step. They give access to nothing else."""
from datetime import datetime, timedelta, timezone

from nacl.exceptions import CryptoError

from store.db import transaction
from tokens import generate_token, hash_token
from utils import two_factor

LIMIT = timedelta(minutes=10)
SETUP_LIMIT = timedelta(hours=1)  # finding and installing an app takes a while


def start(user_id, password_hash, new_secret=None):
    """Returns the secret for the browser's cookie, or None if the password is not the one that was checked any more.
    `new_secret` is for someone who has no authenticator yet."""
    now = datetime.now(timezone.utc)
    token = generate_token()
    with transaction() as con:
        if not con.execute("SELECT 1 FROM users WHERE id = %s AND password_hash = %s FOR SHARE", (user_id, password_hash)).fetchone():
            return None
        # Kept for a while after they end, see earlier_secret
        con.execute("DELETE FROM pending_logins WHERE expires_at < %s", (now - timedelta(hours=1),))
        con.execute("INSERT INTO pending_logins(token_hash, user_id, password_hash, new_secret, expires_at) VALUES (%s, %s, %s, %s, %s)",
                    (hash_token(token), user_id, password_hash, new_secret and two_factor.encrypt(new_secret, user_id),
                     now + (SETUP_LIMIT if new_secret else LIMIT)))
    return token


def _open(data, user_id):
    """None if it was encrypted with another TWO_FACTOR_KEY: then the person simply starts again."""
    try:
        return two_factor.decrypt(data, user_id)
    except CryptoError:
        return None


def find(token):
    """Who is signing in: user_id, email, password_hash, new_secret. None if it took too long or the password changed."""
    with transaction() as con:
        row = con.execute("""SELECT p.user_id, u.email, p.password_hash, p.new_secret
                             FROM pending_logins p JOIN users u ON u.id = p.user_id AND u.password_hash = p.password_hash
                             WHERE p.token_hash = %s AND p.expires_at >= %s""",
                          (hash_token(token), datetime.now(timezone.utc))).fetchone()
    if row and row["new_secret"]:
        row["new_secret"] = _open(row["new_secret"], row["user_id"])
        if not row["new_secret"]:
            return None
    return row


def earlier_secret(token, user_id):
    """What this browser already showed this person, so the phone that scanned it stays right after they start again."""
    with transaction() as con:
        row = con.execute("SELECT new_secret FROM pending_logins WHERE token_hash = %s AND user_id = %s",
                          (hash_token(token), user_id)).fetchone()
    return row and row["new_secret"] and _open(row["new_secret"], user_id)


def end(token):
    with transaction() as con:
        con.execute("DELETE FROM pending_logins WHERE token_hash = %s", (hash_token(token),))
