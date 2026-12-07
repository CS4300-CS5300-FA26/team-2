"""US1.5: two-step login with an authenticator app."""
import time
from datetime import timedelta
from unittest import mock

import pyotp
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from .models import TwoFactor

User = get_user_model()
PASSWORD = "pw-123456xyz"


class MfaTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            "ada", password=PASSWORD, first_name="Ada", last_name="Lovelace", email="ada@example.com"
        )

    def post(self, path, data=None):
        return self.client.post(path, data or {}, content_type="application/json")

    def me(self):
        return self.client.get("/api/auth/me").json()["user"]

    def turn_on(self):
        """Log in, scan the QR code (we just read the secret) and enter a code. Returns the app."""
        self.client.force_login(self.user)
        setup = self.post("/api/auth/mfa/setup", {"password": PASSWORD}).json()
        self.assertTrue(setup["qr"].startswith("data:image/svg+xml;base64,"))
        app = pyotp.TOTP(setup["secret"])
        self.assertEqual(self.post("/api/auth/mfa/enable", {"code": app.now()}).status_code, 200)
        self.client.logout()
        return app

    def password_step(self):
        return self.post("/api/auth/login", {"username": "ada", "password": PASSWORD})

    def next_code(self, app):
        # the code for the next 30-second step, since a code can only be used once
        return app.at(time.time() + 30)

    def test_setup_needs_a_right_code_before_it_turns_on(self):
        self.client.force_login(self.user)
        self.post("/api/auth/mfa/setup", {"password": PASSWORD})
        response = self.post("/api/auth/mfa/enable", {"code": "000000"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.client.get("/api/auth/mfa").json()["enabled"])

    def test_setup_needs_the_password_again(self):
        # a stolen logged-in session alone can't put two-step login on someone else's phone
        self.client.force_login(self.user)
        for body in ({}, {"password": "wrong"}, {"password": 123}):
            response = self.post("/api/auth/mfa/setup", body)
            self.assertEqual(response.status_code, 400)
            self.assertIn("password", response.json()["errors"])
        self.assertFalse(TwoFactor.objects.exists())

    def test_five_wrong_passwords_at_setup_log_the_session_out(self):
        self.client.force_login(self.user)
        for _ in range(4):
            self.post("/api/auth/mfa/setup", {"password": "wrong"})
        self.assertIsNotNone(self.me())
        response = self.post("/api/auth/mfa/setup", {"password": "wrong"})
        self.assertIn("Log in again", response.json()["errors"]["__all__"][0])
        self.assertIsNone(self.me())

    def test_starting_setup_again_replaces_the_unfinished_one(self):
        self.client.force_login(self.user)
        first = pyotp.TOTP(self.post("/api/auth/mfa/setup", {"password": PASSWORD}).json()["secret"])
        second = pyotp.TOTP(self.post("/api/auth/mfa/setup", {"password": PASSWORD}).json()["secret"])
        self.assertEqual(TwoFactor.objects.filter(user=self.user).count(), 1)
        self.assertEqual(self.post("/api/auth/mfa/enable", {"code": first.now()}).status_code, 400)
        self.assertEqual(self.post("/api/auth/mfa/enable", {"code": second.now()}).status_code, 200)

    def test_without_mfa_login_is_unchanged(self):
        self.assertEqual(self.password_step().json()["user"]["username"], "ada")

    def test_login_needs_the_code_once_it_is_on(self):
        app = self.turn_on()
        response = self.password_step()
        self.assertEqual(response.json(), {"user": None, "mfa_required": True})
        self.assertIsNone(self.me())  # right password alone doesn't log in
        self.assertIn(self.client.get("/api/listings/feed/").status_code, (401, 403))
        response = self.post("/api/auth/login/mfa", {"code": self.next_code(app)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.me()["username"], "ada")

    def test_password_step_while_logged_in_logs_out_until_the_code(self):
        app = self.turn_on()
        other = User.objects.create_user("bob", password=PASSWORD, email="bob@example.com")
        self.client.force_login(other)
        self.assertEqual(self.password_step().json(), {"user": None, "mfa_required": True})
        self.assertIsNone(self.me())
        self.post("/api/auth/login/mfa", {"code": self.next_code(app)})
        self.assertEqual(self.me()["username"], "ada")

    def test_code_step_needs_the_password_step_first(self):
        app = self.turn_on()
        response = self.post("/api/auth/login/mfa", {"code": self.next_code(app)})
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(self.me())

    def test_wrong_code_is_refused(self):
        self.turn_on()
        self.password_step()
        response = self.post("/api/auth/login/mfa", {"code": "000000"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("not correct", response.json()["errors"]["code"][0])
        self.assertIsNone(self.me())

    def test_a_code_works_only_once(self):
        app = self.turn_on()
        code = self.next_code(app)
        self.password_step()
        self.post("/api/auth/login/mfa", {"code": code})
        self.client.logout()
        self.password_step()
        response = self.post("/api/auth/login/mfa", {"code": code})
        self.assertIn("already used", response.json()["errors"]["code"][0])
        self.assertIsNone(self.me())

    def test_five_wrong_codes_lock_codes_for_a_while(self):
        app = self.turn_on()
        self.password_step()
        for _ in range(5):
            self.post("/api/auth/login/mfa", {"code": "000000"})
        response = self.post("/api/auth/login/mfa", {"code": self.next_code(app)})
        self.assertIn("Too many wrong codes", response.json()["errors"]["code"][0])
        self.assertIsNone(self.me())
        # starting over with the password doesn't reset the count
        self.password_step()
        self.assertEqual(self.post("/api/auth/login/mfa", {"code": self.next_code(app)}).status_code, 400)

    def test_lockout_ends_after_15_minutes(self):
        app = self.turn_on()
        self.password_step()
        for _ in range(5):
            self.post("/api/auth/login/mfa", {"code": "000000"})
        later = timezone.now() + timedelta(minutes=16)
        with mock.patch("accounts.api.timezone.now", return_value=later):
            self.password_step()
            response = self.post("/api/auth/login/mfa", {"code": app.at(later)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.me()["username"], "ada")

    def test_code_step_times_out(self):
        app = self.turn_on()
        self.password_step()
        with mock.patch("accounts.api.time.time", return_value=time.time() + 6 * 60):
            response = self.post("/api/auth/login/mfa", {"code": self.next_code(app)})
        self.assertIn("timed out", response.json()["errors"]["__all__"][0])

    def test_turning_off_needs_a_code(self):
        app = self.turn_on()
        self.client.force_login(self.user)
        self.assertEqual(self.post("/api/auth/mfa/disable", {"code": "000000"}).status_code, 400)
        self.assertTrue(TwoFactor.objects.filter(user=self.user, enabled=True).exists())
        self.assertEqual(self.post("/api/auth/mfa/disable", {"code": self.next_code(app)}).status_code, 200)
        self.client.logout()
        self.assertEqual(self.password_step().json()["user"]["username"], "ada")

    def test_bad_input_is_a_400_not_a_crash(self):
        self.turn_on()
        self.password_step()
        for body in ({"code": 123456}, {"code": "é" * 6}, {}):
            self.assertEqual(self.post("/api/auth/login/mfa", body).status_code, 400)

    def test_needs_login(self):
        for path in ("/api/auth/mfa/setup", "/api/auth/mfa/enable", "/api/auth/mfa/disable"):
            self.assertEqual(self.post(path).status_code, 401)
        self.assertEqual(self.client.get("/api/auth/mfa").status_code, 401)
