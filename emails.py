import json
import os
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote
from flask import current_app

SENDER_EMAIL = "slava@vsteschenko.me"
BREVO_URL = "https://api.brevo.com/v3/smtp/email"
REQUEST_TIMEOUT = 10  # seconds

# Background sending: a slow Brevo must not block the single worker.
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="email")


def _send(*args):
    _executor.submit(_send_in_context, current_app._get_current_object(), *args)


def _send_in_context(app, *args):
    with app.app_context():
        try:
            _deliver(*args)
        except Exception as e:
            app.logger.error(f"Email task failed: {type(e).__name__}")


def _post(body):
    """Hand one email to Brevo. Returns its message id."""
    # Read the key when sending (not at import time) so it is always the
    # current value from the environment / .env file.
    headers = {"api-key": os.environ["BREVO_API_KEY"], "Content-Type": "application/json", "Accept": "application/json"}
    request = urllib.request.Request(BREVO_URL, json.dumps(body).encode(), headers)
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        return json.load(response).get("messageId")


def _deliver(email, subject, sender_name, body_html, log_label):
    try:
        message_id = _post({
            "to": [{"email": email}],
            "sender": {"name": sender_name, "email": SENDER_EMAIL},
            "subject": subject,
            "htmlContent": f"<html><body>{body_html}</body></html>",
        })
    except Exception as e:
        # Only what kind of error it was: the full text can include the key or the address.
        if isinstance(e, urllib.error.HTTPError):
            reason = f"HTTP {e.code}"
            e.close()
        elif isinstance(e, KeyError):
            reason = "no BREVO_API_KEY"
        else:
            reason = type(e).__name__
        # Network errors etc. must not turn signup/reset into a 500 page.
        current_app.logger.error(f"Failed to send {log_label} email to {email}: {reason}")
    else:
        current_app.logger.info(f"{log_label} email sent to {email}. Message ID: {message_id}")


def send_verification_email(email, token):
    url = f"{current_app.config['BASE_URL']}/verify?token={quote(token)}"
    _send(email, "Verify your email", "Ledger",
          f'<p>Hi!</p><p>Verify your email by clicking the link below:</p><a href="{url}">Verify Email</a>',
          "Verification")


def send_reset_password_email(email, token):
    url = f"{current_app.config['BASE_URL']}/reset_password?token={quote(token)}"
    _send(email, "Password Reset Request", "Slava",
          f'<p>Hi!</p><p>To reset your password, click the link below:</p><a href="{url}">Reset Password</a>'
          '<p>If you did not ask for this, you can ignore this email.</p>',
          "Password reset")


def send_delete_account_email(email, token):
    url = f"{current_app.config['BASE_URL']}/delete_account?token={quote(token)}"
    _send(email, "Ledger Delete Account Request", "Slava",
          '<p>Hi!</p><p>You have requested to delete your account. This action is irreversible and will '
          'permanently remove all your data.</p><p>To confirm account deletion, click the link below:</p>'
          f'<a href="{url}">Delete account</a>',
          "Delete account")


def send_account_exists_email(email):
    base = current_app.config['BASE_URL']
    _send(email, "You already have a Ledger account", "Ledger",
          '<p>Hi!</p><p>Someone tried to sign up for Ledger with this email, but you already have an account.</p>'
          f'<p><a href="{base}/login">Log in</a> or, if you forgot your password, '
          f'<a href="{base}/forgot_password">reset it</a>.</p>'
          '<p>If this wasn\'t you, you can ignore this email.</p>',
          "Account exists")
