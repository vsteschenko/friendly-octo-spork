import unittest
from unittest.mock import patch

import bcrypt

from tests.base import AppTestCase, PASSWORD, app
from tests.conftest import REAL_COST
from store import users
from utils import passwords
from utils.passwords import check_password, hash_password, password_problem

EMAIL = "me@vsteschenko.me"
LEAKED = "This password is on lists of leaked passwords. Choose another one."


def old_hash(password):
    """The way Ledger stored passwords until 2027."""
    return bcrypt.hashpw(password.encode()[:72], bcrypt.gensalt(4)).decode()


class HashTests(unittest.TestCase):
    def test_new_passwords_use_argon2id(self):
        with patch.multiple(passwords, PASSES=REAL_COST[0], MEMORY=REAL_COST[1]):
            stored = hash_password(PASSWORD)
        self.assertTrue(stored.startswith("$argon2id$v=19$m=19456,t=2,p=1$"), stored)
        self.assertTrue(check_password(PASSWORD, stored))
        self.assertFalse(check_password(PASSWORD + "x", stored))
        self.assertNotEqual(stored, hash_password(PASSWORD))

    def test_every_character_of_a_long_password_counts(self):
        stored = hash_password("ж" * 128)
        self.assertTrue(check_password("ж" * 128, stored))
        self.assertFalse(check_password("ж" * 127 + "з", stored))

    def test_a_damaged_hash_is_a_wrong_password(self):
        for stored in ("", "$argon2id$broken", hash_password(PASSWORD)[:-3], "$2b$04$broken", "junk"):
            with self.subTest(stored=stored):
                self.assertFalse(check_password(PASSWORD, stored))


class OldPasswordTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.create_verified_user(EMAIL)

    def stored(self):
        return self.query("SELECT password_hash FROM users")[0][0]

    def test_signing_in_converts_it(self):
        for password in (PASSWORD, "short", "a1" * 50):  # also those today's rules would refuse
            with self.subTest(password=password):
                self.client = app.test_client()
                self.query("UPDATE users SET password_hash = %s", old_hash(password))
                self.assertEqual(self.login(EMAIL, "wrong").status_code, 200)
                self.assertTrue(self.stored().startswith("$2b$"))
                self.assertEqual(self.login(EMAIL, password).headers.get("Location"), "/")
                self.assertTrue(self.stored().startswith("$argon2id$"))
                self.assertEqual(self.client.get("/").status_code, 200)
                self.assertEqual(self.login(EMAIL, password).headers.get("Location"), "/")

    def test_a_new_password_is_never_replaced_by_the_old_one(self):
        """Someone changes the password while a login with the old one is being converted."""
        self.query("UPDATE users SET password_hash = %s", old_hash(PASSWORD))
        new = hash_password("brand new password")
        real = users.convert_password

        def change_first(*args):
            self.query("UPDATE users SET password_hash = %s", new)
            return real(*args)

        with patch("store.users.convert_password", change_first):
            r = self.login(EMAIL)
        self.assertIn("Invalid email or password", r.get_data(as_text=True))
        self.assertEqual(self.stored(), new)

    def test_two_logins_at_once_both_get_in(self):
        self.query("UPDATE users SET password_hash = %s", old_hash(PASSWORD))
        real = users.convert_password

        def other_login_first(*args):
            self.query("UPDATE users SET password_hash = %s", hash_password(PASSWORD))
            return real(*args)

        with patch("store.users.convert_password", other_login_first):
            self.assertEqual(self.login(EMAIL).headers.get("Location"), "/")
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_too_busy_to_convert_is_not_an_error(self):
        self.query("UPDATE users SET password_hash = %s", old_hash(PASSWORD))
        with patch("CRUD.user.hash_password", side_effect=passwords.TooManyLogins):
            self.assertEqual(self.login(EMAIL).headers.get("Location"), "/")
        self.assertTrue(self.stored().startswith("$2b$"))


class RuleTests(unittest.TestCase):
    def test_accepted(self):
        for password in ("correct horse battery", "ж" * 128, "x" * 64 + "y" * 64, "длинный пароль"):
            with self.subTest(password=password):
                self.assertIsNone(password_problem(password, EMAIL))

    def test_length(self):
        self.assertEqual(password_problem("", EMAIL), "Password required")
        for password in ("abcdefgh9", "жжжжжжжжж"):
            self.assertEqual(password_problem(password, EMAIL), "Password must be at least 10 characters long")
        for letter in "xж":
            self.assertEqual(password_problem(letter * 129, EMAIL), "Password is too long: use up to 128 characters")

    def test_known_passwords(self):
        for password in ("1234567890", "PASSWORD123", "qwertyuiop"):
            self.assertEqual(password_problem(password, EMAIL), LEAKED)
        self.assertIsNone(password_problem("1234567890 and more", EMAIL))  # only the whole password counts

    def test_own_email(self):
        for password in ("someone.long@vsteschenko.me", "Someone.Long"):
            self.assertEqual(password_problem(password, "someone.long@vsteschenko.me"), "Your email can't be your password")


class RulesOnEveryFormTests(AppTestCase):
    def test_sign_up_change_and_reset(self):
        def text(response):
            return response.get_data(as_text=True)
        self.assertIn(LEAKED, text(self.signup(EMAIL, "password123")))
        self.create_verified_user(EMAIL)
        self.login(EMAIL)
        for new, message in (("password123", LEAKED), (EMAIL, "be your password")):
            self.assertIn(message, text(self.client.post("/change_password", data=dict(
                current_password=PASSWORD, new_password=new, confirm_password=new))))
        other = app.test_client()
        other.post("/forgot_password", data=dict(email=EMAIL))
        for new, message in (("password123", LEAKED), (EMAIL, "be your password")):
            self.assertIn(message, text(other.post("/reset_password", data=dict(
                token=self.last_token("reset_password"), new_password=new, confirm_password=new))))
