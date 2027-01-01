"""Compares pages with the saved ones in tests/look/, so the look can't change unnoticed.

After a change you wanted: UPDATE_LOOK=1 pytest tests/test_look.py, then read the diff before committing.
"""
import difflib
import os
import re
from pathlib import Path

from flask import template_rendered
from freezegun import freeze_time

from tests.base import AppTestCase, app

SAVED = Path(__file__).parent / "look"
NOW = "2026-03-31 12:00:00"  # the last day of a month, and the next one is shorter

# Random on every page load. Everything else is compared as it is.
SECRETS = [
    (re.compile(r'(name="(?:csrf_)?token" value=")[^"]+'), r"\1TOKEN"),
    (re.compile(r'(\?token=)[^"&]+'), r"\1TOKEN"),
]


class LookTestCase(AppTestCase):
    folder = SAVED
    maxDiff = None

    def setUp(self):
        clock = freeze_time(NOW)
        clock.start()
        self.addCleanup(clock.stop)
        super().setUp()
        self._template = None
        template_rendered.connect(self._remember_template, app)
        self.addCleanup(template_rendered.disconnect, self._remember_template, app)

    def _remember_template(self, sender, template, **kwargs):
        self._template = template.name

    def check(self, name, response, status=200):
        """Compare a response with tests/look/<name>."""
        text = response.get_data(as_text=True)
        self.assertEqual(response.status_code, status, text[:300])
        if response.is_json:
            return self._compare(f"{name}.json", text)
        # The first line says where the page came from: see test_every_template_is_saved
        self._compare(f"{name}.html", f"<!-- {status} {self._template or 'no template'} -->\n{text}")
        self._template = None

    def check_text(self, name, text):
        self._compare(f"{name}.txt", text)

    def _compare(self, filename, text):
        for secret, replacement in SECRETS:
            text = secret.sub(replacement, text)
        path = self.folder / filename
        if os.getenv("UPDATE_LOOK") and not os.getenv("CI"):
            path.write_bytes(text.encode())
            return
        if not path.exists():
            self.fail(f"{path} is missing. Save it with UPDATE_LOOK=1 and read it before committing.")
        saved = path.read_bytes().decode()
        if text != saved:
            diff = "\n".join(difflib.unified_diff(saved.splitlines(), text.splitlines(), "saved", "now", lineterm=""))
            self.fail(f"{filename} looks different. If you wanted that, save it with UPDATE_LOOK=1.\n{diff or 'Only line endings differ.'}")
