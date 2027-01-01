"""Accounts and the secret codes sent by email."""
from datetime import datetime, timedelta, timezone

from store import sessions
from store.db import transaction
from tokens import generate_token, hash_token


def _now():
    return datetime.now(timezone.utc)


def by_email(email):
    with transaction() as con:
        return con.execute("SELECT id, email, password_hash, is_verified FROM users WHERE email = %s", (email,)).fetchone()


def _new_code(con, user_id, purpose, hours):
    code = generate_token()
    con.execute("""
        INSERT INTO tokens(hash, user_id, purpose, expires_at) VALUES (%s, %s, %s, %s)
        ON CONFLICT (user_id, purpose) DO UPDATE SET hash = excluded.hash, expires_at = excluded.expires_at
        """, (hash_token(code), user_id, purpose, _now() + timedelta(hours=hours)))
    return code


def new_code(user_id, purpose, hours=1):
    """Returns the code for the email. Only its hash is stored, and the previous code stops working."""
    with transaction() as con:
        return _new_code(con, user_id, purpose, hours)


def by_code(code, purpose):
    """The account this code was sent to, or None if the code is wrong, used or too old."""
    with transaction() as con:
        return con.execute("""
            SELECT u.id, u.email, u.password_hash, u.is_verified FROM users u JOIN tokens t ON t.user_id = u.id
            WHERE t.hash = %s AND t.purpose = %s AND t.expires_at >= %s
            """, (hash_token(code), purpose, _now())).fetchone()


def sign_up(email, password_hash):
    """Returns the code for the confirmation email, or None if a confirmed account already exists."""
    with transaction() as con:
        # Not confirmed yet: the latest signup sets the password and gets a new link. Confirming requires
        # typing that password, so someone who signed up with another person's email can't hijack the account.
        row = con.execute("""
            INSERT INTO users(email, password_hash) VALUES (%s, %s)
            ON CONFLICT (email) DO UPDATE SET password_hash = excluded.password_hash WHERE NOT users.is_verified
            RETURNING id
            """, (email, password_hash)).fetchone()
        return _new_code(con, row["id"], "verify", hours=24) if row else None


def confirm_email(user_id, password_hash):
    """Returns False if someone signed up again with another password while this one was being checked."""
    with transaction() as con:
        if con.execute("UPDATE users SET is_verified = true WHERE id = %s AND password_hash = %s",
                       (user_id, password_hash)).rowcount != 1:
            return False
        con.execute("DELETE FROM tokens WHERE user_id = %s AND purpose = 'verify'", (user_id,))
    return True


def convert_password(user_id, old_hash, new_hash):
    """The same password, stored another way. Returns False if it was changed meanwhile."""
    with transaction() as con:
        return con.execute("UPDATE users SET password_hash = %s WHERE id = %s AND password_hash = %s",
                           (new_hash, user_id, old_hash)).rowcount == 1


def set_password(user_id, old_hash, new_hash):
    """Also signs out everywhere and cancels a reset link that is still waiting in someone's inbox.
    Returns False if the old password was changed meanwhile."""
    with transaction() as con:
        if con.execute("UPDATE users SET password_hash = %s WHERE id = %s AND password_hash = %s",
                       (new_hash, user_id, old_hash)).rowcount != 1:
            return False
        sessions.end_all(con, user_id)
        con.execute("DELETE FROM tokens WHERE user_id = %s AND purpose = 'reset'", (user_id,))
    return True


def _use_code(con, code, purpose):
    row = con.execute("DELETE FROM tokens WHERE hash = %s AND purpose = %s AND expires_at >= %s RETURNING user_id",
                      (hash_token(code), purpose, _now())).fetchone()
    return row and row["user_id"]


def reset_password(code, password_hash):
    """Also signs out everywhere and asks for the code from the phone again on known devices.
    Returns False if the code no longer works."""
    with transaction() as con:
        user_id = _use_code(con, code, "reset")
        if user_id:
            con.execute("UPDATE users SET password_hash = %s WHERE id = %s", (password_hash, user_id))
            con.execute("DELETE FROM devices WHERE user_id = %s", (user_id,))
            sessions.end_all(con, user_id)
        return bool(user_id)


def delete_account(code):
    """Deletes the account with its entries, sessions and codes. Returns its email, or None for a bad code."""
    with transaction() as con:
        user_id = _use_code(con, code, "delete")
        if not user_id:
            return None
        return con.execute("DELETE FROM users WHERE id = %s RETURNING email", (user_id,)).fetchone()["email"]
