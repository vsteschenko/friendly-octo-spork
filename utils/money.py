"""Money is a whole number of euro cents everywhere in the app and the database.

Euros exist only at the edges: text typed by the user, text on a page, numbers in JSON.
"""
import re

AMOUNT_RE = re.compile(r"(\d{0,10})(?:\.(\d{0,2}))?", re.ASCII)


def parse_cents(text):
    """'7.5' -> 750. Returns None if the text is not an amount with at most 2 decimals."""
    match = AMOUNT_RE.fullmatch(text.strip())
    if not match or not (match[1] or match[2]):
        return None
    return int(match[1] or 0) * 100 + int((match[2] or "").ljust(2, "0"))


def format_cents(cents):
    """-750 -> '-7.50'"""
    euros, rest = divmod(abs(cents), 100)
    return f"{'-' if cents < 0 else ''}{euros}.{rest:02d}"


def to_euros(cents):
    """For JSON only. Never add up or compare the result."""
    return cents / 100
