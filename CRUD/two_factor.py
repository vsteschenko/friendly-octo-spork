"""The second step of signing in: the code from the phone."""
import time

from flask import g, redirect, render_template, request, session, url_for

from app import app
from CRUD.user import start_session
from emails import send_many_wrong_codes_email, send_recovery_code_used_email, send_two_factor_on_email
from store import devices, limits, pending, two_factor as store
from utils import two_factor

WRONG_CODES = ({"limit": 5, "window_seconds": 15 * 60}, {"limit": 20, "window_seconds": 24 * 3600})


def waiting_login():
    return pending.find(session['pending']) if 'pending' in session else None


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
    person = waiting_login()
    if not person:
        return start_again()
    if not person["new_secret"]:
        return redirect(url_for('login_code'))

    error = None
    if request.method == 'POST':
        step = two_factor.matching_step(person["new_secret"], request.form.get('code', ''), time.time())
        if step is not None:
            codes = store.turn_on(person["user_id"], person["password_hash"], person["new_secret"], step)
            if not codes:  # set up in another browser, or the password changed, a moment ago
                return start_again()
            app.logger.info(f"{person['email']} -- turned on two-factor login")
            send_two_factor_on_email(person["email"])
            return let_in(person, app.make_response(render_template('recovery_codes.html', codes=codes)))
        error = "That code is not right. Wait for the next one and check that the phone's clock is set automatically."

    link = two_factor.setup_link(person["new_secret"], person["email"])
    return render_template('two_factor_setup.html', error=error, link=link, qr=two_factor.qr_svg(link),
                           key=two_factor.readable(person["new_secret"]))


def check_code(user_id, email, check):
    """Runs `check` and counts it if the code was wrong. Returns its result, or None if there were too many wrong codes.
    Counted before checking, so that many guesses at the same moment can't all pass."""
    short, day = WRONG_CODES
    key = str(user_id)
    if limits.is_over("code", key, **day) or limits.hit("code", key, **short):
        app.logger.warning(f"Rate limit: too many wrong codes for {email}")
        return None
    if check():
        limits.undo("code", key)
        return True
    app.logger.warning(f"Wrong code for {email}")
    if limits.is_over("code", key, **short):
        send_many_wrong_codes_email(email)
    return False


@app.route('/login/code', methods=['GET', 'POST'])
def login_code():
    person = waiting_login()
    if not person:
        return start_again()
    if person["new_secret"]:
        return redirect(url_for('two_factor_setup'))
    if request.method == 'GET':
        return render_template('login_code.html')

    user_id, email = person["user_id"], person["email"]
    lost_phone = 'recovery_code' in request.form

    def check():
        if not lost_phone:
            return store.use_code(user_id, request.form.get('code', ''))
        left = store.use_recovery_code(user_id, request.form['recovery_code'])
        if left is None:
            return False
        send_recovery_code_used_email(email, left)
        return True

    correct = check_code(user_id, email, check)
    if correct:
        pending.end(session['pending'])
        return let_in(person, redirect(url_for('index')))
    if correct is None:
        return render_template('login_code.html', lost_phone=lost_phone, error="Too many wrong codes. Please try again later."), 429
    return render_template('login_code.html', lost_phone=lost_phone, error="This code is wrong or was already used.")
