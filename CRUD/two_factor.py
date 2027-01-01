"""The second step of signing in: the code from the phone."""
import time

from datetime import datetime, timezone

from flask import g, redirect, render_template, request, session, url_for

from app import app
from CRUD.user import WRONG_PASSWORDS, signed_in, start_session
from emails import send_many_wrong_codes_email, send_recovery_code_used_email, send_two_factor_on_email
from store import devices, limits, pending, two_factor as store, users
from utils import two_factor
from utils.passwords import check_password

WRONG_CODES = ({"limit": 5, "window_seconds": 15 * 60}, {"limit": 20, "window_seconds": 24 * 3600})
TOO_MANY = "Too many wrong codes. Try again later or use a recovery code."
WRONG_CODE = "This code is wrong or was already used."


def start_again():
    return redirect(url_for('index' if g.user_id else 'login'))


def let_in(person, response):
    """Both steps are done. `response` is what the person sees next."""
    token, device_id = devices.remember(person["user_id"], request.cookies.get(app.config['DEVICE_COOKIE_NAME'], ''),
                                        devices.name_from(request.user_agent.string), 'remember' in request.form)
    if not start_session(person["user_id"], person["password_hash"], device_id):  # the password changed just now
        return redirect(url_for('login'))
    response.set_cookie(app.config['DEVICE_COOKIE_NAME'], token, max_age=devices.REMEMBERED, httponly=True,
                        secure=app.config['SESSION_COOKIE_SECURE'], samesite='Lax')
    app.logger.info(f"{person['email']} successfully logged in")
    return response


@app.route('/login/setup', methods=['GET', 'POST'])
def two_factor_setup():
    person = 'pending' in session and pending.find(session['pending'])
    if not person:
        return start_again()
    if not person["new_secret"]:
        return redirect(url_for('login_code'))
    return connect_phone(person, replacing=False)


def connect_phone(person, replacing):
    """Shows the key and checks that the app really has it before anything changes."""
    error = None
    if request.method == 'POST':
        step = two_factor.matching_step(person["new_secret"], request.form.get('code', ''), time.time())
        if step is not None:
            codes = store.turn_on(person["user_id"], person["password_hash"], person["new_secret"], step, replace=replacing)
            if not codes:  # set up in another browser, or the password changed, a moment ago
                return start_again()
            app.logger.info(f"{person['email']} -- turned on two-factor login")
            send_two_factor_on_email(person["email"])
            return let_in(person, app.make_response(render_template('recovery_codes.html', codes=codes)))
        error = "That code is not right. Wait for the next one and check that the phone's clock is set automatically."

    link = two_factor.setup_link(person["new_secret"], person["email"])
    return render_template('two_factor_setup.html', replacing=replacing, error=error, link=link, qr=two_factor.qr_svg(link),
                           key=two_factor.readable(person["new_secret"]))


def check_code(user_id, email, check):
    """For the 6 digits from the app. Runs `check` and counts it if the code was wrong. Returns its result, or None if there were too many wrong codes.
    Counted before checking, so that many guesses at the same moment can't all pass."""
    short, day = WRONG_CODES
    key = str(user_id)
    if limits.is_over("code", key, **day) or limits.hit("code", key, **short):
        app.logger.warning(f"Rate limit: too many wrong codes for {email}")
        return None
    try:
        correct = check()
    except Exception:  # our problem, not a wrong code
        limits.undo("code", key)
        raise
    if correct:
        limits.undo("code", key)
        return True
    app.logger.warning(f"Wrong code for {email}")
    if limits.is_over("code", key, **short):
        send_many_wrong_codes_email(email)
    return False


def use_recovery_code(user_id, email, code):
    """Not limited: these codes can't be guessed, and wrong codes typed by someone else must not lock the owner out."""
    left = store.use_recovery_code(user_id, code)
    if left is None:
        return False
    send_recovery_code_used_email(email, left)
    return True


@app.route('/login/code', methods=['GET', 'POST'])
def login_code():
    person = 'pending' in session and pending.find(session['pending'])
    if not person:
        return start_again()
    if person["new_secret"]:
        return redirect(url_for('two_factor_setup'))
    if request.method == 'GET':
        return render_template('login_code.html')

    user_id, email = person["user_id"], person["email"]
    lost_phone = 'recovery_code' in request.form

    if lost_phone:
        correct = use_recovery_code(user_id, email, request.form['recovery_code'])
    else:
        correct = check_code(user_id, email, lambda: store.use_code(user_id, request.form.get('code', '')))
    if correct:
        pending.end(session['pending'])
        if not lost_phone:
            return let_in(person, redirect(url_for('index')))
        response = let_in(person, redirect(url_for('connect_new_authenticator')))
        if 'sid' in session:
            # That may have been the last code, so a new phone must not need another one
            allow_new_phone(person)
        return response
    if correct is None:
        return render_template('login_code.html', lost_phone=lost_phone, error=TOO_MANY), 429
    return render_template('login_code.html', lost_phone=lost_phone, error=WRONG_CODE)


@app.route('/security')
@signed_in
def security():
    return render_template('security.html', devices=devices.of(g.user_id), codes_left=store.recovery_codes_left(g.user_id),
                           now=datetime.now(timezone.utc))


@app.route('/security/sign_out', methods=['POST'])
@signed_in
def sign_out_device():
    device_id = request.form.get('device', type=int)
    if 'all_others' in request.form:
        devices.sign_out_others(g.user_id, g.device_id)
    elif device_id:
        devices.sign_out(g.user_id, device_id)
    return redirect(url_for('security'))


def prove(title, text):
    """Asks for the password and a code again: a browser left open must not be enough to take over the account.
    Returns the account and None, or None and the page to show instead."""
    def page(error=None, status=200):
        return None, (render_template('prove.html', title=title, text=text, error=error), status)

    if request.method == 'GET':
        return page()
    limit = dict(WRONG_PASSWORDS, key=str(g.user_id))
    if limits.is_over(**limit):
        return page("Too many wrong passwords. Try again in 15 minutes.", 429)
    user = users.by_email(g.email)
    # The password first, so that a typo in it doesn't use up the code
    if not user or not check_password(request.form.get('password', ''), user["password_hash"]):
        limits.hit(**limit)
        return page("Wrong password")
    code = request.form.get('proof', '')
    if two_factor.looks_like_a_code(code):
        correct = check_code(user["id"], user["email"], lambda: store.use_code(user["id"], code))
    else:
        correct = use_recovery_code(user["id"], user["email"], code)
    if correct is None:
        return page(TOO_MANY, 429)
    return (user, None) if correct else page(WRONG_CODE)


def allow_new_phone(person):
    """This browser just proved who it is and has an hour to connect another phone."""
    session['new_phone'] = pending.start(person["user_id"], person["password_hash"], two_factor.new_secret())


def new_phone():
    person = session.get('new_phone') and pending.find(session['new_phone'])
    return person if person and person["user_id"] == g.user_id else None


@app.route('/security/authenticator', methods=['GET', 'POST'])
@signed_in
def new_authenticator():
    if new_phone():
        return redirect(url_for('connect_new_authenticator'))
    user, page = prove("New authenticator app", "For a new phone or another app. First show that it's you.")
    if page:
        return page
    allow_new_phone({"user_id": user["id"], "password_hash": user["password_hash"]})
    return redirect(url_for('connect_new_authenticator'))


@app.route('/security/authenticator/new', methods=['GET', 'POST'])
@signed_in
def connect_new_authenticator():
    person = new_phone()
    if not person:
        return redirect(url_for('new_authenticator'))
    return connect_phone(person, replacing=True)


@app.route('/security/recovery_codes', methods=['GET', 'POST'])
@signed_in
def new_recovery_codes():
    user, page = prove("New recovery codes", "You get 10 new codes, and the earlier ones stop working. First show that it's you.")
    if page:
        return page
    app.logger.info(f"{user['email']} -- new recovery codes")
    return render_template('recovery_codes.html', codes=store.replace_recovery_codes(user["id"]))
