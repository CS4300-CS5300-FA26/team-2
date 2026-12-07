"""Real-thread concurrency checks that only mean something on PostgreSQL (row locks, advisory
locks, ON CONFLICT). External services are mocked; each thread uses its own DB connection."""
import threading
import time
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection, connections
from django.test import Client, TransactionTestCase, override_settings

from listings.models import Bookmark, Listing, Report
from resumes.models import Resume
from tracking.management.commands import run_alert_matching as ram
from tracking.models import Alert, Notification

User = get_user_model()


def run_parallel(fns):
    """Run callables at the same instant in real threads; return (results, errors)."""
    start = threading.Barrier(len(fns))
    results, errors = [], []

    def worker(fn):
        start.wait()
        try:
            results.append(fn())
        except Exception as error:  # a crash/deadlock in any thread must fail the test
            errors.append(error)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(fn,)) for fn in fns]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads), "deadlock: thread still running"
    return results, errors


def advisory_lock_is_free():
    """Probe from a brand-new connection (the lock is per session)."""
    from django.db import connection as c
    holder = c.copy()
    try:
        with holder.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(%s)", [ram.ALERT_RUN_LOCK_ID])
            got = cur.fetchone()[0]
            if got:
                cur.execute("SELECT pg_advisory_unlock(%s)", [ram.ALERT_RUN_LOCK_ID])
            return got
    finally:
        holder.close()


@unittest.skipUnless(connection.vendor == "postgresql", "needs PostgreSQL")
class ConcurrentAlertRunTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="alice", password="pw", email="alice@example.com")
        self.alerts = [
            Alert.objects.create(user=self.user, keywords=f"job{i}", notify_method="email", frequency="instant")
            for i in range(3)
        ]
        for i in range(3):
            for n in range(4):
                Listing.objects.create(title=f"job{i} role {n}", company="Acme")

    def slow_send(self, *args, **kwargs):
        time.sleep(0.4)  # keep the first run inside its send long enough for the others to overlap
        return real_send(*args, **kwargs)

    def assert_one_batch_per_alert(self):
        self.assertEqual(len(mail.outbox), 3)  # one email per alert, not more
        self.assertEqual(Notification.objects.count(), 12)
        self.assertEqual(Notification.objects.filter(emailed_at__isnull=True).count(), 0)
        self.assertEqual(Notification.objects.filter(claimed_at__isnull=False, emailed_at__isnull=True).count(), 0)

    def test_two_concurrent_runs_send_one_batch_per_alert(self):
        with patch.object(ram, "send_mail", side_effect=self.slow_send):
            results, errors = run_parallel([lambda: call_command("run_alert_matching")] * 2)
        self.assertEqual(errors, [])
        self.assert_one_batch_per_alert()
        self.assertTrue(advisory_lock_is_free())

    def test_without_advisory_lock_the_claim_alone_prevents_double_email(self):
        # simulates a second code path (e.g. alert creation) or a lock-less backend running at once
        import contextlib
        with patch.object(ram, "_single_run_lock", lambda: contextlib.nullcontext(True)), \
                patch.object(ram, "send_mail", side_effect=self.slow_send):
            results, errors = run_parallel([lambda: call_command("run_alert_matching")] * 4)
        self.assertEqual(errors, [])
        self.assert_one_batch_per_alert()

    def test_lock_released_after_normal_run_and_after_exception(self):
        call_command("run_alert_matching")
        self.assertTrue(advisory_lock_is_free())
        with patch.object(ram, "process_alert", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                call_command("run_alert_matching")
        self.assertTrue(advisory_lock_is_free())

    def test_run_does_not_leak_connections(self):
        def count():
            with connection.cursor() as cur:
                cur.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")
                return cur.fetchone()[0]
        before = count()
        for _ in range(5):
            run_parallel([lambda: call_command("run_alert_matching")] * 3)
        self.assertLessEqual(count(), before + 1)

    def test_failed_send_is_released_and_retried(self):
        with patch.object(ram, "send_mail", side_effect=OSError("smtp down")):
            call_command("run_alert_matching")
        self.assertEqual(Notification.objects.filter(claimed_at__isnull=False).count(), 0)
        self.assertEqual(len(mail.outbox), 0)
        call_command("run_alert_matching")
        self.assert_one_batch_per_alert()

    def test_parallel_create_notifications_never_duplicate(self):
        alert = self.alerts[0]
        results, errors = run_parallel([lambda: ram.create_notifications(alert)] * 8)
        self.assertEqual(errors, [])
        self.assertEqual(Notification.objects.filter(alert=alert).count(), 4)


real_send = ram.send_mail


@unittest.skipUnless(connection.vendor == "postgresql", "needs PostgreSQL")
class ConcurrentApiTests(TransactionTestCase):
    def setUp(self):
        self.media = TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        override = override_settings(MEDIA_ROOT=self.media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.user = User.objects.create_user(username="bob", password="pw", first_name="B", last_name="O", email="bob@example.com")
        self.listing = Listing.objects.create(title="Intern", company="Acme")

    def web(self):
        c = Client()
        c.force_login(self.user)
        return c

    def resume(self, name, default=False):
        return Resume.objects.create(owner=self.user, is_default=default,
                                     file=SimpleUploadedFile(name, b"%PDF-1.4 x", content_type="application/pdf"))

    def test_parallel_set_default_leaves_exactly_one_default(self):
        rs = [self.resume(f"r{i}.pdf", default=i == 0) for i in range(4)]
        results, errors = run_parallel([
            (lambda r=r: self.web().post(f"/api/resumes/{r.id}/default/").status_code) for r in rs * 2])
        self.assertEqual(errors, [])
        self.assertEqual(set(results), {200})
        self.assertEqual(Resume.objects.filter(owner=self.user, is_default=True).count(), 1)

    def test_default_delete_and_set_default_race(self):
        a, b, c = self.resume("a.pdf", True), self.resume("b.pdf"), self.resume("c.pdf")
        results, errors = run_parallel([
            lambda: self.web().delete(f"/api/resumes/{a.id}/").status_code,
            lambda: self.web().post(f"/api/resumes/{c.id}/default/").status_code,
            lambda: self.web().delete(f"/api/resumes/{c.id}/").status_code,
            lambda: self.web().post(f"/api/resumes/{b.id}/replace/",
                                    {"file": SimpleUploadedFile("n.pdf", b"%PDF-1.4 n", content_type="application/pdf")}).status_code,
        ])
        self.assertEqual(errors, [])
        self.assertTrue(all(code < 500 for code in results), results)
        self.assertEqual(Resume.objects.filter(owner=self.user, is_default=True).count(), 1)

    def test_parallel_uploads_respect_the_cap(self):
        with override_settings(RESUME_MAX_FILES=3):
            def up(i):
                return self.web().post("/api/resumes/", {"file": SimpleUploadedFile(
                    f"u{i}.pdf", b"%PDF-1.4 u", content_type="application/pdf")}).status_code
            results, errors = run_parallel([(lambda i=i: up(i)) for i in range(8)])
        self.assertEqual(errors, [])
        self.assertEqual(sorted(results), [201] * 3 + [409] * 5)
        self.assertEqual(Resume.objects.filter(owner=self.user, is_default=True).count(), 1)

    def test_parallel_reports_store_one_row_and_never_500(self):
        results, errors = run_parallel([
            (lambda: self.web().post(f"/api/listings/{self.listing.id}/report/", {"reason": "fake"},
                                     content_type="application/json").status_code)] * 10)
        self.assertEqual(errors, [])
        self.assertEqual(sorted(results), [200] * 9 + [201])
        self.assertEqual(Report.objects.filter(listing=self.listing).count(), 1)

    def test_parallel_signup_same_username_creates_one_user(self):
        body = {"username": "newbie", "password1": "Zx9!kqpwoe3", "password2": "Zx9!kqpwoe3"}
        results, errors = run_parallel([
            (lambda: Client().post("/api/auth/signup", body, content_type="application/json").status_code)] * 8)
        self.assertEqual(errors, [])
        self.assertTrue(all(code < 500 for code in results), results)
        self.assertEqual(User.objects.filter(username="newbie").count(), 1)

    def test_status_change_racing_bookmark_removal_never_resurrects_or_500s(self):
        for _ in range(10):
            Bookmark.objects.create(user=self.user, listing=self.listing)
            results, errors = run_parallel([
                lambda: self.web().post(f"/api/listings/{self.listing.id}/status/", {"status": "applied"},
                                        content_type="application/json").status_code,
                lambda: self.web().post(f"/api/listings/{self.listing.id}/remove/").status_code,
            ])
            self.assertEqual(errors, [])
            self.assertTrue(all(code < 500 for code in results), results)
            self.assertEqual(Bookmark.objects.filter(user=self.user).count(), 0)
