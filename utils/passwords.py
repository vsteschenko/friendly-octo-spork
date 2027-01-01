"""How passwords are stored and which ones are accepted."""
import threading
from contextlib import contextmanager
from pathlib import Path

import bcrypt
from nacl.exceptions import InvalidkeyError
from nacl.pwhash import argon2id

PASSES, MEMORY = 2, 19456 * 1024  # OWASP's choice for Argon2id
KNOWN = Path(__file__).with_name("known_passwords.txt")  # where it comes from: README

# Passwords are slow to check on purpose. Two at once at most, so that other pages keep loading.
_hashing = threading.BoundedSemaphore(2)
# Waiting for a turn takes up one of the 8 threads, so only a few may wait and the rest is asked to try again.
_places = threading.BoundedSemaphore(5)


class TooManyLogins(Exception):
    pass


@contextmanager
def _turn():
    if not _places.acquire(blocking=False):
        raise TooManyLogins
    try:
        with _hashing:
            yield
    finally:
        _places.release()


def hash_password(password):
    with _turn():
        return argon2id.str(password.encode(), opslimit=PASSES, memlimit=MEMORY).decode()


def is_old(stored):
    """Stored with bcrypt, as all passwords were until 2027. Signing in converts them."""
    return stored.startswith("$2")


def check_password(password, stored):
    with _turn():
        try:
            if is_old(stored):
                # bcrypt only ever read the first 72 bytes
                return len(stored) == 60 and bcrypt.checkpw(password.encode()[:72], stored.encode())
            return argon2id.verify(stored.encode(), password.encode())
        except (InvalidkeyError, ValueError):  # ValueError: the stored hash is damaged
            return False


def password_problem(password, email):
    """What is wrong with a new password, or None."""
    if not password:
        return "Password required"
    if len(password) < 10:
        return "Password must be at least 10 characters long"
    if len(password) > 128:
        return "Password is too long: use up to 128 characters"
    lower = password.lower()
    if lower in (email, email.split("@")[0]):
        return "Your email can't be your password"
    # Read each time: it is needed rarely, and the server has little memory
    if f"\n{lower}\n".encode() in b"\n" + KNOWN.read_bytes():
        return "This password is on lists of leaked passwords. Choose another one."
    return None
