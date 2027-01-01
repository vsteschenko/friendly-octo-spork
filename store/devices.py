"""Browsers that signed in. Knowing one replaces the code from the phone for a while, never the password."""
import re
from datetime import datetime, timedelta, timezone

from store.db import transaction
from tokens import generate_token, hash_token

REMEMBERED = timedelta(days=30)

BROWSERS = (("Edg", "Edge"), ("OPR/", "Opera"), ("Firefox|FxiOS", "Firefox"), ("Chrome|CriOS", "Chrome"), ("Safari", "Safari"))
SYSTEMS = (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"), ("Mac OS X", "Mac"),
           ("CrOS", "Chromebook"), ("Linux", "Linux"))


def name_from(user_agent):
    """Only the browser and the system, for the person to recognise it. The full text is not stored."""
    def first(names):
        return next((name for pattern, name in names if re.search(pattern, user_agent)), None)
    browser, system = first(BROWSERS), first(SYSTEMS)
    return f"{browser} on {system}" if browser and system else browser or system or "Unknown browser"


def without_code(user_id, token):
    """The id of this browser if this person asked not to be asked for a code here, and that is still valid."""
    with transaction() as con:
        row = con.execute("SELECT id FROM devices WHERE user_id = %s AND token_hash = %s AND code_until > %s",
                          (user_id, hash_token(token), datetime.now(timezone.utc))).fetchone()
    return row and row["id"]


def remember(user_id, token, name, skip_code):
    """After the second step. `token` is the cookie this browser sent. Returns its new value and the id of the device.
    The value changes each time, for everyone who uses this browser, so an earlier copy of the cookie is worth nothing."""
    now = datetime.now(timezone.utc)
    new_token = generate_token()
    with transaction() as con:
        con.execute("UPDATE devices SET token_hash = %s WHERE token_hash = %s", (hash_token(new_token), hash_token(token)))
        row = con.execute("""
            INSERT INTO devices(user_id, token_hash, name, created_at, last_seen, code_until) VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (user_id, token_hash) DO UPDATE
            SET name = excluded.name, last_seen = excluded.last_seen, code_until = excluded.code_until RETURNING id
            """, (user_id, hash_token(new_token), name, now, now, now + REMEMBERED if skip_code else None)).fetchone()
        # Their cookies are gone by now
        con.execute("DELETE FROM devices WHERE user_id = %s AND last_seen < %s", (user_id, now - REMEMBERED))
    return new_token, row["id"]


def of(user_id):
    with transaction() as con:
        return con.execute("SELECT id, name, last_seen, code_until FROM devices WHERE user_id = %s AND last_seen >= %s ORDER BY last_seen DESC, id DESC",
                           (user_id, datetime.now(timezone.utc) - REMEMBERED)).fetchall()


def sign_out(user_id, device_id):
    """Its session ends at once, and it needs a code again."""
    with transaction() as con:
        con.execute("DELETE FROM devices WHERE user_id = %s AND id = %s", (user_id, device_id))


def sign_out_others(user_id, device_id):
    with transaction() as con:
        con.execute("DELETE FROM devices WHERE user_id = %s AND id != %s", (user_id, device_id))
