"""Signing in: the password, then the code from the phone."""
import base64
import html
import os
import re
import time
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import unquote

from freezegun import freeze_time

from config import ProductionConfig
from store import devices, two_factor as store, users
from tests.base import AppTestCase, PASSWORD, app
from tests.test_addresses import PUBLIC
from utils import two_factor

EMAIL = "me@vsteschenko.me"
OTHER = "other@vsteschenko.me"
WRONG_CODE = "000000"


class StepsTestCase(AppTestCase):
    """Goes through the pages by hand: self.login() of the other tests does both steps at once."""

    def setUp(self):
        # The pool of connections measures real waiting time
        freezer = freeze_time("2026-09-21 12:00:10", ignore=["psycopg", "psycopg_pool"])
        self.clock = freezer.start()
        self.addCleanup(freezer.stop)
        super().setUp()
        self.create_verified_user(EMAIL)
        self.secrets = {}

    def later(self, **time_passed):
        self.clock.tick(timedelta(**time_passed))

    def password(self, email=EMAIL, password=PASSWORD, client=None):
        r = (client or self.client).post("/login", data=dict(email=email, password=password))
        return r.headers.get("Location") or r.get_data(as_text=True)

    def key_on(self, page):
        text = re.search(r'<code class="key">([^<]+)</code>', page).group(1).replace(" ", "")
        return base64.b32decode(text + "=" * (-len(text) % 8))

    def phone(self, email=EMAIL):
        return two_factor.code_for(self.secrets[email], int(time.time() // 30))

    def set_up(self, email=EMAIL, client=None, **form):
        """First login of this person. Returns the recovery codes."""
        client = client or self.client
        self.assertEqual(self.password(email, client=client), "/login/setup")
        self.secrets[email] = self.key_on(client.get("/login/setup").get_data(as_text=True))
        r = client.post("/login/setup", data=dict(code=self.phone(email), **form))
        self.assertEqual(r.status_code, 200)
        codes = re.findall(r"<li>([A-Z2-9-]{27})</li>", r.get_data(as_text=True))
        self.assertEqual(len(codes), 10)
        self.later(seconds=60)  # the next code on the phone
        return codes

    def code(self, code=None, client=None, **form):
        return (client or self.client).post("/login/code", data=dict(code=code or self.phone(), **form))

    def signed_in_as(self, client=None):
        r = (client or self.client).get("/")
        found = re.search(r'<details class="menu">.*?<p>([^<]+)</p>', r.get_data(as_text=True), re.S)
        return found and found.group(1)

    def sign_out(self, client=None):
        (client or self.client).post("/logout")

    def mails(self, *kinds):
        return [(kind, email, value) for kind, email, value in self.sent if kind in kinds]


class TwoStepsTests(StepsTestCase):
    def test_first_login_sets_up_the_phone(self):
        codes = self.set_up()
        self.assertEqual(self.signed_in_as(), EMAIL)
        self.assertEqual(self.mails("two_factor_on"), [("two_factor_on", EMAIL, None)])
        self.sign_out()
        self.assertEqual(self.password(), "/login/code")
        self.assertIsNone(self.signed_in_as())
        r = self.client.get("/login/code")
        self.assertIn('autocomplete="one-time-code"', r.get_data(as_text=True))
        self.assertIn('inputmode="numeric"', r.get_data(as_text=True))
        self.assertEqual(self.code().headers["Location"], "/")
        self.assertEqual(self.signed_in_as(), EMAIL)
        self.assertEqual(len(codes), 10)

    def test_setup_page(self):
        self.password()
        page = self.client.get("/login/setup").get_data(as_text=True)
        secret = self.key_on(page)
        link = html.unescape(re.search(r'href="(otpauth:[^"]+)"', page).group(1))
        self.assertEqual(link, two_factor.setup_link(secret, EMAIL))
        self.assertIn(two_factor.qr_svg(link), page)
        self.assertNotIn("style=", page)

    def test_codes_can_be_saved_as_a_file(self):
        self.password()
        self.secrets[EMAIL] = self.key_on(self.client.get("/login/setup").get_data(as_text=True))
        page = self.client.post("/login/setup", data=dict(code=self.phone())).get_data(as_text=True)
        file = unquote(html.unescape(re.search(r'href="data:text/plain;charset=utf-8,([^"]+)" download="ledger-recovery-codes.txt"', page).group(1)))
        for code in re.findall(r"<li>([A-Z2-9-]{27})</li>", page):
            self.assertIn(code, file)

    def test_a_known_device_needs_no_code_for_30_days(self):
        self.set_up()
        self.sign_out()
        self.password()
        self.code(remember="1")
        for days in (0, 15, 14.9):
            self.later(days=days)
            self.sign_out()
            self.assertEqual(self.password(), "/")
            self.assertEqual(self.signed_in_as(), EMAIL)
        self.assertEqual(self.password(client=app.test_client()), "/login/code")
        self.later(days=0.2)
        self.assertEqual(self.password(), "/login/code")

    def test_the_box_can_be_ticked_during_setup(self):
        self.set_up(remember="1")
        self.sign_out()
        self.assertEqual(self.password(), "/")

    def test_without_the_box_every_login_needs_a_code(self):
        self.set_up()
        for _ in range(2):
            self.sign_out()
            self.assertEqual(self.password(), "/login/code")
            self.code()
            self.later(seconds=60)

    def test_a_known_device_still_needs_the_password(self):
        self.set_up(remember="1")
        self.sign_out()
        self.assertIn("Invalid email or password", self.password(password="wrong password"))
        self.assertIsNone(self.signed_in_as())

    def test_two_people_on_one_browser(self):
        self.create_verified_user(OTHER)
        self.set_up(remember="1")
        before = self.client.get_cookie("device").value
        self.sign_out()
        self.set_up(OTHER)
        self.assertEqual(self.signed_in_as(), OTHER)
        self.sign_out()
        self.assertEqual(self.password(OTHER), "/login/code")  # not ticked by this person
        self.assertEqual(self.password(), "/")  # still known
        self.assertEqual(self.signed_in_as(), EMAIL)
        # Whoever copied the cookie before someone else signed in here has nothing
        self.assertNotEqual(self.client.get_cookie("device").value, before)
        thief = app.test_client()
        thief.set_cookie("device", before)
        self.assertEqual(self.password(client=thief), "/login/code")

    def test_recovery_code_signs_in_once(self):
        codes = self.set_up()
        self.sign_out()
        self.password()
        r = self.client.post("/login/code", data=dict(recovery_code=codes[0].lower()))
        self.assertEqual(r.headers["Location"], "/security/authenticator/new")
        self.assertEqual(self.signed_in_as(), EMAIL)
        self.assertEqual(self.mails("recovery_code_used"), [("recovery_code_used", EMAIL, 9)])
        self.sign_out()
        self.password()
        r = self.client.post("/login/code", data=dict(recovery_code=codes[0]))
        self.assertIn("wrong or was already used", r.get_data(as_text=True))
        self.assertIsNone(self.signed_in_as())

    def test_the_last_recovery_code_works_too(self):
        codes = self.set_up()
        self.sign_out()
        self.query("DELETE FROM recovery_codes WHERE hash != %s", two_factor.hash_recovery_code(codes[3]))
        self.password()
        self.assertEqual(self.client.post("/login/code", data=dict(recovery_code=codes[3])).status_code, 302)
        self.assertEqual(self.signed_in_as(), EMAIL)
        # The phone is gone and no code is left, so nothing more may be asked for before a new phone is connected
        self.later(minutes=25)
        self.assertEqual(self.client.get("/security/authenticator").headers["Location"], "/security/authenticator/new")
        page = self.client.get("/security/authenticator/new").get_data(as_text=True)
        self.assertIn("Not now", page)
        self.secrets[EMAIL] = self.key_on(page)
        r = self.client.post("/security/authenticator/new", data=dict(code=self.phone()))
        self.assertIn("Save your recovery codes", r.get_data(as_text=True))
        self.sign_out()
        self.later(seconds=60)
        self.password()
        self.assertEqual(self.code().headers["Location"], "/")

    def test_a_code_from_the_phone_does_not_allow_a_new_phone(self):
        self.set_up()
        self.sign_out()
        self.password()
        self.code()
        self.assertEqual(self.client.get("/security/authenticator/new").headers["Location"], "/security/authenticator")

    def test_device_cookie_on_the_real_site(self):
        self.set_up()
        names = [name for name in dir(ProductionConfig) if name.startswith(("SESSION_COOKIE", "DEVICE_COOKIE"))]
        browser = app.test_client()
        with patch.dict(app.config, {name: getattr(ProductionConfig, name) for name in names}):
            site = dict(base_url="https://ledger.vsteschenko.me")
            browser.post("/login", data=dict(email=EMAIL, password=PASSWORD), **site)
            r = browser.post("/login/code", data=dict(code=self.phone()), **site)
        cookie = next(c for c in r.headers.getlist("Set-Cookie") if c.startswith("__Host-device="))
        for part in ("Secure", "HttpOnly", "Path=/", "SameSite=Lax", f"Max-Age={30 * 24 * 3600}"):
            self.assertIn(part, cookie.split("; "))
        self.assertNotIn("Domain", cookie)
        value = cookie.split("=", 1)[1].split(";")[0]
        self.assertGreaterEqual(len(value), 43)
        self.assertEqual(self.query("SELECT count(*) FROM devices WHERE token_hash = %s", value), [(0,)])  # only its hash

    def test_old_devices_are_forgotten(self):
        self.set_up()
        self.later(days=31)
        self.password(client=(browser := app.test_client()))
        self.code(client=browser)
        self.assertEqual(self.query("SELECT count(*) FROM devices"), [(1,)])

    def test_device_names(self):
        mac = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:140.0) Gecko/20100101 Firefox/140.0"
        iphone = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
        windows = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
        android = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Mobile Safari/537.36"
        for text, name in ((mac, "Firefox on Mac"), (iphone + "Version/18.5 Mobile/15E148 Safari/604.1", "Safari on iPhone"),
                           (iphone + "CriOS/140.0 Mobile/15E148 Safari/604.1", "Chrome on iPhone"),
                           (iphone + "FxiOS/140.0 Mobile/15E148 Safari/605.1.15", "Firefox on iPhone"),
                           (windows, "Chrome on Windows"), (windows + " Edg/140.0.0.0", "Edge on Windows"),
                           (windows + " OPR/120.0", "Opera on Windows"), (android, "Chrome on Android"),
                           ("Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0", "Firefox on Linux"),
                           ("", "Unknown browser"), ("<b>curl</b>", "Unknown browser"), ("\0", "Unknown browser")):
            with self.subTest(name=name):
                self.assertEqual(devices.name_from(text), name)


class NotEnoughTests(StepsTestCase):
    def test_the_password_alone_opens_nothing(self):
        private = [(method, rule.rule) for rule in app.url_map.iter_rules() if rule.endpoint not in PUBLIC
                   for method in rule.methods - {"HEAD", "OPTIONS"}]
        self.assertGreater(len(private), 10)
        for state in ("/login/setup", "/login/code"):
            self.assertEqual(self.password(), state)
            for method, address in private:
                with self.subTest(state=state, method=method, address=address):
                    r = self.client.open(address, method=method)
                    self.assertEqual((r.status_code, r.headers.get("Location")), (302, "/login"))
            self.set_up() if state == "/login/setup" else None
            self.sign_out()

    def test_each_page_only_in_its_turn(self):
        for address in ("/login/setup", "/login/code"):
            self.assertEqual(self.client.get(address).headers["Location"], "/login")
            self.assertEqual(self.client.post(address, data=dict(code="123456")).headers["Location"], "/login")
        self.password()
        self.assertEqual(self.client.get("/login/code").headers["Location"], "/login/setup")
        self.set_up()
        for address in ("/login/setup", "/login/code"):
            self.assertEqual(self.client.get(address).headers["Location"], "/")
        self.sign_out()
        self.password()
        # Someone with only the password can't put their own phone in place of the real one
        self.assertEqual(self.client.get("/login/setup").headers["Location"], "/login/code")
        self.assertEqual(self.client.post("/login/setup", data=dict(code=self.phone())).headers["Location"], "/login/code")

    def test_a_setup_started_earlier_cannot_replace_the_phone(self):
        """Someone who knows the password opened the setup page before the owner set up their phone."""
        stranger = app.test_client()
        self.password(client=stranger)
        secret = self.key_on(stranger.get("/login/setup").get_data(as_text=True))
        self.set_up()
        r = stranger.post("/login/setup", data=dict(code=two_factor.code_for(secret, int(time.time() // 30))))
        self.assertEqual(r.headers["Location"], "/login")
        self.assertIsNone(self.signed_in_as(stranger))
        self.assertEqual(self.signed_in_as(), EMAIL)
        user = users.by_email(EMAIL)
        self.assertIsNone(store.turn_on(user["id"], user["password_hash"], secret, 1))  # also at the same moment

    def test_setup_needs_a_right_code(self):
        self.password()
        self.key_on(self.client.get("/login/setup").get_data(as_text=True))
        r = self.client.post("/login/setup", data=dict(code="12345"))
        self.assertIn("That code is not right", r.get_data(as_text=True))
        self.assertIsNone(self.signed_in_as())
        self.assertEqual(self.query("SELECT count(*) FROM two_factor"), [(0,)])

    def test_setup_shows_the_same_key_after_a_reload_or_in_a_second_tab(self):
        self.password()
        key = self.key_on(self.client.get("/login/setup").get_data(as_text=True))
        self.assertEqual(self.key_on(self.client.get("/login/setup").get_data(as_text=True)), key)
        self.assertEqual(self.key_on(self.client.post("/login/setup", data=dict(code="1")).get_data(as_text=True)), key)
        self.later(minutes=55)  # installing the app took long
        self.assertEqual(self.client.get("/login/setup").status_code, 200)
        self.later(minutes=6)
        self.assertEqual(self.client.get("/login/setup").headers["Location"], "/login")
        self.password()
        self.assertEqual(self.key_on(self.client.get("/login/setup").get_data(as_text=True)), key)
        self.create_verified_user(OTHER)
        self.password(OTHER)
        self.assertNotEqual(self.key_on(self.client.get("/login/setup").get_data(as_text=True)), key)

    def test_the_second_step_has_ten_minutes(self):
        self.set_up()
        self.sign_out()
        self.password()
        self.later(minutes=10, seconds=1)
        self.assertEqual(self.code().headers["Location"], "/login")
        self.assertIsNone(self.signed_in_as())
        self.password()
        self.later(minutes=9, seconds=50)
        self.assertEqual(self.code().headers["Location"], "/")

    def reset_password(self, new="changed password"):
        other = app.test_client()
        other.post("/forgot_password", data=dict(email=EMAIL))
        other.post("/reset_password", data=dict(token=self.last_token("reset_password"), new_password=new, confirm_password=new))

    def test_a_changed_password_ends_a_waiting_login(self):
        self.password()
        secret = self.key_on(self.client.get("/login/setup").get_data(as_text=True))
        self.reset_password()
        r = self.client.post("/login/setup", data=dict(code=two_factor.code_for(secret, int(time.time() // 30))))
        self.assertEqual(r.headers["Location"], "/login")
        self.assertEqual(self.query("SELECT count(*) FROM two_factor"), [(0,)])

        user = self.query("SELECT id FROM users")[0][0]
        self.assertIsNone(store.turn_on(user, "an old hash", secret, 1))  # also if it changes at the same moment

    def test_a_reset_keeps_the_phone_and_forgets_known_devices(self):
        self.set_up(remember="1")
        self.reset_password()
        self.assertEqual(self.mails("password_changed"), [("password_changed", EMAIL, None)])
        self.assertIsNone(self.signed_in_as())
        self.assertEqual(self.password(password="changed password"), "/login/code")
        self.assertEqual(self.code().headers["Location"], "/")

    def test_changing_the_password_sends_an_email_and_keeps_this_device(self):
        self.set_up(remember="1")
        new = "changed password"
        r = self.client.post("/change_password", data=dict(current_password=PASSWORD, new_password=new, confirm_password=new))
        self.assertIn("changed successfully", r.get_data(as_text=True))
        self.assertEqual(self.mails("password_changed"), [("password_changed", EMAIL, None)])
        self.assertEqual(self.signed_in_as(), EMAIL)
        self.assertEqual(self.query("SELECT count(*) FROM sessions WHERE device_id IS NOT NULL"), [(1,)])

    def test_sessions_from_before_this_version_end(self):
        """Signed in with only the password, so they need the second step too."""
        user = users.by_email(EMAIL)
        self.set_up()
        self.query("DELETE FROM two_factor")
        self.assertIsNone(self.signed_in_as())
        self.query("INSERT INTO sessions(token_hash, user_id, created_at, last_seen) VALUES ('old', %s, now(), now())", user["id"])
        self.set_up(client=app.test_client())
        self.assertEqual(self.query("SELECT count(*) FROM sessions WHERE token_hash = 'old'"), [(0,)])

    def test_sessions_of_the_previous_version_are_never_accepted(self):
        """If that version has to come back for a while, it signs people in with the password only."""
        self.set_up()
        self.query("UPDATE sessions SET device_id = NULL")
        self.assertIsNone(self.signed_in_as())


class WrongKeyTests(StepsTestCase):
    """TWO_FACTOR_KEY on the server is not the one the secrets were stored with."""

    def test_it_is_noticed_and_recovery_codes_still_work(self):
        codes = self.set_up()
        self.sign_out()
        half_way = app.test_client()
        self.create_verified_user(OTHER)
        self.password(OTHER, client=half_way)
        self.password()
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        with patch.dict(os.environ, TWO_FACTOR_KEY="22" * 32):
            self.assertEqual(self.client.get("/healthz").status_code, 503)  # a deploy goes back to the previous version
            for _ in range(7):
                r = self.code()
                self.assertEqual(r.status_code, 503)
                self.assertIn("recovery code", r.get_data(as_text=True))
            self.assertEqual(half_way.get("/login/setup").headers["Location"], "/login")
            self.assertEqual(self.password(OTHER, client=half_way), "/login/setup")
            self.assertEqual(half_way.get("/login/setup").status_code, 200)
            self.assertEqual(self.client.post("/login/code", data=dict(recovery_code=codes[0])).status_code, 302)
        self.sign_out()
        self.password()
        self.assertEqual(self.code().headers["Location"], "/")  # nothing was counted or lost


class LimitTests(StepsTestCase):
    def setUp(self):
        super().setUp()
        self.recovery = self.set_up()
        self.sign_out()
        self.password()

    def wrong(self, times):
        for _ in range(times):
            self.assertIn("wrong or was already used", self.code(WRONG_CODE).get_data(as_text=True))

    def test_five_wrong_codes_in_15_minutes(self):
        self.wrong(4)
        self.assertEqual(self.mails("many_wrong_codes"), [])
        self.wrong(1)
        self.assertEqual(self.mails("many_wrong_codes"), [("many_wrong_codes", EMAIL, None)])
        r = self.code()
        self.assertEqual(r.status_code, 429)
        self.assertIn("Too many wrong codes", r.get_data(as_text=True))
        other = app.test_client()
        self.password(client=other)
        self.assertEqual(self.code(client=other).status_code, 429)  # counted for the account, not the browser
        self.assertEqual(len(self.mails("many_wrong_codes")), 1)
        self.later(minutes=16)
        self.password()
        self.assertEqual(self.code().headers["Location"], "/")

    def test_recovery_codes_work_after_too_many_wrong_codes(self):
        """They are too long to guess. Someone else's wrong codes must not take away the owner's way in."""
        for _ in range(10):
            r = self.client.post("/login/code", data=dict(recovery_code="wrong"))
            self.assertEqual(r.status_code, 200)
        self.wrong(5)
        self.assertEqual(self.client.post("/login/code", data=dict(recovery_code=self.recovery[0])).status_code, 302)
        self.assertEqual(self.signed_in_as(), EMAIL)

    def test_twenty_wrong_codes_in_a_day(self):
        for _ in range(4):
            self.wrong(5)
            self.later(minutes=16)
            self.password()
        self.assertEqual(self.code().status_code, 429)
        self.later(hours=23)
        self.password()
        self.assertEqual(self.code().headers["Location"], "/")

    def test_right_codes_do_not_count(self):
        self.wrong(4)
        for _ in range(7):
            self.assertEqual(self.code().headers["Location"], "/")
            self.sign_out()
            self.later(seconds=30)
            self.password()
        self.wrong(1)
        self.assertEqual(self.code().status_code, 429)

    def test_an_empty_field_is_a_wrong_code(self):
        for form in ({}, dict(code=""), dict(recovery_code=""), dict(code="\0"), dict(recovery_code="\0")):
            self.assertIn(self.client.post("/login/code", data=form).status_code, (200, 400), form)
        self.assertIsNone(self.signed_in_as())
