"""Ledger as it runs on the server: real gunicorn, several people at once, a database that goes away."""
import http.client
import http.cookiejar
import json
import os
import re
import select
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from unittest.mock import patch

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

import migrate
from store import limits
from tests import pg
from tests.base import AppTestCase  # first: it prepares the database for the app
from tests.conftest import REAL_COST
from tokens import hash_token
from utils import passwords, two_factor

NAME = f"{pg.DATABASE}_running"
PASSWORD = "goodpassword1"
PEOPLE = ("anna", "boris")


class Cable:
    """Sits between Ledger and PostgreSQL, so the tests can pull the plug."""

    def __init__(self, folder):
        self.path = f"{folder}/.s.PGSQL.5432"
        self.open = []
        self.plug_in()

    def plug_in(self):
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(self.path)
        self.listener.listen(20)
        threading.Thread(target=self._accept, args=(self.listener,), daemon=True).start()

    def _accept(self, listener):
        target = conninfo_to_dict(pg.admin_url())
        while True:
            try:
                here = listener.accept()[0]
            except OSError:
                return
            host, port = target["host"], int(target.get("port", 5432))
            if host.startswith("/"):
                there = socket.socket(socket.AF_UNIX)
                there.connect(f"{host}/.s.PGSQL.{port}")
            else:
                there = socket.create_connection((host, port))
            self.open += [here, there]
            threading.Thread(target=self._copy, args=(here, there), daemon=True).start()

    @staticmethod
    def _copy(here, there):
        try:
            while True:
                for source in select.select([here, there], [], [])[0]:
                    data = source.recv(65536)
                    if not data:
                        return
                    (there if source is here else here).sendall(data)
        except (OSError, ValueError):
            pass
        finally:
            for end in (here, there):
                end.close()

    def cut(self):
        """Every open connection breaks, as when PostgreSQL restarts."""
        for end in self.open:
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.open = []

    def unplug(self):
        self.listener.shutdown(socket.SHUT_RDWR) if sys.platform == "linux" else None
        self.listener.close()
        os.unlink(self.path)
        self.cut()


DEVICE = "a browser that everyone here signed in with before"


class Browser:
    """Known to the app, so a password is enough. Codes work only once in 30 seconds, and these tests sign in often."""

    def __init__(self, port):
        self.address = f"http://127.0.0.1:{port}"
        cookies = http.cookiejar.CookieJar()
        cookies.set_cookie(http.cookiejar.Cookie(0, "device", urllib.parse.quote(DEVICE), None, False, "127.0.0.1", False, False,
                                                 "/", True, False, None, True, None, None, {}))
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookies))

    def open(self, path, **form):
        data = urllib.parse.urlencode(form).encode() if form else None
        try:
            with self.opener.open(self.address + path, data, timeout=30) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read().decode()

    def send(self, path, **form):
        """Open the page and submit its form."""
        token = re.search(r'name="csrf_token" value="([^"]+)"', self.open(path)[1]).group(1)
        return self.open(path, csrf_token=token, **form)


class RunningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pg.create_database(NAME)
        with psycopg.connect(pg.url("ledger_owner", NAME)) as con:
            migrate.migrate(con)
        with patch.multiple(passwords, PASSES=REAL_COST[0], MEMORY=REAL_COST[1]):
            password = passwords.hash_password(PASSWORD)
        with psycopg.connect(pg.admin_url(NAME)) as con:
            for name in PEOPLE:
                con.execute("""WITH person AS (INSERT INTO users(email, password_hash, is_verified) VALUES (%s, %s, true) RETURNING id)
                               INSERT INTO entries(user_id, amount_cents, occurred_at, category, type, place)
                               SELECT id, -100, timestamp '2026-01-15 10:00' + n * interval '1 day', 'grocery', 'expense', %s
                               FROM person, generate_series(0, 89) n""", (f"{name}@vsteschenko.me", password, f"Shop of {name}"))
            for user_id, in con.execute("SELECT id FROM users").fetchall():
                con.execute("INSERT INTO two_factor(user_id, secret, last_step) VALUES (%s, %s, 0)",
                            (user_id, two_factor.encrypt(two_factor.new_secret(), user_id)))
            con.execute("""INSERT INTO devices(user_id, token_hash, name, created_at, last_seen, code_until)
                           SELECT id, %s, 'Test', now(), now(), now() + interval '1 day' FROM users""",
                        (hash_token(urllib.parse.quote(DEVICE)),))

        folder = tempfile.TemporaryDirectory(prefix="ledger-run-", dir="/tmp")
        cls.addClassCleanup(folder.cleanup)
        cls.cable = Cable(folder.name)
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            cls.port = free.getsockname()[1]
        command = json.loads(re.search(r"^CMD (\[.*\])$", (pg.ROOT / "Dockerfile").read_text(), re.M).group(1))
        command[command.index("-b") + 1] = f"127.0.0.1:{cls.port}"
        cls.log = open(f"{folder.name}/log", "w+")
        cls.addClassCleanup(cls.log.close)
        address = make_conninfo(host=folder.name, user="ledger_app", dbname=NAME)
        cls.server = subprocess.Popen([str(Path(sys.executable).parent / command[0]), *command[1:]], cwd=pg.ROOT,
                                      stdout=cls.log, stderr=subprocess.STDOUT,
                                      env={**os.environ, "DATABASE_URL": address, "FLASK_ENV": "development"})
        cls.addClassCleanup(cls.server.wait)
        cls.addClassCleanup(cls.server.terminate)
        for _ in range(100):
            try:
                if Browser(cls.port).open("/healthz") == (200, "ok"):
                    break
            except (urllib.error.URLError, http.client.HTTPException, OSError):
                pass
            time.sleep(0.1)
        else:
            cls.log.seek(0)
            raise RuntimeError(f"Ledger did not start:\n{cls.log.read()}")
        cls.browsers = {name: cls.log_in(name) for name in PEOPLE}

    @classmethod
    def log_in(cls, name):
        browser = Browser(cls.port)
        status, page = browser.send("/login", email=f"{name}@vsteschenko.me", password=PASSWORD)
        assert status == 200 and f"{name}@vsteschenko.me" in page, page[:500]
        return browser

    def test_people_never_see_each_other(self):
        pages = ("/?year=2026&month=3", "/?year=2026&month=3&day=4", "/search",
                 "/transactions_by_categories_year?category=grocery&year=2026")
        # On a Mac the month page is slow here: strftime takes 0.7 ms in a forked process (Linux: 0.004 ms)

        def visit(number):
            name, other = PEOPLE if number % 2 else PEOPLE[::-1]
            path = pages[number // 2 % len(pages)]
            status, page = (self.browsers[name].open if path != "/search" else partial(self.browsers[name].send, q="shop"))(path)
            return status, f"Shop of {name}" in page, f"Shop of {other}" in page

        with ThreadPoolExecutor(8) as threads:
            self.assertEqual(set(threads.map(visit, range(200))), {(200, True, False)})

    def test_postgresql_restarts(self):
        for _ in range(3):
            self.cable.cut()
            self.assertEqual(self.browsers["anna"].open("/?year=2026&month=3")[0], 200)

    def test_postgresql_is_down_for_a_while(self):
        self.cable.unplug()
        try:
            start = time.monotonic()
            with ThreadPoolExecutor(2) as threads:
                health = threads.submit(Browser(self.port).open, "/healthz")
                answer = self.browsers["anna"].open("/")
            self.assertEqual(answer, (503, "Ledger is not available right now. Try again in a minute."))
            self.assertEqual(health.result()[0], 503)
            self.assertLess(time.monotonic() - start, 8)
            self.assertEqual(Browser(self.port).open("/login")[0], 200)  # needs no database
            time.sleep(2)
        finally:
            self.cable.plug_in()
        # Back at once, not after a pause that grew while the database was away
        start = time.monotonic()
        self.assertEqual(self.browsers["anna"].open("/")[0], 200)  # still signed in
        self.assertLess(time.monotonic() - start, 2)

    def test_pages_open_while_many_log_in(self):
        """More logins than threads: some may be asked to try again, but the pages of others still open."""
        def log_in(number):
            browser = Browser(self.port)
            for _ in range(200):
                status, page = browser.send("/login", email=f"{PEOPLE[number % 2]}@vsteschenko.me", password=PASSWORD)
                if status == 200:
                    return f"{PEOPLE[number % 2]}@vsteschenko.me" in page
                self.assertEqual((status, page), (503, "Many people are logging in right now. Try again in a moment."))
                time.sleep(0.2)

        with ThreadPoolExecutor(16) as threads:
            logins = [threads.submit(log_in, number) for number in range(16)]
            time.sleep(0.2)
            times = []
            while not all(login.done() for login in logins):
                before = time.monotonic()
                self.assertEqual(self.browsers["anna"].open("/?year=2026&month=3")[0], 200)
                times.append(time.monotonic() - before)
            self.assertEqual([login.result() for login in logins], [True] * 16)
        # The usual time, not the worst one: a busy computer can stop anything for a second
        self.assertLess(statistics.median(times), 1)

    def test_two_signups_with_one_email(self):
        def sign_up(_):
            return Browser(self.port).send("/signup", email="twice@vsteschenko.me", password=PASSWORD, confirm_password=PASSWORD)[0]

        with ThreadPoolExecutor(4) as threads:
            self.assertEqual(list(threads.map(sign_up, range(4))), [200] * 4)
        with psycopg.connect(pg.admin_url(NAME)) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM users WHERE email = 'twice@vsteschenko.me'").fetchone(), (1,))


class LimitTests(AppTestCase):
    def test_at_most_two_passwords_are_checked_at_once(self):
        running, most, lock = 0, 0, threading.Lock()

        def slow_check(password, password_hash):
            nonlocal running, most
            with lock:
                running += 1
                most = max(most, running)
            time.sleep(0.05)
            with lock:
                running -= 1
            return True

        with patch("utils.passwords.argon2id.verify", slow_check), ThreadPoolExecutor(5) as threads:
            list(threads.map(lambda _: passwords.check_password("x", "y"), range(5)))
        self.assertEqual(most, 2)

    def test_at_most_five_wait_and_the_others_are_asked_to_try_again(self):
        """The app has 8 threads. If logins could take them all, nobody else's pages would open."""
        inside, let_go = threading.Semaphore(0), threading.Event()

        def slow_check(password, password_hash):
            inside.release()
            return let_go.wait(20)

        with patch("utils.passwords.argon2id.verify", slow_check), ThreadPoolExecutor(5) as threads:
            try:
                logins = [threads.submit(passwords.check_password, "x", "y") for _ in range(5)]
                for _ in range(2):
                    self.assertTrue(inside.acquire(timeout=20))
                give_up = time.monotonic() + 20
                while passwords._places._value and time.monotonic() < give_up:
                    time.sleep(0.01)
                r = self.login("anna@vsteschenko.me")
                self.assertEqual((r.status_code, r.get_data(as_text=True)),
                                 (503, "Many people are logging in right now. Try again in a moment."))
            finally:
                let_go.set()
            self.assertEqual([login.result() for login in logins], [True] * 5)
        self.assertEqual(self.login("anna@vsteschenko.me").status_code, 200)  # there is room again

    def test_requests_at_the_same_moment_cannot_pass_a_limit(self):
        with ThreadPoolExecutor(10) as threads:
            blocked = list(threads.map(lambda _: limits.hit("test", "key", limit=3, window_seconds=60), range(20)))
        self.assertEqual(blocked.count(False), 3)


class WhereSqlLivesTests(unittest.TestCase):
    def test_only_in_store_and_migrations(self):
        files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "*.py"], cwd=pg.ROOT, check=True, capture_output=True, text=True)
        for name in files.stdout.split():
            if name.startswith(("store/", "tests/")) or name in ("migrate.py", "move_data.py") or not (pg.ROOT / name).exists():
                continue
            found = re.search(r"\.execute\(|\b(SELECT|INSERT INTO|DELETE FROM|UPDATE) \w", (pg.ROOT / name).read_text())
            if name != "health.py":  # only asks whether the database answers
                self.assertIsNone(found, name)
