"""The code from the phone and the recovery codes, without the pages that ask for them."""
import os
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

from nacl.exceptions import CryptoError

from store import two_factor as store
from tests import pg
from tests.base import AppTestCase
from utils import two_factor

SECRET = b"12345678901234567890"  # the one in RFC 6238
NOW = 1_800_000_015  # the middle of a step


def code_at(secret, moment):
    """What the phone shows."""
    return two_factor.code_for(secret, int(moment // 30))


class CodeTests(unittest.TestCase):
    def test_values_from_the_standard(self):
        for moment, code in ((59, "287082"), (1111111109, "081804"), (1111111111, "050471"),
                             (1234567890, "005924"), (2000000000, "279037"), (20000000000, "353130")):
            with self.subTest(moment=moment):
                self.assertEqual(two_factor.matching_step(SECRET, code, moment), moment // 30)

    def test_clock_may_be_one_step_off(self):
        for steps, works in ((-2, False), (-1, True), (0, True), (1, True), (2, False)):
            with self.subTest(steps=steps):
                found = two_factor.matching_step(SECRET, code_at(SECRET, NOW + 30 * steps), NOW)
                self.assertEqual(found, NOW // 30 + steps if works else None)

    def test_spaces_are_fine_and_anything_else_is_not(self):
        code = code_at(SECRET, NOW)
        for text in (f"{code[:3]} {code[3:]}", f" {code}\n", f"{code[:3]}\u00a0{code[3:]}"):
            self.assertEqual(two_factor.matching_step(SECRET, text, NOW), NOW // 30, repr(text))
        arabic = "".join(chr(0x660 + int(digit)) for digit in code)
        for text in ("", " ", code[:5], code + "0", "abcdef", arabic, "²²²²²²", "\x00" * 6, "9" * 10000):
            self.assertIsNone(two_factor.matching_step(SECRET, text, NOW), repr(text[:20]))

    def test_new_secrets(self):
        secrets = {two_factor.new_secret() for _ in range(20)}
        self.assertEqual((len(secrets), {len(secret) for secret in secrets}), (20, {20}))

    def test_link_for_the_authenticator(self):
        link = urlsplit(two_factor.setup_link(SECRET, "a+b&c@vsteschenko.me"))
        self.assertEqual((link.scheme, link.netloc, unquote(link.path)), ("otpauth", "totp", "/Ledger:a+b&c@vsteschenko.me"))
        self.assertEqual(parse_qs(link.query), {"secret": ["GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"], "issuer": ["Ledger"]})

    def test_qr_picture_needs_no_inline_styles(self):
        """The Content-Security-Policy would block them."""
        picture = two_factor.qr_svg(two_factor.setup_link(SECRET, "anna@vsteschenko.me"))
        self.assertTrue(picture.startswith("<svg") and picture.endswith("</svg>"), picture[:80])
        for part in ("style", "<script", "GEZDGNBV"):
            self.assertNotIn(part, picture)


class KeyTests(unittest.TestCase):
    def test_only_the_same_person_and_key_can_open_a_secret(self):
        stored = two_factor.encrypt(SECRET, 1)
        self.assertNotIn(SECRET, stored)
        self.assertNotEqual(stored, two_factor.encrypt(SECRET, 1))
        self.assertEqual(two_factor.decrypt(stored, 1), SECRET)
        with self.assertRaises(CryptoError):
            two_factor.decrypt(stored, 2)
        with patch.dict(os.environ, TWO_FACTOR_KEY="22" * 32), self.assertRaises(CryptoError):
            two_factor.decrypt(stored, 1)

    def test_app_does_not_start_without_a_good_key(self):
        def start(key):
            return subprocess.run([sys.executable, "-c", "import app"], cwd=pg.ROOT, capture_output=True, text=True,
                                  env={**os.environ, "TWO_FACTOR_KEY": key})

        with ThreadPoolExecutor(3) as threads:
            bad = ("", "ab" * 31, "xy" * 32)
            for key, result in zip(bad, threads.map(start, bad)):
                with self.subTest(key=key):
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("TWO_FACTOR_KEY", result.stderr)
                    if key:
                        self.assertNotIn(key, result.stdout + result.stderr)
        self.assertEqual(start("ab" * 32).returncode, 0)


class StoreTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.anna, self.boris = [self.query(
            "INSERT INTO users(email, password_hash, is_verified) VALUES (%s, 'x', true) RETURNING id", email)[0][0]
            for email in ("anna@vsteschenko.me", "boris@vsteschenko.me")]
        clock = patch("store.two_factor.time.time", lambda: self.now)
        self.now = NOW
        clock.start()
        self.addCleanup(clock.stop)

    def turn_on(self, user_id=None, secret=SECRET, **options):
        """Turned on a minute ago, so the code of this moment was not used yet."""
        return store.turn_on(user_id or self.anna, "x", secret, self.now // 30 - 2, **options)

    def test_on_and_off(self):
        self.assertFalse(store.is_on(self.anna))
        codes = self.turn_on()
        self.assertTrue(store.is_on(self.anna))
        self.assertFalse(store.is_on(self.boris))
        store.turn_off(self.anna)
        self.assertFalse(store.is_on(self.anna))
        self.assertFalse(store.use_code(self.anna, code_at(SECRET, NOW)))
        self.assertIsNone(store.use_recovery_code(self.anna, codes[0]))

    def test_secret_is_stored_encrypted_for_this_person(self):
        self.turn_on()
        self.turn_on(self.boris, b"another secret 20 by")
        self.assertNotIn(SECRET, bytes(self.query("SELECT secret FROM two_factor WHERE user_id = %s", self.anna)[0][0]))
        self.query("UPDATE two_factor SET secret = (SELECT secret FROM two_factor WHERE user_id = %s) WHERE user_id = %s",
                   self.anna, self.boris)
        with self.assertRaises(CryptoError):
            store.use_code(self.boris, code_at(SECRET, NOW))

    def test_a_code_works_once(self):
        self.turn_on()
        code = code_at(SECRET, NOW)
        self.assertFalse(store.use_code(self.boris, code))
        self.assertTrue(store.use_code(self.anna, code))
        self.assertFalse(store.use_code(self.anna, code))
        self.assertFalse(store.use_code(self.anna, code_at(SECRET, NOW - 30)))  # older than the one just used
        self.now += 30
        self.assertFalse(store.use_code(self.anna, code))
        self.assertTrue(store.use_code(self.anna, code_at(SECRET, NOW + 30)))

    def test_the_code_that_turned_it_on_is_used_up(self):
        store.turn_on(self.anna, "x", SECRET, NOW // 30)
        self.assertFalse(store.use_code(self.anna, code_at(SECRET, NOW)))

    def at_the_same_moment(self, action, times=4):
        ready = threading.Barrier(times)

        def run(_):
            ready.wait(timeout=10)
            return action()

        with ThreadPoolExecutor(times) as threads:
            return list(threads.map(run, range(times)))

    def test_codes_work_once_even_at_the_same_moment(self):
        codes = self.turn_on()
        for _ in range(5):
            self.now += 30
            answers = self.at_the_same_moment(lambda: store.use_code(self.anna, code_at(SECRET, self.now)))
            self.assertEqual(sorted(answers), [False, False, False, True])
        for number in range(5):
            answers = self.at_the_same_moment(lambda: store.use_recovery_code(self.anna, codes[number]))
            self.assertEqual([answer for answer in answers if answer is not None], [9 - number])

    def test_recovery_codes(self):
        codes = self.turn_on()
        self.assertEqual(len(set(codes)), 10)
        for code in codes:
            self.assertRegex(code, r"^([A-HJ-NP-Z2-9]{6}-){3}[A-HJ-NP-Z2-9]{6}$")
        stored = str(self.query("SELECT * FROM recovery_codes"))
        self.assertNotIn(codes[0], stored)
        self.assertNotIn(codes[0].replace("-", ""), stored)

        self.assertIsNone(store.use_recovery_code(self.boris, codes[0]))
        self.assertEqual(store.use_recovery_code(self.anna, codes[0]), 9)
        self.assertIsNone(store.use_recovery_code(self.anna, codes[0]))
        self.assertEqual(store.use_recovery_code(self.anna, codes[1].lower()), 8)
        self.assertEqual(store.use_recovery_code(self.anna, codes[2].replace("-", "")), 7)
        self.assertEqual(store.use_recovery_code(self.anna, f" {codes[3].replace('-', ' ')} "), 6)
        for wrong in ("", "-", codes[4][:-1], codes[4] + "A", "\x00", "Ł" * 24):
            self.assertIsNone(store.use_recovery_code(self.anna, wrong), repr(wrong))

    def test_new_recovery_codes_cancel_the_old_ones(self):
        old = self.turn_on()
        others = self.turn_on(self.boris)
        new = store.replace_recovery_codes(self.anna)
        self.assertEqual((len(new), set(old) & set(new)), (10, set()))
        self.assertIsNone(store.use_recovery_code(self.anna, old[0]))
        self.assertEqual(store.use_recovery_code(self.anna, new[0]), 9)
        self.assertEqual(store.use_recovery_code(self.boris, others[0]), 9)

    def test_a_new_authenticator_replaces_the_old_one(self):
        old_codes = self.turn_on()
        new = b"another secret 20 by"
        self.assertIsNone(self.turn_on(secret=new))  # only if that is what the person asked for
        self.assertIsNone(store.turn_on(self.anna, "wrong hash", new, 1, replace=True))
        self.assertTrue(store.use_code(self.anna, code_at(SECRET, NOW)))
        codes = self.turn_on(secret=new, replace=True)
        self.assertFalse(store.use_code(self.anna, code_at(SECRET, NOW + 30)))
        self.assertTrue(store.use_code(self.anna, code_at(new, NOW)))
        self.assertIsNone(store.use_recovery_code(self.anna, old_codes[0]))
        self.assertEqual(store.use_recovery_code(self.anna, codes[0]), 9)
