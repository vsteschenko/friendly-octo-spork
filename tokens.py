import secrets
import hashlib

def generate_token():
    return secrets.token_urlsafe(32)

def hash_token(token: str) -> str:
    """What we store in the database. The raw token only ever goes in the email,
    so someone who reads the database can't use the links."""
    return hashlib.sha256(token.encode('utf-8')).hexdigest()
