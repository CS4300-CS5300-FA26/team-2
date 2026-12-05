from unittest.mock import patch
from urllib.error import URLError

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from listings import apply_check
from listings.apply_check import check_apply_url
from listings.models import Listing

PUBLIC = "listings.apply_check._is_public"
FETCH = "listings.apply_check._fetch_status"


class CheckApplyUrlTests(SimpleTestCase):
    def test_empty_or_non_web_link_is_missing(self):
        for url in ("", None, "javascript:alert(1)", "ftp://x.example/job", "not a url"):
            self.assertEqual(check_apply_url(url), "missing", url)

    @patch(PUBLIC, return_value=True)
    @patch(FETCH, return_value=(200, None))
    def test_working_link_is_ok(self, *_):
        self.assertEqual(check_apply_url("https://acme.example/jobs/1"), "ok")

    @patch(PUBLIC, return_value=True)
    def test_404_and_410_are_broken(self, _):
        for code in (404, 410):
            with patch(FETCH, return_value=(code, None)):
                self.assertEqual(check_apply_url("https://acme.example/jobs/1"), "broken", code)

    @patch(PUBLIC, return_value=True)
    def test_bot_blocking_and_server_errors_are_not_called_broken(self, _):
        # many job sites answer bots with 403/405/429/999 or have a bad day (5xx)
        for code in (401, 403, 405, 429, 500, 503, 999):
            with patch(FETCH, return_value=(code, None)):
                self.assertEqual(check_apply_url("https://acme.example/jobs/1"), "ok", code)

    @patch(PUBLIC, return_value=None)
    def test_name_that_does_not_resolve_is_broken(self, _):
        with patch(FETCH) as fetch:
            self.assertEqual(check_apply_url("https://no-such-host.example/x"), "broken")
        fetch.assert_not_called()

    @patch(PUBLIC, return_value=True)
    def test_connection_failure_is_broken_but_timeout_is_not(self, _):
        with patch(FETCH, side_effect=URLError("connection refused")):
            self.assertEqual(check_apply_url("https://acme.example/x"), "broken")
        with patch(FETCH, side_effect=TimeoutError()):
            self.assertEqual(check_apply_url("https://acme.example/x"), "ok")

    @patch(PUBLIC, return_value=True)
    def test_redirect_is_followed_to_a_dead_page(self, _):
        replies = iter([(301, "/moved"), (404, None)])
        with patch(FETCH, side_effect=lambda url: next(replies)):
            self.assertEqual(check_apply_url("https://acme.example/old"), "broken")

    @patch(PUBLIC, return_value=True)
    def test_redirect_to_non_web_scheme_is_broken(self, _):
        with patch(FETCH, return_value=(302, "file:///etc/passwd")):
            self.assertEqual(check_apply_url("https://acme.example/old"), "broken")

    @patch(PUBLIC, return_value=True)
    def test_redirect_loop_gives_up(self, _):
        with patch(FETCH, return_value=(302, "https://acme.example/again")):
            self.assertEqual(check_apply_url("https://acme.example/again"), "broken")

    def test_internal_addresses_are_never_contacted(self):
        # the server must not be tricked into calling itself or cloud metadata
        internal = (
            "http://127.0.0.1/admin", "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/x", "http://[::1]/x", "http://localhost/x",
        )
        for url in internal:
            with patch(FETCH) as fetch:
                self.assertEqual(check_apply_url(url), "broken", url)
            fetch.assert_not_called()

    @patch(PUBLIC)
    def test_redirect_into_internal_address_is_blocked(self, public):
        public.side_effect = [True, False]
        with patch(FETCH, return_value=(302, "http://169.254.169.254/")) as fetch:
            self.assertEqual(check_apply_url("https://acme.example/x"), "broken")
        self.assertEqual(fetch.call_count, 1)

    def test_is_public_rejects_private_and_loopback(self):
        for host in ("127.0.0.1", "10.1.2.3", "192.168.1.1", "169.254.169.254", "::1"):
            self.assertFalse(apply_check._is_public(host), host)


class ApplyEndpointTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="ap", password="pw", first_name="A", last_name="B", email="ap@example.com"
        )
        self.listing = Listing.objects.create(title="Backend Intern", company="Acme", apply_url="https://acme.example/jobs/1")

    def get(self):
        return self.client.get(f"/api/listings/{self.listing.id}/apply/")

    def test_needs_login(self):
        self.assertEqual(self.get().status_code, 401)

    def test_reports_ok_with_url(self):
        self.client.force_login(self.user)
        with patch("listings.api.check_apply_url", return_value="ok"):
            data = self.get().json()
        self.assertEqual(data, {"status": "ok", "url": "https://acme.example/jobs/1", "title": "Backend Intern", "company": "Acme"})

    def test_listing_without_link_is_missing_and_never_checked(self):
        self.listing.apply_url = ""
        self.listing.save()
        self.client.force_login(self.user)
        data = self.get().json()
        self.assertEqual((data["status"], data["url"]), ("missing", ""))

    def test_broken_link_still_reports_url_for_try_anyway(self):
        self.client.force_login(self.user)
        with patch("listings.api.check_apply_url", return_value="broken"):
            data = self.get().json()
        self.assertEqual((data["status"], data["url"]), ("broken", "https://acme.example/jobs/1"))

    def test_unknown_listing_is_404(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get("/api/listings/999999/apply/").status_code, 404)
