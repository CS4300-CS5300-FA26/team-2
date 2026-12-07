from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from listings.models import Listing
from tracking.management.commands.run_alert_matching import CLAIM_TTL, _claim_pending, _release, create_notifications
from tracking.models import Alert, Notification

User = get_user_model()


class RunAlertMatchingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="e", password="pw")

    def test_creates_notification_for_keyword_match(self):
        alert = Alert.objects.create(user=self.user, keywords="backend")
        listing = Listing.objects.create(title="Backend Intern", company="Acme")
        call_command("run_alert_matching")
        self.assertEqual(Notification.objects.filter(alert=alert, listing=listing).count(), 1)

    def test_no_notification_for_non_matching_listing(self):
        Alert.objects.create(user=self.user, keywords="backend")
        Listing.objects.create(title="Frontend Intern", company="Acme")
        call_command("run_alert_matching")
        self.assertEqual(Notification.objects.count(), 0)

    def test_paused_alert_is_skipped(self):
        Alert.objects.create(user=self.user, keywords="backend", is_active=False)
        Listing.objects.create(title="Backend Intern", company="Acme")
        call_command("run_alert_matching")
        self.assertEqual(Notification.objects.count(), 0)

    def test_rerun_does_not_duplicate_notification(self):
        alert = Alert.objects.create(user=self.user, keywords="backend")
        Listing.objects.create(title="Backend Intern", company="Acme")
        call_command("run_alert_matching")
        call_command("run_alert_matching")
        self.assertEqual(Notification.objects.filter(alert=alert).count(), 1)

    def test_one_bad_alert_does_not_abort_others(self):
        from unittest.mock import patch

        # created first, so it's processed first (default queryset order is by pk)
        # and is the one whose match_alert call raises below.
        Alert.objects.create(user=self.user, keywords="frontend")
        good_alert = Alert.objects.create(user=self.user, keywords="backend")
        listing = Listing.objects.create(title="Backend Intern", company="Acme")

        from tracking.management.commands import run_alert_matching as cmd_module

        original = cmd_module.match_alert
        calls = {"n": 0}

        def flaky_match(alert):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            return original(alert)

        with patch("tracking.management.commands.run_alert_matching.match_alert", side_effect=flaky_match):
            call_command("run_alert_matching")

        self.assertEqual(Notification.objects.filter(alert=good_alert, listing=listing).count(), 1)

    def test_widened_alert_rematches_previously_unmatched_older_listing(self):
        # A Listing created before another Listing that later got notified must
        # still be re-evaluated once the alert's criteria widen to match it.
        alert = Alert.objects.create(user=self.user, keywords="backend")
        old_listing = Listing.objects.create(title="Frontend Intern", company="Acme")  # no match yet
        new_listing = Listing.objects.create(title="Backend Intern", company="Acme")  # matches, becomes "latest"
        call_command("run_alert_matching")
        self.assertEqual(Notification.objects.filter(alert=alert, listing=new_listing).count(), 1)
        self.assertEqual(Notification.objects.filter(alert=alert, listing=old_listing).count(), 0)

        alert.keywords = "intern"  # widen criteria to now match old_listing too
        alert.save()
        call_command("run_alert_matching")
        self.assertEqual(Notification.objects.filter(alert=alert, listing=old_listing).count(), 1)

    def test_location_only_alert_matches_listing_location(self):
        alert = Alert.objects.create(user=self.user, location="Denver")  # no keywords
        match = Listing.objects.create(title="Backend Intern", company="Acme", location="Denver, CO; Remote")
        Listing.objects.create(title="Backend Intern", company="Acme", location="Austin, TX")
        call_command("run_alert_matching")
        self.assertEqual(list(Notification.objects.filter(alert=alert).values_list("listing", flat=True)), [match.id])

    def test_keywords_and_location_must_both_match(self):
        alert = Alert.objects.create(user=self.user, keywords="backend", location="Denver")
        both = Listing.objects.create(title="Backend Intern", company="Acme", location="Denver, CO")
        Listing.objects.create(title="Backend Intern", company="Acme", location="Austin, TX")
        Listing.objects.create(title="Designer", company="Acme", location="Denver, CO")
        call_command("run_alert_matching")
        self.assertEqual(list(Notification.objects.filter(alert=alert).values_list("listing", flat=True)), [both.id])

    def test_job_type_matches_title_or_remote_type(self):
        alert = Alert.objects.create(user=self.user, job_type="intern")
        by_title = Listing.objects.create(title="Backend Intern", company="Acme")
        Listing.objects.create(title="Backend Engineer", company="Acme")
        call_command("run_alert_matching")
        self.assertEqual(list(Notification.objects.filter(alert=alert).values_list("listing", flat=True)), [by_title.id])


class InstantEmailTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="f", password="pw", email="f@example.com")

    def test_instant_email_alert_sends_one_email_for_one_match(self):
        from django.core import mail

        Alert.objects.create(
            user=self.user, keywords="backend", notify_method=Alert.NotifyMethod.EMAIL
        )
        Listing.objects.create(title="Backend Intern", company="Acme")
        call_command("run_alert_matching")
        self.assertEqual(len(mail.outbox), 1)
        notification = Notification.objects.get()
        self.assertIsNotNone(notification.emailed_at)

    def test_in_app_alert_sends_no_email(self):
        from django.core import mail

        Alert.objects.create(user=self.user, keywords="backend")  # default in_app
        Listing.objects.create(title="Backend Intern", company="Acme")
        call_command("run_alert_matching")
        self.assertEqual(len(mail.outbox), 0)

    def test_email_failure_leaves_notification_retryable(self):
        from unittest.mock import patch

        Alert.objects.create(
            user=self.user, keywords="backend", notify_method=Alert.NotifyMethod.EMAIL
        )
        Listing.objects.create(title="Backend Intern", company="Acme")
        with patch(
            "tracking.management.commands.run_alert_matching.send_mail",
            side_effect=RuntimeError("smtp down"),
        ):
            call_command("run_alert_matching")
        notification = Notification.objects.get()
        self.assertIsNone(notification.emailed_at)


class DailyDigestTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="g", password="pw", email="g@example.com")

    def _freeze_hour(self, hour):
        from unittest.mock import patch

        frozen = timezone.now().replace(hour=hour, minute=0, second=0, microsecond=0)
        return patch(
            "tracking.management.commands.run_alert_matching.timezone.now", return_value=frozen
        )

    def test_daily_alert_does_not_email_outside_digest_hour(self):
        from datetime import time

        from django.core import mail

        Alert.objects.create(
            user=self.user, keywords="backend",
            notify_method=Alert.NotifyMethod.EMAIL,
            frequency=Alert.Frequency.DAILY, digest_time=time(9, 0),
        )
        Listing.objects.create(title="Backend Intern", company="Acme")
        with self._freeze_hour(14):
            call_command("run_alert_matching")
        self.assertEqual(len(mail.outbox), 0)
        notification = Notification.objects.get()
        self.assertIsNone(notification.emailed_at)

    def test_daily_alert_batches_matches_into_one_email_at_digest_hour(self):
        from datetime import time

        from django.core import mail

        Alert.objects.create(
            user=self.user, keywords="backend",
            notify_method=Alert.NotifyMethod.EMAIL,
            frequency=Alert.Frequency.DAILY, digest_time=time(9, 0),
        )
        Listing.objects.create(title="Backend Intern", company="Acme")
        Listing.objects.create(title="Backend Engineer", company="Globex")
        with self._freeze_hour(9):
            call_command("run_alert_matching")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(Notification.objects.filter(emailed_at__isnull=False).count(), 2)


class AlertEmailContentTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="h", password="pw", email="h@example.com")

    def test_email_lists_location_apply_link_and_site_links(self):
        from django.core import mail

        Alert.objects.create(user=self.user, keywords="backend", notify_method=Alert.NotifyMethod.EMAIL)
        Listing.objects.create(
            title="Backend Intern", company="Acme", location="Denver, CO",
            remote_type="hybrid", apply_url="https://acme.example/apply",
        )
        call_command("run_alert_matching")
        message = mail.outbox[0]
        self.assertIn("backend", message.subject)
        for text in (message.body, message.alternatives[0][0]):
            self.assertIn("Backend Intern", text)
            self.assertIn("Acme", text)
            self.assertIn("Denver, CO", text)
            self.assertIn("https://acme.example/apply", text)
            self.assertIn("/notifications", text)
        self.assertEqual(message.alternatives[0][1], "text/html")

    def test_html_escapes_listing_text(self):
        from django.core import mail

        Alert.objects.create(user=self.user, keywords="backend", notify_method=Alert.NotifyMethod.EMAIL)
        Listing.objects.create(title="Backend <script>x</script>", company="Acme")
        call_command("run_alert_matching")
        html = mail.outbox[0].alternatives[0][0]
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)


class OneEmailForManyMatchesTests(TestCase):
    """PR #131 review (Nicole): 20 matches must be ONE email, not 20."""

    def setUp(self):
        self.user = User.objects.create_user(username="m", password="pw", email="m@example.com")
        self.alert = Alert.objects.create(user=self.user, keywords="backend", notify_method=Alert.NotifyMethod.EMAIL)

    def test_all_instant_matches_go_in_one_email(self):
        from django.core import mail

        for i in range(20):
            Listing.objects.create(title=f"Backend Engineer {i}", company="Acme")
        call_command("run_alert_matching")
        self.assertEqual(len(mail.outbox), 1)
        for i in range(20):
            self.assertIn(f"Backend Engineer {i}", mail.outbox[0].body)
        self.assertIn("20 new jobs", mail.outbox[0].subject)
        self.assertEqual(Notification.objects.filter(emailed_at__isnull=False).count(), 20)
        call_command("run_alert_matching")  # nothing new: nothing more sent
        self.assertEqual(len(mail.outbox), 1)

    def test_very_long_lists_are_capped_but_all_are_marked_sent(self):
        from django.core import mail

        for i in range(60):
            Listing.objects.create(title=f"Backend Engineer {i}", company="Acme")
        call_command("run_alert_matching")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("and 35 more", mail.outbox[0].body)
        self.assertEqual(Notification.objects.filter(emailed_at__isnull=False).count(), 60)

    def test_failed_send_keeps_every_match_for_retry(self):
        from unittest.mock import patch

        for i in range(3):
            Listing.objects.create(title=f"Backend Engineer {i}", company="Acme")
        with patch("tracking.management.commands.run_alert_matching.send_mail", side_effect=RuntimeError("down")):
            call_command("run_alert_matching")
        self.assertEqual(Notification.objects.filter(emailed_at__isnull=True).count(), 3)

    def test_user_without_email_gets_notifications_but_no_send_attempt(self):
        from unittest.mock import patch

        self.user.email = ""
        self.user.save()
        Listing.objects.create(title="Backend Engineer", company="Acme")
        with patch("tracking.management.commands.run_alert_matching.send_mail") as send:
            call_command("run_alert_matching")
        send.assert_not_called()
        self.assertEqual(Notification.objects.count(), 1)


class EmailSafetyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="s", password="pw", email="s@example.com")

    def test_only_http_and_https_apply_links_are_rendered(self):
        from django.core import mail

        Alert.objects.create(user=self.user, keywords="backend", notify_method=Alert.NotifyMethod.EMAIL)
        Listing.objects.create(title="Backend Bad", company="Acme", apply_url="javascript:alert(1)")
        Listing.objects.create(title="Backend Good", company="Acme", apply_url="https://acme.example/apply")
        call_command("run_alert_matching")
        message = mail.outbox[0]
        html = message.alternatives[0][0]
        for text in (message.body, html):
            self.assertNotIn("javascript:", text)
            self.assertIn("Backend Bad", text)  # the job is still listed, just without a link
            self.assertIn("https://acme.example/apply", text)

    def test_newlines_in_alert_text_cannot_break_the_subject(self):
        from django.core import mail

        Alert.objects.create(
            user=self.user, keywords="backend\r\nBcc: x@evil.example", notify_method=Alert.NotifyMethod.EMAIL
        )
        Listing.objects.create(title="Backend\r\nBcc: x@evil.example Engineer", company="Acme")
        call_command("run_alert_matching")
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("\n", mail.outbox[0].subject)
        self.assertNotIn("\r", mail.outbox[0].subject)

    def test_long_alert_text_is_trimmed_in_the_subject(self):
        from django.core import mail

        long_text = "backend " + "x" * 190
        Alert.objects.create(user=self.user, keywords=long_text, notify_method=Alert.NotifyMethod.EMAIL)
        Listing.objects.create(title=long_text, company="Acme")
        call_command("run_alert_matching")
        self.assertLess(len(mail.outbox[0].subject), 200)


class DigestTimingTests(TestCase):
    """PR #131 review: digests respect the minute, never fire early, never send twice."""

    def setUp(self):
        self.user = User.objects.create_user(username="d", password="pw", email="d@example.com")
        from datetime import time

        self.alert = Alert.objects.create(
            user=self.user, keywords="backend", notify_method=Alert.NotifyMethod.EMAIL,
            frequency=Alert.Frequency.DAILY, digest_time=time(9, 30),
        )
        Listing.objects.create(title="Backend Engineer", company="Acme")

    def _run_at(self, hour, minute=0):
        from unittest.mock import patch

        frozen = timezone.now().replace(hour=hour, minute=minute, second=0, microsecond=0)
        with patch("tracking.management.commands.run_alert_matching.timezone.now", return_value=frozen):
            call_command("run_alert_matching")

    def test_not_sent_before_the_digest_time(self):
        from django.core import mail

        self._run_at(9, 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_sent_by_the_first_hourly_run_after_the_digest_time(self):
        from django.core import mail

        self._run_at(10, 0)  # cron runs on the hour; 09:30 is due, so the 10:00 run sends it
        self.assertEqual(len(mail.outbox), 1)

    def test_not_sent_again_in_the_same_window(self):
        from django.core import mail

        self._run_at(9, 30)
        self._run_at(9, 45)
        self.assertEqual(len(mail.outbox), 1)

    def test_not_sent_long_after_the_digest_time(self):
        from django.core import mail

        self._run_at(12, 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_digest_time_just_before_midnight_is_sent_by_the_midnight_run(self):
        from datetime import time

        from django.core import mail

        self.alert.digest_time = time(23, 30)
        self.alert.save()
        self._run_at(0, 0)
        self.assertEqual(len(mail.outbox), 1)


class NoDuplicateEmailsTests(TestCase):
    """Two overlapping runs (e.g. the cron call is retried while the first is still sending) must not
    email the same matches twice."""

    def setUp(self):
        self.user = User.objects.create_user(username="n", password="pw", email="n@example.com")
        self.alert = Alert.objects.create(user=self.user, keywords="backend", notify_method=Alert.NotifyMethod.EMAIL)
        for i in range(3):
            Listing.objects.create(title=f"Backend Engineer {i}", company="Acme")

    def test_a_second_run_during_the_first_send_sends_nothing(self):
        from datetime import timedelta
        from unittest.mock import patch

        from django.core import mail

        from tracking.management.commands import run_alert_matching as cmd

        real_send_mail = cmd.send_mail
        calls = []

        def send_and_overlap(*args, **kwargs):
            if not calls:  # while the first run is "sending", a retried run starts
                calls.append(1)
                cmd.process_alert(self.alert, timezone.now() + timedelta(seconds=1))
            return real_send_mail(*args, **kwargs)

        with patch.object(cmd, "send_mail", side_effect=send_and_overlap):
            call_command("run_alert_matching")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(Notification.objects.filter(emailed_at__isnull=False).count(), 3)

    def test_failed_send_releases_the_claim_so_the_next_run_retries(self):
        from unittest.mock import patch

        from django.core import mail

        with patch("tracking.management.commands.run_alert_matching.send_mail", side_effect=RuntimeError("down")):
            call_command("run_alert_matching")
        self.assertEqual(Notification.objects.filter(emailed_at__isnull=False).count(), 0)
        call_command("run_alert_matching")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(Notification.objects.filter(emailed_at__isnull=False).count(), 3)


class AlertCommandRobustnessTests(TestCase):
    def test_inactive_user_gets_no_notifications(self):
        user = User.objects.create_user(username="gone", password="pw", is_active=False)
        Alert.objects.create(user=user, keywords="backend")
        Listing.objects.create(title="Backend Intern", company="Acme")
        call_command("run_alert_matching")
        self.assertEqual(Notification.objects.count(), 0)

    def test_notifications_list_does_not_query_per_row(self):
        from rest_framework.test import APIClient
        user = User.objects.create_user(username="n", password="pw")
        alert = Alert.objects.create(user=user, keywords="x")
        for i in range(5):
            Notification.objects.create(user=user, alert=alert, listing=Listing.objects.create(title=f"x{i}", company="c"))
        client = APIClient()
        client.force_authenticate(user)
        with self.assertNumQueries(1):
            self.assertEqual(len(client.get("/api/notifications/").data), 5)


class RaceTests(TestCase):
    """Overlapping runs / crashed runs (deterministic: each step of the race is played in order)."""

    def setUp(self):
        self.user = User.objects.create_user(username="r", password="pw", email="r@example.com")
        self.alert = Alert.objects.create(user=self.user, keywords="backend", notify_method="email")
        self.listing = Listing.objects.create(title="Backend Intern", company="Acme")

    def test_database_refuses_duplicate_notification(self):
        Notification.objects.create(user=self.user, alert=self.alert, listing=self.listing)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Notification.objects.create(user=self.user, alert=self.alert, listing=self.listing)

    def test_create_notifications_survives_a_run_that_inserted_first(self):
        # the other run inserts after match_alert() listed the listing as new
        def match_then_other_run_inserts(alert):
            found = list(Listing.objects.all())
            Notification.objects.create(user=self.user, alert=alert, listing=self.listing)
            return found

        with patch("tracking.management.commands.run_alert_matching.match_alert", match_then_other_run_inserts):
            create_notifications(self.alert)
        self.assertEqual(Notification.objects.filter(alert=self.alert).count(), 1)

    def test_second_claim_gets_nothing_while_first_is_outstanding(self):
        Notification.objects.create(user=self.user, alert=self.alert, listing=self.listing)
        now = timezone.now()
        self.assertEqual(len(_claim_pending(self.alert, now)), 1)
        self.assertEqual(_claim_pending(self.alert, now), [])  # same `now`: still nothing

    def test_release_by_one_run_does_not_free_another_runs_claim(self):
        Notification.objects.create(user=self.user, alert=self.alert, listing=self.listing)
        mine = _claim_pending(self.alert)
        stale_copy = list(mine)
        # simulate: my claim expired and another run re-claimed it, then my late _release runs
        Notification.objects.update(claimed_at=timezone.now() - timedelta(minutes=30))
        theirs = _claim_pending(self.alert)
        self.assertEqual(len(theirs), 1)
        _release(stale_copy)
        self.assertIsNotNone(Notification.objects.get().claimed_at)

    def test_claim_from_a_crashed_run_is_retaken_after_expiry(self):
        Notification.objects.create(user=self.user, alert=self.alert, listing=self.listing)
        _claim_pending(self.alert)  # run dies here: never sent, never released
        self.assertIsNone(Notification.objects.get().emailed_at)
        self.assertEqual(_claim_pending(self.alert), [])  # recent claim: another run may be sending
        Notification.objects.update(claimed_at=timezone.now() - CLAIM_TTL - timedelta(seconds=1))
        self.assertEqual(len(_claim_pending(self.alert)), 1)

    def test_run_is_skipped_when_another_run_holds_the_lock(self):
        Notification.objects.create(user=self.user, alert=self.alert, listing=self.listing)

        @contextmanager
        def busy():
            yield False

        with patch("tracking.management.commands.run_alert_matching._single_run_lock", busy):
            call_command("run_alert_matching")
        self.assertEqual(Notification.objects.filter(emailed_at__isnull=False).count(), 0)
        self.assertEqual(len(mail.outbox), 0)
