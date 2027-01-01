import ipaddress
from email_validator import validate_email,EmailNotValidError
from flask import request

def email_validator(email):
    try:
        validate_email(email, check_deliverability=False)
        return True
    except EmailNotValidError:
        return False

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
