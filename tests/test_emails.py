import threading
import time
from unittest.mock import patch

import emails
from tests.base import AppTestCase, app


class EmailSendingTests(AppTestCase):
    def test_slow_provider_does_not_block_the_request(self):
        release, done = threading.Event(), threading.Event()
        calls = []

        def slow_send(self_, message, **kwargs):
            release.wait(5)
            calls.append((message.to, kwargs))
            done.set()
            raise ConnectionError("provider is down")

        with patch("emails.sib_api_v3_sdk.TransactionalEmailsApi.send_transac_email", slow_send), \
                patch("CRUD.user.send_verification_email", emails.send_verification_email):
            try:
                start = time.perf_counter()
                response = self.signup("slow@vsteschenko.me")
                elapsed = time.perf_counter() - start
                self.assertFalse(done.is_set())
            finally:
                release.set()
            self.assertTrue(done.wait(5))
        self.assertEqual(response.status_code, 302)
        self.assertLess(elapsed, 2)
        self.assertEqual(calls[0][0], [{"email": "slow@vsteschenko.me"}])
        self.assertEqual(calls[0][1]["_request_timeout"], emails.REQUEST_TIMEOUT)

    def test_unexpected_error_is_logged(self):
        with patch("emails._deliver", side_effect=RuntimeError("boom")), \
                self.assertLogs(app.logger, "ERROR") as logs:
            emails._send_in_context(app, "a@vsteschenko.me")
        self.assertIn("RuntimeError", logs.output[0])
