"""The page where people manage their devices, phone and recovery codes, and the reset for a lost phone."""
import re
from unittest.mock import patch

import reset_2fa
from store import two_factor as store
from tests.base import PASSWORD, app
from tests.test_login_steps import EMAIL, OTHER, WRONG_CODE, StepsTestCase

FIREFOX = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:140.0) Gecko/20100101 Firefox/140.0"}


class SecurityTestCase(StepsTestCase):
    def setUp(self):
        super().setUp()
        self.codes = self.set_up(remember="1")

    def another_browser(self, email=EMAIL, **form):
        browser = app.test_client()
        browser.environ_base["HTTP_USER_AGENT"] = FIREFOX["User-Agent"]
        self.password(email, client=browser)
        self.assertEqual(self.code(self.phone(email), client=browser, **form).headers["Location"], "/")
        self.later(seconds=30)
        return browser

    def page(self, client=None):
        r = (client or self.client).get("/security")
        self.assertEqual(r.status_code, 200)
        return r.get_data(as_text=True)

    def device_id(self, name):
        return self.query("SELECT id FROM devices WHERE name = %s", name)[0][0]


class DevicesTests(SecurityTestCase):
    def sign_out_device(self, client=None, **form):
        return (client or self.client).post("/security/sign_out", data=form)

    def test_list(self):
        self.another_browser()
        page = self.page()
        self.assertIn("Firefox on Mac", page)
        self.assertEqual(page.count("This device"), 1)
        self.assertIn('<a href="/security">', self.client.get("/").get_data(as_text=True))

    def test_signing_out_a_device_ends_it_at_once(self):
        other = self.another_browser(remember="1")
        self.assertEqual(self.sign_out_device(device=self.device_id("Firefox on Mac")).headers["Location"], "/security")
        self.assertIsNone(self.signed_in_as(other))
        self.assertEqual(self.password(client=other), "/login/code")  # the ticked box is forgotten too
        self.assertEqual(self.signed_in_as(), EMAIL)
        self.assertNotIn("Firefox on Mac", self.page())

    def test_signing_out_all_others(self):
        others = [self.another_browser(), self.another_browser()]
        self.sign_out_device(all_others="1")
        self.assertEqual([self.signed_in_as(other) for other in others], [None, None])
        self.assertEqual(self.signed_in_as(), EMAIL)
        self.sign_out()
        self.assertEqual(self.password(), "/")  # this one is still known

    def test_signing_out_this_device(self):
        self.sign_out_device(device=self.device_id("Unknown browser"))
        self.assertIsNone(self.signed_in_as())
        self.assertEqual(self.password(), "/login/code")

    def test_nobody_can_sign_out_someone_else(self):
        self.create_verified_user(OTHER)
        browser = app.test_client()
        self.set_up(OTHER, client=browser)
        mine = self.query("SELECT d.id FROM devices d JOIN users u ON u.id = d.user_id WHERE u.email = %s", EMAIL)[0][0]
        self.sign_out_device(client=browser, device=mine)
        self.sign_out_device(client=browser, all_others="1")
        self.assertEqual(self.signed_in_as(), EMAIL)
        self.assertEqual(self.signed_in_as(browser), OTHER)

    def test_nonsense(self):
        for form in ({}, dict(device=""), dict(device="x"), dict(device="-1"), dict(device="9" * 30), dict(device="1\0")):
            self.assertIn(self.sign_out_device(**form).status_code, (302, 400), form)
        self.assertEqual(self.signed_in_as(), EMAIL)


class NewPhoneTests(SecurityTestCase):
    def prove(self, address, password=PASSWORD, code=None, client=None):
        return (client or self.client).post(address, data=dict(password=password, proof=code or self.phone()))

    def test_new_authenticator(self):
        other = self.another_browser(remember="1")
        r = self.prove("/security/authenticator")
        self.assertEqual(r.headers["Location"], "/security/authenticator/new")
        old = self.secrets[EMAIL]
        new = self.key_on(self.client.get("/security/authenticator/new").get_data(as_text=True))
        self.assertEqual(self.key_on(self.client.get("/security/authenticator/new").get_data(as_text=True)), new)  # after a reload
        self.assertNotEqual(new, old)
        self.assertEqual(self.signed_in_as(other), EMAIL)  # nothing changed yet

        self.assertIn("That code is not right", self.client.post("/security/authenticator/new", data=dict(code=WRONG_CODE)).get_data(as_text=True))
        self.secrets[EMAIL] = new
        page = self.client.post("/security/authenticator/new", data=dict(code=self.phone())).get_data(as_text=True)
        codes = re.findall(r"<li>([A-Z2-9-]{27})</li>", page)
        self.assertEqual(len(codes), 10)
        self.assertEqual(self.mails("two_factor_on")[1:], [("two_factor_on", EMAIL, None)])
        self.assertIsNone(self.signed_in_as(other))
        self.assertEqual(self.signed_in_as(), EMAIL)

        self.later(seconds=60)
        self.assertEqual(self.password(client=other), "/login/code")  # known devices were known by the old phone
        self.secrets[EMAIL] = old
        self.assertEqual(self.code(client=other).status_code, 200)
        self.secrets[EMAIL] = new
        self.assertEqual(self.code(client=other).status_code, 302)
        user_id = self.query("SELECT id FROM users")[0][0]
        self.assertIsNone(store.use_recovery_code(user_id, self.codes[0]))
        self.assertEqual(store.use_recovery_code(user_id, codes[0]), 9)

    def test_lost_phone_with_a_recovery_code(self):
        r = self.prove("/security/authenticator", code=self.codes[0])
        self.assertEqual(r.headers["Location"], "/security/authenticator/new")
        self.assertEqual(self.mails("recovery_code_used"), [("recovery_code_used", EMAIL, 9)])

    def test_the_new_phone_needs_the_proof_first(self):
        self.assertEqual(self.client.get("/security/authenticator/new").headers["Location"], "/security/authenticator")
        self.assertEqual(self.client.post("/security/authenticator/new", data=dict(code="1")).headers["Location"], "/security/authenticator")
        self.prove("/security/authenticator")
        for _ in range(3):
            self.assertEqual(self.signed_in_as(), EMAIL)  # still active, or the session itself would end
            self.later(minutes=21)
        self.assertEqual(self.client.get("/security/authenticator/new").headers["Location"], "/security/authenticator")

    def test_a_half_finished_login_is_not_a_proof(self):
        """The same kind of row waits for a login and for a new phone. One must not pass for the other."""
        self.prove("/security/authenticator")
        self.assertEqual(self.client.get("/login/setup").headers["Location"], "/")
        self.sign_out()
        self.assertEqual(self.client.get("/login/setup").headers["Location"], "/login")
        self.assertEqual(self.client.get("/security/authenticator/new").headers["Location"], "/login")

    def test_new_recovery_codes(self):
        page = self.prove("/security/recovery_codes").get_data(as_text=True)
        codes = re.findall(r"<li>([A-Z2-9-]{27})</li>", page)
        self.assertEqual(len(codes), 10)
        user_id = self.query("SELECT id FROM users")[0][0]
        self.assertIsNone(store.use_recovery_code(user_id, self.codes[0]))
        self.assertEqual(store.use_recovery_code(user_id, codes[0]), 9)
        self.assertEqual(self.signed_in_as(), EMAIL)

    def test_wrong_password_or_code(self):
        for address in ("/security/authenticator", "/security/recovery_codes"):
            self.assertIn("Wrong password", self.prove(address, password="wrong password").get_data(as_text=True))
            self.assertIn("wrong or was already used", self.prove(address, code=WRONG_CODE).get_data(as_text=True))
        self.assertEqual(self.query("SELECT count(*) FROM recovery_codes"), [(10,)])
        self.assertEqual(self.client.get("/security/authenticator/new").headers["Location"], "/security/authenticator")

    def test_a_wrong_password_does_not_use_up_the_code(self):
        code = self.phone()
        self.prove("/security/recovery_codes", password="wrong password", code=code)
        self.assertIn("Save your recovery codes", self.prove("/security/recovery_codes", code=code).get_data(as_text=True))

    def test_wrong_ones_count(self):
        for _ in range(3):
            self.prove("/security/recovery_codes", code=WRONG_CODE)
        for _ in range(2):
            self.prove("/security/authenticator", code=WRONG_CODE)
        self.assertEqual(self.prove("/security/recovery_codes").status_code, 429)
        self.assertEqual(len(self.mails("many_wrong_codes")), 1)
        other = app.test_client()
        self.password(client=other)
        self.assertEqual(self.code(client=other).status_code, 429)  # the same count as at login

    def test_wrong_passwords_count(self):
        for _ in range(5):
            self.prove("/security/recovery_codes", password="wrong password")
        self.assertEqual(self.prove("/security/recovery_codes").status_code, 429)
        r = self.client.post("/change_password", data=dict(current_password=PASSWORD, new_password="n" * 12, confirm_password="n" * 12))
        self.assertEqual(r.status_code, 429)


class ResetTests(SecurityTestCase):
    def run_reset(self, *answers):
        said = []
        with patch("builtins.input", side_effect=answers), patch("builtins.print", lambda *text, **_: said.append(" ".join(map(str, text)))):
            code = reset_2fa.main()
        return code, "\n".join(said)

    def rows(self):
        return [self.query(f"SELECT count(*) FROM {table}")[0][0]
                for table in ("two_factor", "recovery_codes", "devices", "sessions")]

    def test_lost_everything(self):
        self.add_old_entry(EMAIL, -1234, "2026-03-10 10:00:00", "grocery", "expense", "Shop", None)
        self.create_verified_user(OTHER)
        other = app.test_client()
        self.set_up(OTHER, client=other)
        code, said = self.run_reset(f" {EMAIL.upper()} ", "yes")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.mails("two_factor_reset"), [("two_factor_reset", EMAIL, None)])
        self.assertEqual(self.rows(), [1, 10, 1, 1])  # the other person's
        self.assertEqual(self.signed_in_as(other), OTHER)
        self.assertEqual(self.query("SELECT count(*) FROM entries"), [(1,)])
        self.assertEqual(self.password(), "/login/setup")

    def test_nothing_happens_without_a_yes(self):
        before = self.rows()
        for answers in ((EMAIL, "no"), (EMAIL, ""), (EMAIL, "y"), ("nobody@vsteschenko.me",), ("",)):
            code, _ = self.run_reset(*answers)
            self.assertEqual(code, 1)
        self.assertEqual((self.rows(), self.mails("two_factor_reset")), (before, []))
