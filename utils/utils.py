import ipaddress
from email_validator import validate_email,EmailNotValidError
from flask import request

def email_validator(email):
    try:
        validate_email(email, check_deliverability=False)
        return True
    except EmailNotValidError:
        return False

def password_validator(password: str):
    if not password:
        return False, "Password required"
    if len(password) < 10:
        return False, "Password must be at least 10 characters long"
    if len(password.encode('utf-8')) > 72:
        return False, "Password is too long: use up to 72 characters (36 if it is not in Latin letters)"
    has_letter = any(ch.isalpha() for ch in password)
    has_digit = any(ch.isdigit() for ch in password)
    if not has_letter or not has_digit:
        return False, "Password must contain at least one letter and one digit"
    return True, None

def get_client_ip():
    """Client address used as the rate-limit key.

    ProxyFix (app.py) already replaced remote_addr with the address nginx saw.
    Never read X-Forwarded-For directly: the client controls that header.
    IPv6 users typically control a whole /64 block, so it counts as one client.
    """
    addr = request.remote_addr or "unknown"
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return addr
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return addr
