import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

import emails
from tests.base import AppTestCase, _really_post, app

EMAIL = "someone@vsteschenko.me"


class FakeBrevo:
    """A real HTTP server on this machine that answers like Brevo."""

    def __init__(self, test, status=201, answer='{"messageId": "<1@brevo>"}'):
        self.requests, self.release = [], threading.Event()
        self.release.set()
        brevo = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                brevo.release.wait(5)
                brevo.requests.append((self.headers, json.loads(body)))
                self.send_response(status)
                self.end_headers()
                self.wfile.write(answer.encode())

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        for replaced in (patch("emails.BREVO_URL", f"http://127.0.0.1:{server.server_port}/v3/smtp/email"),
                         patch.dict(os.environ, BREVO_API_KEY="secret-key")):
            replaced.start()
            test.addCleanup(replaced.stop)
        test.addCleanup(server.server_close)
        test.addCleanup(server.shutdown)


class EmailSendingTests(AppTestCase):
    def setUp(self):
        super().setUp()
        really = patch("emails._post", _really_post)
        really.start()
        self.addCleanup(really.stop)

    def deliver(self, level):
        """Send one email and return the log as it is really written, with addresses masked."""
        with app.app_context(), self.assertLogs(app.logger, level) as logs:
            emails._deliver(EMAIL, "Hello", "Ledger", '<a href="https://x/verify?token=secret-code">Verify</a>', "Verification")
        return app.logger.handlers[0].format(logs.records[0]) if app.logger.handlers else logs.output[0]

    def test_what_brevo_receives(self):
        self.assertEqual(emails.BREVO_URL, "https://api.brevo.com/v3/smtp/email")
        brevo = FakeBrevo(self)
        self.assertIn("<1@brevo>", self.deliver("INFO"))
        (headers, body), = brevo.requests
        self.assertEqual(headers["api-key"], "secret-key")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(body, {
            "to": [{"email": EMAIL}], "sender": {"name": "Ledger", "email": "slava@vsteschenko.me"}, "subject": "Hello",
            "htmlContent": '<html><body><a href="https://x/verify?token=secret-code">Verify</a></body></html>'})

    def assert_logged_without_secrets(self, reason):
        line = self.deliver("ERROR")
        self.assertIn(reason, line)
        for secret in ("secret-key", "secret-code", EMAIL):
            self.assertNotIn(secret, line)

    def test_refused_by_brevo(self):
        FakeBrevo(self, status=401, answer=f'{{"message": "bad key secret-key for {EMAIL}"}}')
        self.assert_logged_without_secrets("HTTP 401")

    def test_no_connection(self):
        with patch("emails.BREVO_URL", "http://127.0.0.1:1/"), patch.dict(os.environ, BREVO_API_KEY="secret-key"):
            self.assert_logged_without_secrets("URLError")

    def test_broken_key(self):
        FakeBrevo(self)
        with patch.dict(os.environ, BREVO_API_KEY="secret-key\nx"):
            self.assert_logged_without_secrets("ValueError")
        with patch.dict(os.environ):
            del os.environ["BREVO_API_KEY"]
            self.assert_logged_without_secrets("no BREVO_API_KEY")

    def test_gives_up_when_brevo_is_silent(self):
        brevo = FakeBrevo(self)
        brevo.release.clear()
        self.assertLessEqual(emails.REQUEST_TIMEOUT, 10)
        with patch("emails.REQUEST_TIMEOUT", 0.2):
            self.assert_logged_without_secrets("TimeoutError")
        brevo.release.set()

    def test_slow_provider_does_not_block_the_request(self):
        brevo = FakeBrevo(self)
        brevo.release.clear()
        with patch("CRUD.user.send_verification_email", emails.send_verification_email):
            start = time.perf_counter()
            response = self.signup("slow@vsteschenko.me")
            elapsed = time.perf_counter() - start
        self.assertEqual(brevo.requests, [])
        brevo.release.set()
        for _ in range(500):
            if brevo.requests:
                break
            time.sleep(0.01)
        self.assertEqual(response.status_code, 302)
        self.assertLess(elapsed, 2)
        self.assertEqual(brevo.requests[0][1]["to"], [{"email": "slow@vsteschenko.me"}])

    def test_unexpected_error_is_logged(self):
        with patch("emails._deliver", side_effect=RuntimeError("boom")), \
                self.assertLogs(app.logger, "ERROR") as logs:
            emails._send_in_context(app, "a@vsteschenko.me")
        self.assertIn("RuntimeError", logs.output[0])
