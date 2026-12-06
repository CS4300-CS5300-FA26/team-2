from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from listings.models import Listing
from tracking.models import Alert, Notification

User = get_user_model()


class AlertAPITests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="a", password="pw")
        self.other = User.objects.create_user(username="b", password="pw")
        self.client.force_authenticate(self.user)

    def test_create_alert(self):
        response = self.client.post("/api/alerts/", {"keywords": "backend intern"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Alert.objects.get().user, self.user)

    def test_create_rejects_all_blank_criteria(self):
        response = self.client.post("/api/alerts/", {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_list_only_returns_own_alerts(self):
        Alert.objects.create(user=self.user, keywords="mine")
        Alert.objects.create(user=self.other, keywords="theirs")
        response = self.client.get("/api/alerts/")
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["keywords"], "mine")

    def test_pause_via_patch(self):
        alert = Alert.objects.create(user=self.user, keywords="mine")
        response = self.client.patch(f"/api/alerts/{alert.id}/", {"is_active": False}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        alert.refresh_from_db()
        self.assertFalse(alert.is_active)

    def test_delete(self):
        alert = Alert.objects.create(user=self.user, keywords="mine")
        response = self.client.delete(f"/api/alerts/{alert.id}/")
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Alert.objects.filter(id=alert.id).exists())

    def test_edit_criteria(self):
        alert = Alert.objects.create(user=self.user, keywords="old")
        response = self.client.patch(f"/api/alerts/{alert.id}/", {"keywords": "new"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        alert.refresh_from_db()
        self.assertEqual(alert.keywords, "new")

    def test_cannot_access_another_users_alert(self):
        alert = Alert.objects.create(user=self.other, keywords="theirs")
        response = self.client.get(f"/api/alerts/{alert.id}/")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_create_persists_notify_method_frequency_and_digest_time(self):
        response = self.client.post(
            "/api/alerts/",
            {
                "keywords": "backend",
                "notify_method": "email",
                "frequency": "daily",
                "digest_time": "17:30",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["notify_method"], "email")
        self.assertEqual(response.data["frequency"], "daily")
        self.assertEqual(response.data["digest_time"], "17:30:00")

    def test_patch_updates_frequency_and_digest_time(self):
        alert = Alert.objects.create(user=self.user, keywords="backend")
        response = self.client.patch(
            f"/api/alerts/{alert.id}/",
            {"frequency": "daily", "digest_time": "08:00"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        alert.refresh_from_db()
        self.assertEqual(alert.frequency, Alert.Frequency.DAILY)
        self.assertEqual(alert.digest_time.strftime("%H:%M"), "08:00")

    def test_unauthenticated_access_is_rejected(self):
        self.client.force_authenticate(None)
        response = self.client.get("/api/alerts/")
        self.assertIn(response.status_code, (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN))


class AlertCSRFTests(APITestCase):
    """Session-authenticated requests, as the browser makes them.

    force_authenticate skips CSRF, so the tests above can't catch a missing token.
    """

    def setUp(self):
        User.objects.create_user(username="e", password="pw")
        self.client = APIClient(enforce_csrf_checks=True)
        self.client.login(username="e", password="pw")

    def test_create_without_csrf_token_is_rejected(self):
        response = self.client.post("/api/alerts/", {"keywords": "backend"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_list_sets_csrf_cookie_that_allows_create(self):
        self.client.get("/api/alerts/")
        token = self.client.cookies["csrftoken"].value
        response = self.client.post(
            "/api/alerts/", {"keywords": "backend"}, format="json", HTTP_X_CSRFTOKEN=token
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)


class NotificationAPITests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="c", password="pw")
        self.other = User.objects.create_user(username="d", password="pw")
        self.client.force_authenticate(self.user)
        self.alert = Alert.objects.create(user=self.user, keywords="backend")
        self.listing = Listing.objects.create(title="Backend Intern", company="Acme")

    def test_list_only_returns_own_notifications_newest_first(self):
        older = Notification.objects.create(user=self.user, alert=self.alert, listing=self.listing)
        newer = Notification.objects.create(
            user=self.user, alert=self.alert, listing=Listing.objects.create(title="Backend Dev", company="Acme"))
        Notification.objects.create(
            user=self.other,
            alert=Alert.objects.create(user=self.other, keywords="x"),
            listing=self.listing,
        )
        response = self.client.get("/api/notifications/")
        ids = [row["id"] for row in response.data]
        self.assertEqual(ids, [newer.id, older.id])

    def test_cannot_mutate_notifications(self):
        notification = Notification.objects.create(user=self.user, alert=self.alert, listing=self.listing)
        response = self.client.patch(f"/api/notifications/{notification.id}/", {"read": True}, format="json")
        self.assertEqual(response.status_code, 405)

    def test_unauthenticated_access_is_rejected(self):
        self.client.force_authenticate(None)
        response = self.client.get("/api/notifications/")
        self.assertIn(response.status_code, (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN))


class AlertCreateFlowTests(APITestCase):
    """Creating an alert acts right away: matches existing listings and confirms by email."""

    def setUp(self):
        self.user = User.objects.create_user(username="flow", password="pw", email="flow@example.com")
        self.client.force_authenticate(self.user)

    def test_create_matches_existing_listings_immediately(self):
        listing = Listing.objects.create(title="Backend Intern", company="Acme")
        response = self.client.post("/api/alerts/", {"keywords": "backend"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Notification.objects.get().listing, listing)

    def test_email_alert_sends_one_email_with_confirmation_and_all_matches(self):
        from django.core import mail

        for i in range(20):
            Listing.objects.create(title=f"Backend Engineer {i}", company="Acme")
        self.client.post("/api/alerts/", {"keywords": "backend", "notify_method": "email"}, format="json")
        self.assertEqual(len(mail.outbox), 1)  # 20 matches + the confirmation = ONE email (PR #131 review)
        message = mail.outbox[0]
        self.assertIn("alert is on", message.subject.lower())
        self.assertEqual(message.to, ["flow@example.com"])
        for i in range(20):
            self.assertIn(f"Backend Engineer {i}", message.body)
        self.assertEqual(Notification.objects.filter(emailed_at__isnull=False).count(), 20)

    def test_email_alert_with_no_matches_still_gets_a_confirmation(self):
        from django.core import mail

        self.client.post("/api/alerts/", {"keywords": "backend", "notify_method": "email"}, format="json")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("alert is on", mail.outbox[0].subject.lower())

    def test_in_app_alert_sends_no_email(self):
        from django.core import mail

        self.client.post("/api/alerts/", {"keywords": "backend"}, format="json")
        self.assertEqual(len(mail.outbox), 0)

    def test_email_problems_never_fail_the_create(self):
        from unittest.mock import patch

        Listing.objects.create(title="Backend Intern", company="Acme")
        with patch("tracking.management.commands.run_alert_matching.send_mail", side_effect=RuntimeError("down")):
            response = self.client.post("/api/alerts/", {"keywords": "backend", "notify_method": "email"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Alert.objects.count(), 1)
        # a failed email must not stop matching (PR #131 review)
        self.assertEqual(Notification.objects.count(), 1)
        self.assertIsNone(Notification.objects.get().emailed_at)

    def test_creating_a_daily_alert_never_sends_the_digest_early(self):
        from datetime import time
        from unittest.mock import patch

        from django.core import mail
        from django.utils import timezone

        Listing.objects.create(title="Backend Intern", company="Acme")
        frozen = timezone.now().replace(hour=9, minute=0, second=0, microsecond=0)
        with patch("tracking.management.commands.run_alert_matching.timezone.now", return_value=frozen), \
                patch("tracking.views.timezone.now", return_value=frozen):
            self.client.post("/api/alerts/", {
                "keywords": "backend", "notify_method": "email", "frequency": "daily", "digest_time": "09:00",
            }, format="json")
        self.assertEqual(len(mail.outbox), 1)  # only the confirmation
        self.assertIn("alert is on", mail.outbox[0].subject.lower())
        self.assertNotIn("Backend Intern", mail.outbox[0].body)  # matches wait for the scheduled digest
        self.assertEqual(Notification.objects.get().emailed_at, None)
        self.assertEqual(Alert.objects.get().digest_time, time(9, 0))

    def test_user_without_email_gets_no_confirmation_but_alert_still_created(self):
        from django.core import mail

        self.user.email = ""
        self.user.save()
        response = self.client.post("/api/alerts/", {"keywords": "backend", "notify_method": "email"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(mail.outbox), 0)
