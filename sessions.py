"""Server-side record of signed-in browsers, so signing out really ends the session."""
from datetime import datetime, timedelta
from db import get_db
from tokens import generate_token, hash_token

IDLE_LIMIT = timedelta(minutes=30)
TOTAL_LIMIT = timedelta(hours=8)


def start_session(user_id):
    now = datetime.now()
    token = generate_token()
    db = get_db()
    db.execute("DELETE FROM sessions WHERE last_seen < ? OR created_at < ?",
               ((now - IDLE_LIMIT).isoformat(), (now - TOTAL_LIMIT).isoformat()))
    db.execute("INSERT INTO sessions(token_hash, user_id, created_at, last_seen) VALUES (?,?,?,?)",
               (hash_token(token), user_id, now.isoformat(), now.isoformat()))
    db.commit()
    return token


def is_session_active(token, user_id):
    if not token:
        return False
    now = datetime.now()
    db = get_db()
    row = db.execute("SELECT created_at, last_seen FROM sessions WHERE token_hash = ? AND user_id = ?",
                     (hash_token(token), user_id)).fetchone()
    if row is None:
        return False
    created_at, last_seen = map(datetime.fromisoformat, row)
    if now - last_seen > IDLE_LIMIT or now - created_at > TOTAL_LIMIT:
        end_session(token)
        return False
    if now - last_seen > timedelta(minutes=1):
        db.execute("UPDATE sessions SET last_seen = ? WHERE token_hash = ?", (now.isoformat(), hash_token(token)))
        db.commit()
    return True


def end_session(token):
    if token:
        db = get_db()
        db.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))
        db.commit()


def end_other_sessions(user_id, token):
    db = get_db()
    db.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (user_id, hash_token(token or "")))
    db.commit()
