import http.client
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from listings import apply_check
from listings.apply_check import check_apply_url
from listings.models import Listing

PUBLIC = "listings.apply_check._resolve_public"
IP = "93.184.216.34"
FETCH = "listings.apply_check._fetch_status"


class CheckApplyUrlTests(SimpleTestCase):
    def setUp(self):
        apply_check._cache.clear()

    def test_empty_or_non_web_link_is_missing(self):
        for url in ("", None, "javascript:alert(1)", "ftp://x.example/job", "not a url"):
            self.assertEqual(check_apply_url(url), "missing", url)

    @patch(PUBLIC, return_value=IP)
    @patch(FETCH, return_value=(200, None))
    def test_working_link_is_ok(self, *_):
        self.assertEqual(check_apply_url("https://acme.example/jobs/1"), "ok")

    @patch(PUBLIC, return_value=IP)
    def test_404_and_410_are_broken(self, _):
        for code in (404, 410):
            apply_check._cache.clear()
            with patch(FETCH, return_value=(code, None)):
                self.assertEqual(check_apply_url("https://acme.example/jobs/1"), "broken", code)

    @patch(PUBLIC, return_value=IP)
    def test_bot_blocking_and_server_errors_are_not_called_broken(self, _):
        # many job sites answer bots with 403/405/429/999 or have a bad day (5xx)
        for code in (401, 403, 405, 429, 500, 503, 999):
            apply_check._cache.clear()
            with patch(FETCH, return_value=(code, None)):
                self.assertEqual(check_apply_url("https://acme.example/jobs/1"), "ok", code)

    @patch(PUBLIC, return_value=None)
    def test_name_that_does_not_resolve_is_broken(self, _):
        with patch(FETCH) as fetch:
            self.assertEqual(check_apply_url("https://no-such-host.example/x"), "broken")
        fetch.assert_not_called()

    @patch(PUBLIC, return_value=IP)
    def test_connection_failure_is_broken_but_timeout_is_not(self, _):
        with patch(FETCH, side_effect=ConnectionRefusedError("refused")):
            self.assertEqual(check_apply_url("https://acme.example/x"), "broken")
        apply_check._cache.clear()
        with patch(FETCH, side_effect=TimeoutError()):
            self.assertEqual(check_apply_url("https://acme.example/x"), "ok")

    @patch(PUBLIC, return_value=IP)
    def test_redirect_is_followed_to_a_dead_page(self, _):
        replies = iter([(301, "/moved"), (404, None)])
        with patch(FETCH, side_effect=lambda url, ip, remaining: next(replies)):
            self.assertEqual(check_apply_url("https://acme.example/old"), "broken")

    @patch(PUBLIC, return_value=IP)
    def test_redirect_to_non_web_scheme_is_broken(self, _):
        with patch(FETCH, return_value=(302, "file:///etc/passwd")):
            self.assertEqual(check_apply_url("https://acme.example/old"), "broken")

    @patch(PUBLIC, return_value=IP)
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
        public.side_effect = [IP, False]
        with patch(FETCH, return_value=(302, "http://169.254.169.254/")) as fetch:
            self.assertEqual(check_apply_url("https://acme.example/x"), "broken")
        self.assertEqual(fetch.call_count, 1)

    def test_resolve_public_rejects_private_and_loopback(self):
        # literals and IPv4 tricks resolve without DNS; all normalise to internal addresses
        for host in ("127.0.0.1", "10.1.2.3", "192.168.1.1", "169.254.169.254", "::1",
                     "::ffff:127.0.0.1", "2130706433", "0177.0.0.1", "0x7f.1", "2002:7f00:1::"):
            self.assertIs(apply_check._resolve_public(host, 80), False, host)

    def test_resolve_public_accepts_public_literal(self):
        self.assertEqual(apply_check._resolve_public("93.184.216.34", 80), "93.184.216.34")

    def test_one_internal_address_among_public_ones_is_refused(self):
        infos = [(0, 0, 0, "", (a, 80)) for a in ("93.184.216.34", "10.0.0.1")]
        with patch("socket.getaddrinfo", return_value=infos):
            self.assertIs(apply_check._resolve_public("mixed.example", 80), False)

    def test_malformed_urls_are_broken_and_never_fetched(self):
        bad = (
            "http://a@127.0.0.1/", "https://user:pw@acme.example/", "http://acme.example:99999/",
            "http://acme.example:abc/", "http://[::1%25eth0]/", "http://[fe80::1%eth0]/",
            "http://acme.example/a\r\nHost: evil", "http://acme.example/\x00", "http://",
            "http:///path", "http://" + "a" * 70 + ".example/", "http://-bad-.example/\u0000",
            "https://acme.example/" + "x" * 3000, "http://a b.example/", "http://[::1/x",
            "http://\u2100.example/", "http://acme.example\\@127.0.0.1/",
        )
        for url in bad:
            with patch(PUBLIC), patch(FETCH) as fetch:
                self.assertEqual(check_apply_url(url), "broken", url)
            fetch.assert_not_called()

    def test_dns_timeout_is_ok_not_broken(self):
        with patch(PUBLIC, side_effect=TimeoutError()), patch(FETCH) as fetch:
            self.assertEqual(check_apply_url("https://slow.example/x"), "ok")
        fetch.assert_not_called()

    def test_dns_lookup_has_a_deadline(self):
        import threading
        release = threading.Event()
        with patch("socket.getaddrinfo", side_effect=lambda *a: release.wait(5)), \
                patch.object(apply_check, "DNS_TIMEOUT_SECONDS", 0.05):
            try:
                with self.assertRaises(TimeoutError):
                    apply_check._resolve_public("hang.example", 80)
            finally:
                release.set()

    def test_unexpected_errors_never_escape(self):
        for exc in (ValueError("x"), UnicodeError("x"), OSError("x"), http.client.BadStatusLine("x")):
            apply_check._cache.clear()
            with patch(PUBLIC, return_value=IP), patch(FETCH, side_effect=exc):
                self.assertEqual(check_apply_url("https://acme.example/x"), "broken", exc)

    def test_results_are_cached_so_repeat_clicks_do_no_outbound_work(self):
        with patch(PUBLIC, return_value=IP), patch(FETCH, return_value=(200, None)) as fetch:
            for _ in range(3):
                self.assertEqual(check_apply_url("https://acme.example/jobs/1"), "ok")
        self.assertEqual(fetch.call_count, 1)


class DnsRebindingTests(SimpleTestCase):
    """The name must be resolved once; the socket must go to the validated IP only."""

    def setUp(self):
        apply_check._cache.clear()

    def test_rebinding_second_answer_is_never_connected_to(self):
        answers = iter([[(0, 0, 0, "", ("93.184.216.34", 80))], [(0, 0, 0, "", ("169.254.169.254", 80))]])
        connected = []

        def fake_connect(address, *args, **kwargs):
            connected.append(address)
            raise ConnectionRefusedError()

        with patch("socket.getaddrinfo", side_effect=lambda *a: next(answers)), \
                patch("socket.create_connection", side_effect=fake_connect):
            check_apply_url("http://rebind.example/job")
        self.assertEqual(connected, [("93.184.216.34", 80)])

    def test_https_pins_ip_but_keeps_hostname_for_tls_and_host_header(self):
        conn = apply_check._PinnedHTTPS("acme.example", 443)
        conn.pinned_ip = "93.184.216.34"
        with patch("socket.create_connection", side_effect=ConnectionRefusedError()) as create:
            with self.assertRaises(ConnectionRefusedError):
                conn.connect()
        self.assertEqual(create.call_args.args[0], ("93.184.216.34", 443))
        self.assertEqual(conn.host, "acme.example")  # used for SNI and certificate matching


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


class PreferIpv4Tests(SimpleTestCase):
    def test_dual_stack_host_connects_over_ipv4_first(self):
        infos = [
            (10, 1, 6, "", ("2606:4700::6810:84e5", 443, 0, 0)),   # public IPv6 listed first
            (2, 1, 6, "", ("104.16.132.229", 443)),                # public IPv4
        ]
        with patch("listings.apply_check.socket.getaddrinfo", return_value=infos):
            self.assertEqual(apply_check._resolve_public("example.test", 443), "104.16.132.229")

    def test_ipv6_only_host_still_works(self):
        infos = [(10, 1, 6, "", ("2606:4700::6810:84e5", 443, 0, 0))]
        with patch("listings.apply_check.socket.getaddrinfo", return_value=infos):
            self.assertEqual(apply_check._resolve_public("example.test", 443), "2606:4700::6810:84e5")


class ReviewFollowUpTests(SimpleTestCase):
    def setUp(self):
        apply_check._cache.clear()

    def test_uppercase_scheme_is_checked_not_missing(self):
        with patch(PUBLIC, return_value=IP), patch(FETCH, return_value=(404, None)):
            self.assertEqual(check_apply_url("HTTPS://Acme.example/x"), "broken")

    def test_stuck_dns_pool_turns_new_lookups_away_instead_of_queueing(self):
        import threading
        release = threading.Event()
        started = []

        def hang(*args):
            started.append(1)
            release.wait(5)
            return [(2, 1, 6, "", (IP, 80))]

        try:
            with patch("socket.getaddrinfo", side_effect=hang), patch.object(apply_check, "DNS_TIMEOUT_SECONDS", 0.02):
                for _ in range(apply_check._DNS_SLOTS):
                    with self.assertRaises(TimeoutError):
                        apply_check._resolve_public("hang.example", 80)
                with self.assertRaises(TimeoutError):  # pool full: refused at once, not queued
                    apply_check._resolve_public("hang.example", 80)
                self.assertLessEqual(len(started), apply_check._DNS_SLOTS)
        finally:
            release.set()

    def test_slot_is_returned_when_a_lookup_finishes(self):
        info = [(2, 1, 6, "", (IP, 80))]
        with patch("socket.getaddrinfo", return_value=info):
            for _ in range(apply_check._DNS_SLOTS * 3):
                self.assertEqual(apply_check._resolve_public("ok.example", 80), IP)

    def test_whole_check_has_a_deadline_across_redirects(self):
        calls = []

        def slow(url, ip, remaining):
            calls.append(remaining)
            import time
            time.sleep(0.06)
            return 302, "/next"

        with patch(PUBLIC, return_value=IP), patch(FETCH, side_effect=slow), \
                patch.object(apply_check, "TOTAL_DEADLINE_SECONDS", 0.1):
            self.assertEqual(check_apply_url("https://acme.example/a"), "ok")  # too slow to judge
        self.assertLess(len(calls), apply_check.MAX_REDIRECTS)

    def test_trickling_server_is_cut_off_at_the_deadline(self):
        import socket
        import threading
        import time
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        stop = threading.Event()

        def trickle():
            conn, _ = server.accept()
            conn.recv(1024)
            while not stop.is_set():
                try:
                    conn.send(b"H")
                except OSError:
                    break
                time.sleep(0.05)
            conn.close()

        threading.Thread(target=trickle, daemon=True).start()
        started = time.monotonic()
        try:
            with self.assertRaises((OSError, http.client.HTTPException)):
                apply_check._fetch_status(f"http://trickle.example:{server.getsockname()[1]}/", "127.0.0.1", 0.5)
            self.assertLess(time.monotonic() - started, 3)
        finally:
            stop.set()
            server.close()
