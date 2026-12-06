import base64
import os
import subprocess
import sys
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase

from accounts.api import LOGIN_MAX_FAILURES
from listings.models import Listing

User = get_user_model()


class SecurityTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(
            username="sec", password="correct-horse-1", first_name="S", last_name="E", email="sec@example.com"
        )


class BasicAuthTests(SecurityTestCase):
    def test_http_basic_credentials_do_not_authenticate_api(self):
        # Basic auth would skip CSRF and the login throttle; only session auth is allowed.
        token = base64.b64encode(b"sec:correct-horse-1").decode()
        response = Client().get("/api/alerts/", HTTP_AUTHORIZATION=f"Basic {token}")
        self.assertIn(response.status_code, (401, 403))


class LoginThrottleTests(SecurityTestCase):
    def post(self, password):
        return self.client.post(
            "/api/auth/login", {"username": "sec", "password": password}, content_type="application/json"
        )

    def test_repeated_wrong_passwords_lock_the_username_for_a_while(self):
        for _ in range(LOGIN_MAX_FAILURES):
            self.assertEqual(self.post("wrong").status_code, 400)
        self.assertEqual(self.post("wrong").status_code, 429)
        # even the right password waits, otherwise the lock would not stop guessing
        self.assertEqual(self.post("correct-horse-1").status_code, 429)

    def test_someone_elsewhere_cannot_lock_the_owner_out(self):
        for _ in range(LOGIN_MAX_FAILURES + 2):
            self.client.post(
                "/api/auth/login", {"username": "sec", "password": "wrong"},
                content_type="application/json", HTTP_X_FORWARDED_FOR="203.0.113.9",
            )
        response = self.client.post(
            "/api/auth/login", {"username": "sec", "password": "correct-horse-1"},
            content_type="application/json", HTTP_X_FORWARDED_FOR="198.51.100.4",
        )
        self.assertEqual(response.status_code, 200)

    def test_successful_login_resets_the_count(self):
        for _ in range(LOGIN_MAX_FAILURES - 1):
            self.post("wrong")
        self.assertEqual(self.post("correct-horse-1").status_code, 200)
        self.client.post("/api/auth/logout", content_type="application/json")
        for _ in range(LOGIN_MAX_FAILURES - 1):
            self.assertEqual(self.post("wrong").status_code, 400)


class ApplyCheckThrottleTests(SecurityTestCase):
    def test_apply_check_is_rate_limited_per_user(self):
        listing = Listing.objects.create(title="t", company="c", apply_url="https://example.com/x")
        self.client.force_login(self.user)
        with mock.patch("listings.api.check_apply_url", return_value="ok"):
            codes = [self.client.get(f"/api/listings/{listing.id}/apply/").status_code for _ in range(40)]
        self.assertEqual(codes[:30], [200] * 30)
        self.assertEqual(codes[30:], [429] * 10)


class AlertCreateThrottleTests(SecurityTestCase):
    def test_alert_creation_is_rate_limited_per_user_but_listing_is_not(self):
        self.client.force_login(self.user)
        body = {"keywords": "python"}
        codes = [self.client.post("/api/alerts/", body, content_type="application/json").status_code for _ in range(32)]
        self.assertEqual(codes[:30], [201] * 30)
        self.assertEqual(codes[30:], [429] * 2)
        self.assertEqual(self.client.get("/api/alerts/").status_code, 200)


class ProdSettingsHardeningTests(SimpleTestCase):
    def test_prod_sends_hsts(self):
        result = subprocess.run(
            [sys.executable, "-c", "import pathfinder.settings.prod as s; print(s.SECURE_HSTS_SECONDS)"],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            env={**os.environ, "SECRET_KEY": "test"},
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(int(result.stdout.strip()), 31536000)


class ThrottleCounterTests(SecurityTestCase):
    def test_hit_returns_a_distinct_increasing_count(self):
        from accounts import throttle
        counts = [throttle.hit("t", "x", 60) for _ in range(5)]
        self.assertEqual(counts, [1, 2, 3, 4, 5])
