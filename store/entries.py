"""One person's income and expenses. The database refuses to show anyone else's (see migrations/0001_start.sql)."""
import re
from datetime import date, datetime, timedelta

from store.db import transaction

COLUMNS = "id, type, category, amount_cents, occurred_at, place, comment"


def _for_pages(rows):
    return [{
        'id': row['id'], 'type': row['type'], 'category': row['category'], 'cents': abs(row['amount_cents']),
        'when': row['occurred_at'], 'place': row['place'] or '', 'comment': row['comment'] or '',
    } for row in rows]


def _days(first, last):
    """From midnight to midnight, for occurred_at >= ... AND occurred_at < ..."""
    return datetime(first.year, first.month, first.day), datetime(last.year, last.month, last.day) + timedelta(days=1)


def between(user_id, first, last):
    """All entries of these days, newest first."""
    with transaction(user_id) as con:
        return _for_pages(con.execute(f"""
            SELECT {COLUMNS} FROM entries
            WHERE user_id = %s AND occurred_at >= %s AND occurred_at < %s
            ORDER BY occurred_at DESC, id DESC
            """, (user_id, *_days(first, last))))


def year_totals(user_id, year):
    """Added up by the database: {(month, type): cents} and the categories, biggest total first."""
    where = (user_id, *_days(date(year, 1, 1), date(year, 12, 31)))
    with transaction(user_id) as con:
        months = con.execute("""
            SELECT extract(month FROM occurred_at)::int AS month, type, sum(abs(amount_cents))::bigint AS total
            FROM entries WHERE user_id = %s AND occurred_at >= %s AND occurred_at < %s GROUP BY 1, 2
            """, where).fetchall()
        # Equal totals: the category with the newest entry first, as on the month page.
        categories = con.execute("""
            SELECT type, category, sum(abs(amount_cents))::bigint AS total
            FROM entries WHERE user_id = %s AND occurred_at >= %s AND occurred_at < %s GROUP BY type, category
            ORDER BY total DESC, max(occurred_at) DESC, (array_agg(id ORDER BY occurred_at DESC, id DESC))[1] DESC
            """, where).fetchall()
    return {(row['month'], row['type']): row['total'] for row in months}, categories


def in_category(user_id, year, tx_type, category):
    """Oldest first."""
    with transaction(user_id) as con:
        return con.execute("""
            SELECT amount_cents, occurred_at, category, place FROM entries
            WHERE user_id = %s AND type = %s AND category = %s AND occurred_at >= %s AND occurred_at < %s
            ORDER BY occurred_at, id
            """, (user_id, tx_type, category, *_days(date(year, 1, 1), date(year, 12, 31)))).fetchall()


def search(user_id, prefix, limit=100):
    """The newest entries whose place starts with this text, in any letter case."""
    pattern = re.sub(r'([\\%_])', r'\\\1', prefix) + '%'
    with transaction(user_id) as con:
        return _for_pages(con.execute(f"""
            SELECT {COLUMNS} FROM entries WHERE user_id = %s AND place ILIKE %s
            ORDER BY occurred_at DESC, id DESC LIMIT %s
            """, (user_id, pattern, limit)))


def add(user_id, entry):
    with transaction(user_id) as con:
        con.execute("""
            INSERT INTO entries(user_id, type, amount_cents, occurred_at, category, place, comment)
            VALUES (%(user_id)s, %(type)s, %(amount_cents)s, %(occurred_at)s, %(category)s, %(place)s, %(comment)s)
            """, {**entry, 'user_id': user_id})


def change(user_id, entry_id, entry):
    """Returns False if this person has no such entry."""
    with transaction(user_id) as con:
        return con.execute("""
            UPDATE entries SET type = %(type)s, amount_cents = %(amount_cents)s, occurred_at = %(occurred_at)s,
                category = %(category)s, place = %(place)s, comment = %(comment)s
            WHERE id = %(id)s AND user_id = %(user_id)s
            """, {**entry, 'id': entry_id, 'user_id': user_id}).rowcount == 1


def remove(user_id, entry_id):
    """Returns False if this person has no such entry."""
    with transaction(user_id) as con:
        return con.execute("DELETE FROM entries WHERE id = %s AND user_id = %s", (entry_id, user_id)).rowcount == 1
