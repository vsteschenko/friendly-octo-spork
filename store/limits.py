"""Counters that slow down password guessing and email flooding."""
from datetime import datetime, timedelta, timezone

from store.db import transaction


def login_blocked(email, ip):
    """Block login when one client keeps failing.

    Limits are mainly per (email, IP) pair and per IP. A tight per-email limit
    would let anyone lock a user out by typing wrong passwords for their address,
    so the per-email cap is loose (100/hour): it only stops a guessing attack
    spread over many IPs.
    """
    now = datetime.now(timezone.utc)
    with transaction() as con:
        pair = con.execute("SELECT count(*) AS n FROM login_attempts WHERE NOT success AND attempted_at >= %s AND email = %s AND ip = %s",
                           (now - timedelta(minutes=5), email, ip)).fetchone()["n"]
        from_ip = con.execute("SELECT count(*) AS n FROM login_attempts WHERE NOT success AND attempted_at >= %s AND ip = %s",
                              (now - timedelta(minutes=15), ip)).fetchone()["n"]
        for_email = con.execute("SELECT count(*) AS n FROM login_attempts WHERE NOT success AND attempted_at >= %s AND email = %s",
                                (now - timedelta(hours=1), email)).fetchone()["n"]
    return pair >= 5 or from_ip >= 20 or for_email >= 100


def record_login(email, ip, success):
    now = datetime.now(timezone.utc)
    with transaction() as con:
        con.execute("INSERT INTO login_attempts(email, ip, attempted_at, success) VALUES (%s, %s, %s, %s)",
                    (email[:254], ip, now, success))
        # Housekeeping: nothing reads attempts older than 30 days.
        con.execute("DELETE FROM login_attempts WHERE attempted_at < %s", (now - timedelta(days=30),))


def _count(con, action, key, since):
    return con.execute("SELECT count(*) AS n FROM rate_events WHERE action = %s AND key = %s AND happened_at >= %s",
                       (action, key, since)).fetchone()["n"]


def is_over(action, key, limit, window_seconds):
    """Same check as hit, without counting an event."""
    with transaction() as con:
        return _count(con, action, key, datetime.now(timezone.utc) - timedelta(seconds=window_seconds)) >= limit


def hit(action, key, limit, window_seconds):
    """Count one event for (action, key). Returns True if the limit was already reached.

    Blocked attempts are not counted, so a limit always clears after `window_seconds`.
    """
    now = datetime.now(timezone.utc)
    with transaction() as con:
        # Requests at the same moment take turns, so they can't all see "one left".
        con.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{action} {key}",))
        if _count(con, action, key, now - timedelta(seconds=window_seconds)) >= limit:
            return True
        con.execute("INSERT INTO rate_events(action, key, happened_at) VALUES (%s, %s, %s)", (action, key, now))
        # Housekeeping: nothing uses events older than 2 days.
        con.execute("DELETE FROM rate_events WHERE happened_at < %s", (now - timedelta(days=2),))
    return False


def undo(action, key):
    """Take back the last event: it turned out not to be one that counts."""
    with transaction() as con:
        con.execute("""DELETE FROM rate_events WHERE ctid = (SELECT ctid FROM rate_events WHERE action = %s AND key = %s
                       ORDER BY happened_at DESC LIMIT 1)""", (action, key))
