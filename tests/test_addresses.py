"""Which pages a visitor can open without signing in. Everything else must ask for a login."""
from tests.base import AppTestCase, app

PUBLIC = {"static", "healthz", "ledger", "login", "logout", "signup", "verify", "forgot_password", "reset_password",
          "confirm_deletion", "two_factor_setup", "login_code"}


class AddressTests(AppTestCase):
    def private(self):
        for rule in app.url_map.iter_rules():
            if rule.endpoint not in PUBLIC:
                self.assertFalse(rule.arguments, f"{rule}: give this test an example of this address")
                for method in rule.methods - {"HEAD", "OPTIONS"}:
                    yield method, rule.rule

    def test_signed_out_visitors_only_see_public_pages(self):
        private = list(self.private())
        self.assertIn(("POST", "/update_tx"), private)
        for method, address in private:
            with self.subTest(method=method, address=address):
                r = self.client.open(address, method=method)
                self.assertEqual((r.status_code, r.headers.get("Location")), (302, "/login"))

    def test_the_entry_form_is_told_why(self):
        for method, address in self.private():
            r = self.client.open(address, method=method, headers={"Accept": "application/json"})
            self.assertEqual(r.status_code, 401)
            self.assertIn("signed out", r.get_json()["error"])

    def test_list_has_no_old_names(self):
        self.assertLessEqual(PUBLIC, {rule.endpoint for rule in app.url_map.iter_rules()})
