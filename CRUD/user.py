from functools import wraps
from urllib.parse import quote

from flask import g, request, render_template, redirect, url_for, session
from app import app
from emails import (send_account_exists_email, send_delete_account_email, send_password_changed_email, send_reset_password_email,
                    send_verification_email)
from store import devices, limits, pending, sessions, two_factor as second_step, users
from utils import two_factor
from utils.passwords import TooManyLogins, check_password, hash_password, is_old, password_problem
from utils.utils import email_validator, get_client_ip


@app.errorhandler(TooManyLogins)
def too_many_logins(error):
    return "Many people are logging in right now. Try again in a moment.", 503, {'Retry-After': '2'}


# Keeps login timing the same for unknown emails.
DUMMY_PASSWORD_HASH = hash_password("no such account")


@app.before_request
def who_is_asking():
    g.user_id = g.email = g.device_id = None
    if request.endpoint == 'static' or 'sid' not in session:
        return
    found = sessions.find(session['sid'])
    if found:
        g.user_id, g.email, g.device_id = found["user_id"], found["email"], found["device_id"]
    else:
        del session['sid']


def ask_to_sign_in():
    if request.accept_mimetypes.best == 'application/json':
        return {'error': 'You were signed out to keep your data safe. Log in again to save this entry.'}, 401
    return redirect(url_for('login'))


def signed_in(view):
    """For every page that shows or changes someone's data. tests/test_addresses.py finds pages without it."""
    @wraps(view)
    def checked(*args, **kwargs):
        return view(*args, **kwargs) if g.user_id else ask_to_sign_in()
    return checked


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

        error = password_problem(password, email)
        if error:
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


def convert_password(user, password):
    """Store a correct old password the new way. Returns the account as it is now, or None if this password
    stopped being the right one meanwhile."""
    try:
        new_hash = hash_password(password)
    except TooManyLogins:
        return user  # next time
    if users.convert_password(user["id"], user["password_hash"], new_hash):
        return {**user, "password_hash": new_hash}
    # Changed or converted by another request a moment ago
    user = users.by_email(user["email"])
    return user if user and check_password(password, user["password_hash"]) else None


def start_session(user_id, password_hash, device_id):
    """Only after both steps. Returns False if the password was changed since it was checked."""
    session.clear()
    token = sessions.start(user_id, password_hash, device_id)
    if token is None:
        return False
    session['sid'] = token
    return True


def after_password(user):
    """The password was right. Returns the address of the next step, or None if it was changed since it was checked."""
    earlier, new_secret = session.get('pending', ''), None
    if second_step.is_on(user["id"]):
        device_id = devices.without_code(user["id"], request.cookies.get(app.config['DEVICE_COOKIE_NAME'], ''))
        if device_id:
            return url_for('index') if start_session(user["id"], user["password_hash"], device_id) else None
    else:
        new_secret = pending.earlier_secret(earlier, user["id"]) or two_factor.new_secret()
    token = pending.start(user["id"], user["password_hash"], new_secret)
    session.clear()
    if token is None:
        return None
    session['pending'] = token
    return url_for('two_factor_setup' if new_secret else 'login_code')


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

        correct = check_password(password, user["password_hash"])
        if correct and is_old(user["password_hash"]):
            user = convert_password(user, password)
            correct = user is not None
        if not correct:
            app.logger.warning(f'Failed login attempt - Wrong password. Email: {email}')
            limits.record_login(email, ip, success=False)
            return render_template('login.html', error="Invalid email or password")

        if not user["is_verified"]:
            app.logger.warning(f'Failed login attempt - Email not verified. Email: {email}')
            limits.record_login(email, ip, success=False)
            return render_template('login.html', error="Please verify your email")
        
        next_step = after_password(user)
        if not next_step:
            return render_template('login.html', error="Invalid email or password")
        limits.record_login(email, ip, success=True)
        app.logger.info(f'{email} -- correct password')
        return redirect(next_step)

    return render_template('login.html')

@app.route('/logout', methods=['GET', 'POST'])
def logout():
    if request.method == 'GET':  # an old bookmark, or another site's link or picture
        return redirect(url_for('index'))
    if g.user_id:
        sessions.end(session['sid'])
        app.logger.info(f'{g.email} -- logged out')
    session.clear()
    return redirect(url_for('login'))


def page_from_email(template, **values):
    """The code is after "#" in the link, so only static/link.js sees it and puts it into the form.
    Links sent before January 2027 have it in the address: move it."""
    if request.args.get('token'):
        page = 'confirm_deletion' if request.endpoint == 'delete_account' else request.endpoint
        return redirect(f"{url_for(page)}#{quote(request.args['token'])}")
    return render_template(template, **values)


@app.route('/verify', methods=['GET', 'POST'])
def verify():
    """The emailed link opens a form; the account is verified only after the
    user enters the password they signed up with."""
    if request.method == 'GET':
        return page_from_email("verification_email.html")

    token = request.form.get('token', '')
    user = users.by_code(token, "verify")
    if not user:
        return render_template("verification_email.html",
                               message="This link is invalid or has expired. Sign up again to get a new one."), 404

    if (not check_password(request.form.get('password', ''), user["password_hash"])
            or not users.confirm_email(user["id"], user["password_hash"])):
        return render_template("verification_email.html", token=token,
                               error="That's not the password this account was created with. "
                                     "If you don't remember it, sign up again with the same email."), 400

    app.logger.info(f"{user['email']} -- verified email")
    return render_template("verification_email.html", message="Email verified successfully! You can now log in.")

@app.route('/change_password', methods=['GET', 'POST'])
@signed_in
def change_password():
    email = g.email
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

        error = password_problem(new_password, email)
        if error:
            return render_template("change_password.html", error=error)

        new_hash = hash_password(new_password)
        if not users.set_password(user["id"], user["password_hash"], new_hash):  # changed meanwhile
            return render_template('change_password.html', error="Current password is incorrect")
        # That ended every session. This browser stays signed in with a new one.
        send_password_changed_email(email)
        if not start_session(user["id"], new_hash, g.device_id):
            return redirect(url_for('login'))

        app.logger.info(f"{email} -- changed password")
        return render_template('change_password.html', success="Password changed successfully")
    return render_template('change_password.html')

@app.route('/forgot_password', methods=['GET', 'POST'])
def forgot_password():
    if g.user_id:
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
    if request.method == 'POST':
        token = request.form.get('token', '')
        new_password = request.form['new_password']
        confirm_password = request.form['confirm_password']
        if new_password != confirm_password:
            return render_template('reset_password.html', token=token, error="Passwords do not match")

        # Look first: checking a made-up code must not cost a slow password hash.
        user = users.by_code(token, "reset")
        if not user:
            return render_template('reset_password.html', bad_link=True), 400

        error = password_problem(new_password, user["email"])
        if error:
            return render_template("reset_password.html", token=token, error=error)

        if not users.reset_password(token, hash_password(new_password)):
            return render_template('reset_password.html', bad_link=True), 400
        send_password_changed_email(user["email"])
        return render_template('reset_password.html', success="Password changed successfully")
    return page_from_email('reset_password.html')

@app.route("/delete_account/confirm", methods=['GET', 'POST'])
def confirm_deletion():
    # Opening the emailed link only shows a confirmation page. Email scanners
    # and link previews open links automatically, so deleting must be a POST.
    if request.method == 'GET':
        return render_template('delete_account.html', confirm=True)

    email = users.delete_account(request.form.get('token', ''))
    if not email:
        return render_template('delete_account.html', error="This link is invalid or has expired."), 400
    if g.email == email:
        session.clear()
    app.logger.info(f"Account deleted successfully for {email}")
    return render_template('delete_account.html', success="Your account has been permanently deleted.")


@app.route("/delete_account", methods=['GET', 'POST'])
def delete_account():
    if request.method == 'GET' and request.args.get('token'):
        return page_from_email('delete_account.html')
    if not g.user_id:
        return ask_to_sign_in()

    if request.method == 'POST':
        email = request.form.get('email', '').lower()

        if email != g.email:
            return render_template('delete_account.html', error="Email doesn't match your account")
        
        if not email_validator(email):
            return render_template('delete_account.html', error="Invalid email format")

        if limits.hit("delete_email", email, limit=3, window_seconds=3600):
            return render_template('delete_account.html', error="Too many requests. Please try again later.")

        send_delete_account_email(email, users.new_code(g.user_id, "delete"))
        app.logger.info(f"Delete account request initiated for {email}")
        
        return render_template('delete_account.html', success="Confirmation email sent. Please check your inbox.")
    
    return render_template('delete_account.html')
