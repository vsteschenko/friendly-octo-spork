from flask import request, render_template, redirect, url_for, session
from app import app
from utils.utils import password_validator, email_validator
from tokens import create_token_with_expiry
import os, bcrypt
from dotenv import load_dotenv
from db import get_db
from utils.utils import get_client_ip
from emails import send_delete_account_email, send_reset_password_email, send_verification_email, send_account_exists_email
from utils.utils import is_rate_limited, record_login_attempt, handle_delete_confirmation, hit_rate_limit, is_over_limit, is_delete_token_valid
from sessions import start_session, is_session_active, end_session, end_other_sessions
from tokens import is_token_expired, hash_token, password_fingerprint

load_dotenv()

BCRYPT_ROUNDS = int(os.getenv("BCRYPT_ROUNDS", "12"))


def hash_password(password):
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt(rounds=BCRYPT_ROUNDS))


def check_password(password, password_hash):
    # bcrypt only reads the first 72 bytes. Cut explicitly so older, longer passwords keep working.
    return bcrypt.checkpw(password.encode('utf-8')[:72], password_hash)


# Keeps login timing the same for unknown emails.
DUMMY_PASSWORD_HASH = hash_password("no such account")


@app.before_request
def drop_stale_sessions():
    """Log out sessions whose account was deleted or whose password changed since login."""
    if request.endpoint == 'static' or 'email' not in session:
        return
    cur = get_db().cursor()
    cur.execute("SELECT password, id FROM users WHERE email = ?", (session['email'],))
    row = cur.fetchone()
    cur.close()
    if (row is None or session.get('pwv') != password_fingerprint(row[0])
            or not is_session_active(session.get('sid'), row[1])):
        session.clear()
        if request.accept_mimetypes.best == 'application/json':
            return {'error': 'You were signed out to keep your data safe. Log in again to save this entry.'}, 401
        # Send the user to log in again, instead of letting the request continue
        # without a session (a form POST would fail with "CSRF token missing").
        return redirect(url_for('login'))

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
        if hit_rate_limit("signup_ip", get_client_ip(), limit=5, window_seconds=3600):
            app.logger.warning(f"Rate limit: too many signups from {get_client_ip()}")
            return render_template('signup.html', error="Too many sign-ups from your network. Please try again later.")

        verification_token, verification_expires_at = create_token_with_expiry(hours=24)
        # Always hash, even if unused, so every branch below takes about the same
        # time and response time doesn't reveal whether the account exists.
        password_hash = hash_password(password)

        db = get_db()
        cur = db.cursor()
        cur.execute("SELECT id, is_verified FROM users WHERE email = ?", (email,))
        existing = cur.fetchone()

        if existing is None:
            cur.execute("INSERT INTO users(email, password, is_verified, verification_token, verification_token_expires_at) VALUES(?,?,?,?,?)",
                        (email, password_hash, 0, hash_token(verification_token), verification_expires_at))
            db.commit()
            app.logger.info(f"New user created: {email}")
            send_verification_email(email, verification_token)
        elif not existing[1]:
            # Not verified yet: the latest signup sets the password and gets a new link.
            # Verifying requires typing that password (see verify()), so someone who
            # signed up with another person's email can't hijack the account.
            cur.execute("UPDATE users SET password = ?, verification_token = ?, verification_token_expires_at = ? WHERE id = ?",
                        (password_hash, hash_token(verification_token), verification_expires_at, existing[0]))
            db.commit()
            send_verification_email(email, verification_token)
        elif not hit_rate_limit("exists_email", email, limit=2, window_seconds=3600):
            send_account_exists_email(email)
        # Same response whether or not the account exists, so the signup form
        # can't be used to find out who has an account.
        cur.close()
        return redirect(url_for('login', check_email=1))
    return render_template('signup.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        ip = get_client_ip()
        # Signup stores emails lowercased, so login must too.
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        if is_rate_limited(email, ip, window_seconds=300, max_attempts=5):
            app.logger.warning(f"Rate limit: too many login attempts for {email} from {ip}")
            return render_template('login.html', error='Too many login attempts. Please try again later.')

        if not email or not password:
            app.logger.warning(f'Failed login attempt - Missing email or password. Email: {email}')
            record_login_attempt(email, ip, success=False)
            return render_template('login.html', error="Invalid email or password")
        
        if not email_validator(email):
            app.logger.warning(f'Failed login attempt - Invalid email format. Email: {email}')
            record_login_attempt(email, ip, success=False)
            return render_template('login.html', error="Invalid email or password")
        
        cur = get_db().cursor()
        cur.execute("SELECT password, is_verified, id FROM users WHERE email = ?", (email,))
        user = cur.fetchone()
        cur.close()

        if not user:
            check_password(password, DUMMY_PASSWORD_HASH)
            app.logger.warning(f'Failed login attempt - User not found or wrong password. Email: {email}')
            record_login_attempt(email, ip, success=False)
            return render_template('login.html', error="Invalid email or password")

        hashed_pw, is_verified, user_id = user

        if not check_password(password, hashed_pw):
            app.logger.warning(f'Failed login attempt - Wrong password. Email: {email}')
            record_login_attempt(email, ip, success=False)
            return render_template('login.html', error="Invalid email or password")

        if is_verified == 0:
            app.logger.warning(f'Failed login attempt - Email not verified. Email: {email}')
            record_login_attempt(email, ip, success=False)
            return render_template('login.html', error="Please verify your email")
        
        session.clear()
        session['email'] = email
        session['pwv'] = password_fingerprint(hashed_pw)
        session['sid'] = start_session(user_id)

        record_login_attempt(email, ip, success=True)

        app.logger.info(f'{email} successfully logged in')
        return redirect(url_for('index'))

    return render_template('login.html')

@app.route('/logout')
def logout():
    email = session.get('email')
    end_session(session.get('sid'))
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

    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT id, email, password, verification_token_expires_at FROM users WHERE verification_token = ? AND is_verified = 0",
                (hash_token(token),))
    user = cur.fetchone()
    if not user or is_token_expired(user[3]):
        cur.close()
        return render_template("verification_email.html",
                               message="This link is invalid or has expired. Sign up again to get a new one."), 404
    user_id, email, password_hash, _ = user

    if request.method == 'GET':
        cur.close()
        return render_template("verification_email.html", token=token)

    if not check_password(request.form.get('password', ''), password_hash):
        cur.close()
        return render_template("verification_email.html", token=token,
                               error="That's not the password this account was created with. "
                                     "If you don't remember it, sign up again with the same email."), 400

    cur.execute("UPDATE users SET is_verified = 1, verification_token = NULL, verification_token_expires_at = NULL WHERE id = ?",
                (user_id,))
    db.commit()
    cur.close()
    app.logger.info(f"{email} -- verified email")
    return render_template("verification_email.html", message="Email verified successfully! You can now log in.")

@app.route('/change_password', methods=['GET', 'POST'])
def change_password():
    if 'email' not in session:
        return redirect(url_for('login'))

    email = session['email']
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT password, id FROM users WHERE email = ?", (email,))
    user = cur.fetchone()
    if not user:
        return redirect(url_for('login'))

    if request.method == 'POST':
        current_password = request.form['current_password']
        new_password = request.form['new_password']
        confirm_password = request.form['confirm_password']

        limit = dict(action="change_password", key=str(user[1]), limit=5, window_seconds=900)
        if is_over_limit(**limit):
            app.logger.warning(f"Rate limit: too many wrong current passwords for {email}")
            return render_template('change_password.html', error="Too many wrong passwords. Try again in 15 minutes."), 429

        if not check_password(current_password, user[0]):
            hit_rate_limit(**limit)
            return render_template('change_password.html', error="Current password is incorrect")

        if new_password != confirm_password:
            return render_template('change_password.html', error="New passwords do not match")

        ok, error = password_validator(new_password)
        if not ok:
            return render_template("change_password.html", error=error)

        new_hash = hash_password(new_password)
        cur.execute("UPDATE users SET password = ?, reset_token = NULL, reset_token_expires_at = NULL WHERE email = ?",
                    (new_hash, email))
        db.commit()
        cur.close()
        # Keep this browser logged in; every other session is logged out.
        session['pwv'] = password_fingerprint(new_hash)
        end_other_sessions(user[1], session.get('sid'))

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
        if (hit_rate_limit("reset_ip", ip, limit=10, window_seconds=900)
                or hit_rate_limit("reset_email", email, limit=3, window_seconds=3600)):
            app.logger.warning(f"Rate limit: too many password reset requests for {email} from {ip}")
            return render_template("forgot_password.html", msg="Too many attempts to reset your password, please try later")

        cur = get_db().cursor()
        cur.execute("SELECT id FROM users WHERE email = ?", (email,))
        user = cur.fetchone()
        if not user:
            cur.close()
            return render_template('forgot_password.html', msg="If an account with this email exists, a password reset link has been sent.")

        reset_token, reset_expires_at = create_token_with_expiry(hours=1)
        cur.execute("UPDATE users SET reset_token = ?, reset_token_expires_at = ? WHERE email = ?", (hash_token(reset_token), reset_expires_at, email))
        get_db().commit()
        cur.close()
        send_reset_password_email(email, reset_token)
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

        cur = get_db().cursor()
        cur.execute("SELECT id, reset_token_expires_at FROM users WHERE reset_token = ?", (hash_token(token),))
        user = cur.fetchone()
        if not user:
            cur.close()
            return "Invalid or expired token", 400

        user_id, expires_at = user

        if is_token_expired(expires_at):
            cur.close()
            return "Invalid or expired token", 400

        cur.execute("UPDATE users SET password = ?, reset_token = NULL, reset_token_expires_at = NULL WHERE id = ?",
                    (hash_password(new_password), user_id))
        get_db().commit()
        cur.close()
        return render_template('reset_password.html', success="Password changed successfully")
    return render_template('reset_password.html', token=token)

@app.route("/delete_account", methods=['GET', 'POST'])
def delete_account():
    # Opening the emailed link only shows a confirmation page. Email scanners
    # and link previews open links automatically, so deleting must be a POST.
    if request.method == 'GET' and request.args.get('token'):
        token = request.args.get('token')
        if not is_delete_token_valid(token):
            return render_template('delete_account.html', error="This link is invalid or has expired."), 400
        return render_template('delete_account.html', confirm_token=token)

    if request.method == 'POST' and request.form.get('token'):
        return handle_delete_confirmation(request.form.get('token'))

    if 'email' not in session:
        return redirect(url_for('login'))

    if request.method == 'POST':
        email = request.form.get('email', '').lower()
        session_email = session['email'].lower()
        
        if email != session_email:
            return render_template('delete_account.html', error="Email doesn't match your account")
        
        if not email_validator(email):
            return render_template('delete_account.html', error="Invalid email format")

        if hit_rate_limit("delete_email", email, limit=3, window_seconds=3600):
            return render_template('delete_account.html', error="Too many requests. Please try again later.")

        delete_token, delete_expires_at = create_token_with_expiry(hours=1)
        
        cur = get_db().cursor()
        cur.execute("UPDATE users SET delete_token = ?, delete_token_expires_at = ? WHERE email = ?", (hash_token(delete_token), delete_expires_at, email))
        get_db().commit()
        cur.close()
        
        send_delete_account_email(email, delete_token)
        app.logger.info(f"Delete account request initiated for {email}")
        
        return render_template('delete_account.html', success="Confirmation email sent. Please check your inbox.")
    
    return render_template('delete_account.html')