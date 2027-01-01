from flask import g, request, render_template, redirect, url_for, session
from app import app
import os, bcrypt, threading
from contextlib import contextmanager
from dotenv import load_dotenv
from emails import send_delete_account_email, send_reset_password_email, send_verification_email, send_account_exists_email
from store import limits, sessions, users
from tokens import password_fingerprint
from utils.utils import email_validator, get_client_ip, password_validator

load_dotenv()

BCRYPT_ROUNDS = int(os.getenv("BCRYPT_ROUNDS", "12"))
# Passwords are slow to check on purpose. Two at once at most, so that other pages keep loading.
_hashing = threading.BoundedSemaphore(2)
# Waiting for a turn takes up one of the 8 threads, so only a few may wait and the rest is asked to try again.
_places = threading.BoundedSemaphore(5)


class TooManyLogins(Exception):
    pass


@contextmanager
def _turn_to_hash():
    if not _places.acquire(blocking=False):
        raise TooManyLogins
    try:
        with _hashing:
            yield
    finally:
        _places.release()


@app.errorhandler(TooManyLogins)
def too_many_logins(error):
    return "Many people are logging in right now. Try again in a moment.", 503, {'Retry-After': '2'}



def hash_password(password):
    with _turn_to_hash():
        return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode()


def check_password(password, password_hash):
    # bcrypt only reads the first 72 bytes. Cut explicitly so older, longer passwords keep working.
    with _turn_to_hash():
        return bcrypt.checkpw(password.encode('utf-8')[:72], password_hash.encode())


# Keeps login timing the same for unknown emails.
DUMMY_PASSWORD_HASH = hash_password("no such account")


@app.before_request
def drop_stale_sessions():
    """Log out sessions whose account was deleted or whose password changed since login."""
    if request.endpoint == 'static' or 'email' not in session:
        return
    user = users.by_email(session['email'])
    if (user is None or session.get('pwv') != password_fingerprint(user["password_hash"])
            or not sessions.is_active(session.get('sid'), user["id"])):
        session.clear()
        if request.accept_mimetypes.best == 'application/json':
            return {'error': 'You were signed out to keep your data safe. Log in again to save this entry.'}, 401
        # Send the user to log in again, instead of letting the request continue
        # without a session (a form POST would fail with "CSRF token missing").
        return redirect(url_for('login'))
    g.user_id = user["id"]

@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form['password']
        confirm_password = request.form.get('confirm_password')
        if not email or not password or not confirm_password:
            error='email and password missing'
            return render_template('signup.html', error=error)
        
        if password != confirm_password:
            error = "Passwords don't match"
            return render_template("signup.html", error=error)

        ok, error = password_validator(password)
        if not ok:
            return render_template("signup.html", error=error)

        if not email_validator(email):
            error = 'Invalid email'
            return render_template('signup.html', error=error)

        # Every signup sends an email through Brevo, so cap signups per client IP.
        if limits.hit("signup_ip", get_client_ip(), limit=5, window_seconds=3600):
            app.logger.warning(f"Rate limit: too many signups from {get_client_ip()}")
            return render_template('signup.html', error="Too many sign-ups from your network. Please try again later.")

        # Always hash, even if unused, so every branch below takes about the same
        # time and response time doesn't reveal whether the account exists.
        code = users.sign_up(email, hash_password(password))
        if code:
            app.logger.info(f"New sign-up: {email}")
            send_verification_email(email, code)
        elif not limits.hit("exists_email", email, limit=2, window_seconds=3600):
            send_account_exists_email(email)
        # Same response whether or not the account exists, so the signup form
        # can't be used to find out who has an account.
        return redirect(url_for('login', check_email=1))
    return render_template('signup.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        ip = get_client_ip()
        # Signup stores emails lowercased, so login must too.
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        if limits.login_blocked(email, ip):
            app.logger.warning(f"Rate limit: too many login attempts for {email} from {ip}")
            return render_template('login.html', error='Too many login attempts. Please try again later.')

        if not email or not password:
            app.logger.warning(f'Failed login attempt - Missing email or password. Email: {email}')
            limits.record_login(email, ip, success=False)
            return render_template('login.html', error="Invalid email or password")
        
        if not email_validator(email):
            app.logger.warning(f'Failed login attempt - Invalid email format. Email: {email}')
            limits.record_login(email, ip, success=False)
            return render_template('login.html', error="Invalid email or password")
        
        user = users.by_email(email)
        if not user:
            check_password(password, DUMMY_PASSWORD_HASH)
            app.logger.warning(f'Failed login attempt - User not found or wrong password. Email: {email}')
            limits.record_login(email, ip, success=False)
            return render_template('login.html', error="Invalid email or password")

        if not check_password(password, user["password_hash"]):
            app.logger.warning(f'Failed login attempt - Wrong password. Email: {email}')
            limits.record_login(email, ip, success=False)
            return render_template('login.html', error="Invalid email or password")

        if not user["is_verified"]:
            app.logger.warning(f'Failed login attempt - Email not verified. Email: {email}')
            limits.record_login(email, ip, success=False)
            return render_template('login.html', error="Please verify your email")
        
        session.clear()
        session['email'] = email
        session['pwv'] = password_fingerprint(user["password_hash"])
        session['sid'] = sessions.start(user["id"])

        limits.record_login(email, ip, success=True)

        app.logger.info(f'{email} successfully logged in')
        return redirect(url_for('index'))

    return render_template('login.html')

@app.route('/logout')
def logout():
    email = session.get('email')
    sessions.end(session.get('sid'))
    session.clear()
    if email:
        app.logger.info(f'{email} -- logged out')
    return redirect(url_for('login'))


@app.route('/verify', methods=['GET', 'POST'])
def verify():
    """The emailed link opens a form; the account is verified only after the
    user enters the password they signed up with."""
    token = request.values.get('token')
    if not token:
        return render_template("verification_email.html", message="Invalid verification link."), 400

    user = users.by_code(token, "verify")
    if not user:
        return render_template("verification_email.html",
                               message="This link is invalid or has expired. Sign up again to get a new one."), 404

    if request.method == 'GET':
        return render_template("verification_email.html", token=token)

    if (not check_password(request.form.get('password', ''), user["password_hash"])
            or not users.confirm_email(user["id"], user["password_hash"])):
        return render_template("verification_email.html", token=token,
                               error="That's not the password this account was created with. "
                                     "If you don't remember it, sign up again with the same email."), 400

    app.logger.info(f"{user['email']} -- verified email")
    return render_template("verification_email.html", message="Email verified successfully! You can now log in.")

@app.route('/change_password', methods=['GET', 'POST'])
def change_password():
    if 'email' not in session:
        return redirect(url_for('login'))

    email = session['email']
    user = users.by_email(email)
    if not user:
        return redirect(url_for('login'))

    if request.method == 'POST':
        current_password = request.form['current_password']
        new_password = request.form['new_password']
        confirm_password = request.form['confirm_password']

        limit = dict(action="change_password", key=str(user["id"]), limit=5, window_seconds=900)
        if limits.is_over(**limit):
            app.logger.warning(f"Rate limit: too many wrong current passwords for {email}")
            return render_template('change_password.html', error="Too many wrong passwords. Try again in 15 minutes."), 429

        if not check_password(current_password, user["password_hash"]):
            limits.hit(**limit)
            return render_template('change_password.html', error="Current password is incorrect")

        if new_password != confirm_password:
            return render_template('change_password.html', error="New passwords do not match")

        ok, error = password_validator(new_password)
        if not ok:
            return render_template("change_password.html", error=error)

        new_hash = hash_password(new_password)
        users.set_password(user["id"], new_hash)
        # Keep this browser logged in; every other session is logged out.
        session['pwv'] = password_fingerprint(new_hash)
        sessions.end_others(user["id"], session.get('sid'))

        app.logger.info(f"{email} -- changed password")
        return render_template('change_password.html', success="Password changed successfully")
    return render_template('change_password.html')

@app.route('/forgot_password', methods=['GET', 'POST'])
def forgot_password():
    if "email" in session:
        return redirect(url_for("index"))

    if request.method == 'POST':
        ip = get_client_ip()
        email = request.form.get('email', '').strip().lower()

        if not email or not email_validator(email):
            return render_template('forgot_password.html', msg="If an account with this email exists, a password reset link has been sent.")

        # Each request can send an email, so cap per client IP and per target address.
        if (limits.hit("reset_ip", ip, limit=10, window_seconds=900)
                or limits.hit("reset_email", email, limit=3, window_seconds=3600)):
            app.logger.warning(f"Rate limit: too many password reset requests for {email} from {ip}")
            return render_template("forgot_password.html", msg="Too many attempts to reset your password, please try later")

        user = users.by_email(email)
        if not user:
            return render_template('forgot_password.html', msg="If an account with this email exists, a password reset link has been sent.")

        send_reset_password_email(email, users.new_code(user["id"], "reset"))
        return render_template('forgot_password.html', msg="If an account with this email exists, a password reset link has been sent.")
    return render_template('forgot_password.html')

@app.route('/reset_password', methods=['GET', 'POST'])
def reset_password():
    token = request.args.get('token') or request.form.get('token')
    if not token:
        return "Invalid or missing token", 400

    if request.method == 'POST':
        new_password = request.form['new_password']
        confirm_password = request.form['confirm_password']
        if new_password != confirm_password:
            return render_template('reset_password.html', token=token, error="Passwords do not match")

        ok, error = password_validator(new_password)
        if not ok:
            return render_template("reset_password.html", token=token, error=error)

        # Look first: checking a made-up code must not cost a slow password hash.
        if not users.by_code(token, "reset") or not users.reset_password(token, hash_password(new_password)):
            return "Invalid or expired token", 400
        return render_template('reset_password.html', success="Password changed successfully")
    return render_template('reset_password.html', token=token)

@app.route("/delete_account", methods=['GET', 'POST'])
def delete_account():
    # Opening the emailed link only shows a confirmation page. Email scanners
    # and link previews open links automatically, so deleting must be a POST.
    if request.method == 'GET' and request.args.get('token'):
        token = request.args.get('token')
        if not users.by_code(token, "delete"):
            return render_template('delete_account.html', error="This link is invalid or has expired."), 400
        return render_template('delete_account.html', confirm_token=token)

    if request.method == 'POST' and request.form.get('token'):
        email = users.delete_account(request.form.get('token'))
        if not email:
            return "Invalid or expired token", 400
        if session.get('email') == email:
            session.pop('email')
        app.logger.info(f"Account deleted successfully for {email}")
        return render_template('delete_account.html', success="Your account has been permanently deleted.")

    if 'email' not in session:
        return redirect(url_for('login'))

    if request.method == 'POST':
        email = request.form.get('email', '').lower()
        session_email = session['email'].lower()
        
        if email != session_email:
            return render_template('delete_account.html', error="Email doesn't match your account")
        
        if not email_validator(email):
            return render_template('delete_account.html', error="Invalid email format")

        if limits.hit("delete_email", email, limit=3, window_seconds=3600):
            return render_template('delete_account.html', error="Too many requests. Please try again later.")

        send_delete_account_email(email, users.new_code(g.user_id, "delete"))
        app.logger.info(f"Delete account request initiated for {email}")
        
        return render_template('delete_account.html', success="Confirmation email sent. Please check your inbox.")
    
    return render_template('delete_account.html')
