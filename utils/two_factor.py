"""Codes from an authenticator app (TOTP, RFC 6238), and how their secrets are encrypted."""
import base64
import hashlib
import hmac
import os
import re
import secrets
from urllib.parse import quote, urlencode

import segno
from nacl.secret import Aead

STEP = 30  # seconds
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no I, O, 0 and 1, which look alike


def _key():
    key = os.getenv("TWO_FACTOR_KEY", "")
    if not re.fullmatch("[0-9a-fA-F]{64}", key):
        raise RuntimeError("TWO_FACTOR_KEY must be 64 characters, 0-9 and a-f. See README, \"Running locally\".")
    return bytes.fromhex(key)


def check_key():
    """Called at the start: better not to start than to fail when someone signs in."""
    _key()


def encrypt(secret, user_id):
    """Works only for this person: copied to someone else's row it can't be opened."""
    return bytes(Aead(_key()).encrypt(secret, str(user_id).encode()))


def decrypt(data, user_id):
    return Aead(_key()).decrypt(bytes(data), str(user_id).encode())


def new_secret():
    return secrets.token_bytes(20)


def code_for(secret, step):
    digest = hmac.digest(secret, step.to_bytes(8, "big"), "sha1")  # SHA-1: the only one every app supports
    start = digest[-1] & 15
    return f"{(int.from_bytes(digest[start:start + 4], 'big') & 0x7fffffff) % 1_000_000:06}"


def looks_like_a_code(text):
    """6 digits. Recovery codes are longer."""
    return re.fullmatch("[0-9]{6}", "".join(text.split())) is not None


def matching_step(secret, code, now):
    """Which 30-second step the code belongs to, or None. The clock may be one step off."""
    if not looks_like_a_code(code):
        return None
    code = "".join(code.split())
    current = int(now // STEP)
    for step in (current, current - 1, current + 1):
        if hmac.compare_digest(code_for(secret, step), code):
            return step
    return None


def readable(secret):
    """For typing it into the app by hand."""
    return base64.b32encode(secret).decode().rstrip("=")


def setup_link(secret, email):
    """Opens the authenticator app, as a link or as a QR code."""
    return f"otpauth://totp/Ledger:{quote(email)}?{urlencode({'secret': readable(secret), 'issuer': 'Ledger'})}"


def qr_svg(link):
    return segno.make(link, error="m", micro=False).svg_inline(scale=4, dark="#000", light="#fff")


def new_recovery_codes():
    """10 codes like ABCDEF-GHJKLM-NPQRST-UVWXYZ."""
    return ["-".join("".join(secrets.choice(ALPHABET) for _ in range(6)) for _ in range(4)) for _ in range(10)]


def hash_recovery_code(code):
    """The codes are long and random, so a fast hash is enough. Spaces, dashes and letter case don't matter."""
    return hashlib.sha256(re.sub(r"[\s-]", "", code).upper().encode()).hexdigest()
