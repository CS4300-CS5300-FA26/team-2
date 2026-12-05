import importlib
import threading
import unittest
from datetime import timedelta
from unittest.mock import patch

from django.apps import apps

from django.contrib.auth import get_user_model
from django.core import mail
from django.db import IntegrityError, connection, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from .models import EmailVerification

User = get_user_model()
PW = "Tr1cky-Passw0rd!"


class AuthApiTests(TestCase):
    def post(self, path, data):
        return self.client.post(f"/api/auth/{path}", data, content_type="application/json")

    def test_csrf_sets_cookie(self):
        response = self.client.get("/api/auth/csrf")
        self.assertEqual(response.status_code, 200)
        self.assertIn("csrftoken", response.cookies)

    def test_csrf_enforced_on_login(self):
        c = Client(enforce_csrf_checks=True)
        body = {"username": "u", "password": PW}
        User.objects.create_user(username="u", password=PW)
        self.assertEqual(c.post("/api/auth/login", body, content_type="application/json").status_code, 403)
        token = c.get("/api/auth/csrf").json()["csrfToken"]
        response = c.post("/api/auth/login", body, content_type="application/json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)

    def test_me_logged_out_and_in(self):
        self.assertEqual(self.client.get("/api/auth/me").json(), {"user": None})
        User.objects.create_user(username="u", password=PW)
        self.client.login(username="u", password=PW)
        user = self.client.get("/api/auth/me").json()["user"]
        self.assertEqual(user["username"], "u")
        self.assertFalse(user["profile_complete"])

    def test_login_ok_and_bad(self):
        User.objects.create_user(username="u", password=PW)
        self.assertEqual(self.post("login", {"username": "u", "password": "nope"}).status_code, 400)
        response = self.post("login", {"username": "u", "password": PW})
        self.assertEqual(response.json()["user"]["username"], "u")
        self.assertIsNotNone(self.client.get("/api/auth/me").json()["user"])

    def test_logout(self):
        User.objects.create_user(username="u", password=PW)
        self.client.login(username="u", password=PW)
        self.post("logout", {})
        self.assertIsNone(self.client.get("/api/auth/me").json()["user"])

    def test_signup_creates_and_logs_in(self):
        response = self.post("signup", {"username": "new", "password1": PW, "password2": PW})
        self.assertEqual(response.status_code, 201)
        self.assertTrue(User.objects.filter(username="new").exists())
        self.assertIsNotNone(self.client.get("/api/auth/me").json()["user"])

    def test_signup_weak_and_short_passwords_rejected(self):
        for pw, msg in (("12345678", "too common"), ("Ab1!", "too short")):
            response = self.post("signup", {"username": "new", "password1": pw, "password2": pw})
            self.assertEqual(response.status_code, 400)
            self.assertIn(msg, str(response.json()["errors"]["password2"]))
        self.assertFalse(User.objects.filter(username="new").exists())

    def test_profile_needs_login(self):
        self.assertEqual(self.post("signup/profile", {}).status_code, 401)

    def test_profile_saved_and_complete(self):
        User.objects.create_user(username="u", password=PW)
        self.client.login(username="u", password=PW)
        response = self.post("signup/profile", {"first_name": "Ada", "last_name": "L", "email": "ada@example.com"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["user"]["profile_complete"])

    def test_profile_missing_field_and_bad_email_rejected(self):
        user = User.objects.create_user(username="u", password=PW)
        self.client.login(username="u", password=PW)
        response = self.post("signup/profile", {"first_name": "Ada", "last_name": "", "email": "ada@example.com"})
        self.assertIn("last_name", response.json()["errors"])
        response = self.post("signup/profile", {"first_name": "Ada", "last_name": "L", "email": "nope"})
        self.assertIn("email", response.json()["errors"])
        user.refresh_from_db()
        self.assertEqual(user.first_name, "")

    def test_profile_duplicate_email_blocked(self):
        User.objects.create_user(username="a", password=PW, email="Ada@example.com")
        User.objects.create_user(username="u", password=PW)
        self.client.login(username="u", password=PW)
        response = self.post("signup/profile", {"first_name": "B", "last_name": "C", "email": "ada@example.com"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.json()["errors"])


class SignupStepGuardTests(TestCase):
    """US1.2/US1.3: a half-signed-up user can't use the rest of the API."""

    def post(self, path, data):
        return self.client.post(f"/api/auth/{path}", data, content_type="application/json")

    def test_cannot_skip_profile_step(self):
        self.post("signup", {"username": "new", "password1": PW, "password2": PW})
        self.assertEqual(self.client.get("/api/listings/feed/").status_code, 403)
        self.assertEqual(self.client.get("/api/listings/saved/").status_code, 403)
        # logging out and back in doesn't get around it
        self.post("logout", {})
        self.post("login", {"username": "new", "password": PW})
        self.assertEqual(self.client.get("/api/listings/feed/").status_code, 403)
        # login/me still work so the app can send them to the right step
        self.assertFalse(self.client.get("/api/auth/me").json()["user"]["email_verified"])

    def test_old_accounts_count_as_verified(self):
        User.objects.create_user(username="old", password=PW, first_name="O", last_name="L", email="old@example.com")
        self.client.login(username="old", password=PW)
        self.assertTrue(self.client.get("/api/auth/me").json()["user"]["email_verified"])
        self.assertEqual(self.client.get("/api/listings/feed/").status_code, 200)

    @override_settings(EMAIL_VERIFICATION=False)
    def test_no_email_server_skips_code_step(self):
        self.post("signup", {"username": "new", "password1": PW, "password2": PW})
        response = self.post("signup/profile", {"first_name": "Ada", "last_name": "L", "email": "ada@example.com"})
        self.assertTrue(response.json()["user"]["email_verified"])
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.client.get("/api/listings/feed/").status_code, 200)


class ProfileStepLockedTests(TestCase):
    """PR #77 review: once step 2 is done, signup/profile can't change the email."""

    def post(self, path, data):
        return self.client.post(f"/api/auth/{path}", data, content_type="application/json")

    def setUp(self):
        self.post("signup", {"username": "newuser", "password1": PW, "password2": PW})
        self.post("signup/profile", {"first_name": "Ada", "last_name": "L", "email": "ada@example.com"})
        self.code = EmailVerification.objects.get(user__username="newuser").code

    def assert_email_locked(self):
        response = self.post("signup/profile", {"first_name": "Ada", "last_name": "L", "email": "evil@example.com"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("already finished", response.json()["errors"]["__all__"][0])
        self.assertEqual(User.objects.get(username="newuser").email, "ada@example.com")

    def test_fixing_email_on_step_3_sends_new_code(self):
        profile = {"first_name": "Ada", "last_name": "L", "email": "fixed@example.com"}
        # within a minute of the last code: refused, nothing changes
        response = self.post("signup/profile", profile)
        self.assertIn("Wait a minute", response.json()["errors"]["email"][0])
        self.assertEqual(User.objects.get(username="newuser").email, "ada@example.com")
        # later: saved, and the old code stops working
        EmailVerification.objects.update(sent_at=timezone.now() - timedelta(minutes=2))
        self.assertFalse(self.post("signup/profile", profile).json()["user"]["email_verified"])
        self.assertEqual(mail.outbox[-1].to, ["fixed@example.com"])
        new_code = EmailVerification.objects.get(user__username="newuser").code
        self.assertIn(new_code, mail.outbox[-1].body)
        if new_code != self.code:
            self.assertEqual(self.post("signup/verify", {"code": self.code}).status_code, 400)
        self.assertEqual(self.post("signup/verify", {"code": new_code}).status_code, 200)

    def test_name_change_on_step_3_keeps_code(self):
        self.post("signup/profile", {"first_name": "Ada", "last_name": "Lovelace", "email": "ADA@example.com"})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(EmailVerification.objects.get(user__username="newuser").code, self.code)

    def test_verified_user_cannot_change_email(self):
        self.post("signup/verify", {"code": self.code})
        self.assert_email_locked()
        self.assertTrue(self.client.get("/api/auth/me").json()["user"]["email_verified"])

    def test_old_account_without_profile_must_verify_new_email(self):
        # accounts from before US1.2/US1.3: no row and no profile yet
        User.objects.create_user(username="old", password=PW)
        self.client.login(username="old", password=PW)
        response = self.post("signup/profile", {"first_name": "O", "last_name": "L", "email": "old@example.com"})
        self.assertFalse(response.json()["user"]["email_verified"])
        self.assertEqual(mail.outbox[-1].to, ["old@example.com"])


class SignupVerifyStepTests(TestCase):

    def post(self, path, data):
        return self.client.post(f"/api/auth/{path}", data, content_type="application/json")

    def setUp(self):
        self.post("signup", {"username": "newuser", "password1": PW, "password2": PW})
        self.user = User.objects.get(username="newuser")
        # finishing step 2 sends the code
        response = self.post("signup/profile", {"first_name": "Ada", "last_name": "Lovelace", "email": "ada@example.com"})
        self.assertFalse(response.json()["user"]["email_verified"])
        self.code = EmailVerification.objects.get(user=self.user).code
        self.wrong = "000000" if self.code != "000000" else "111111"

    # helper: pretend the last code was emailed this many minutes ago
    def age_code(self, minutes):
        EmailVerification.objects.filter(user=self.user).update(sent_at=timezone.now() - timedelta(minutes=minutes))

    def blocked(self):
        return self.client.get("/api/listings/feed/").status_code == 403

    def test_code_is_emailed(self):
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["ada@example.com"])
        self.assertIn(self.code, mail.outbox[0].body)
        self.assertRegex(self.code, r"^\d{6}$")

    def test_unverified_user_is_blocked(self):
        self.assertTrue(self.blocked())
        self.client.logout()
        self.client.login(username="newuser", password=PW)
        self.assertTrue(self.blocked())

    def test_correct_code_activates_account(self):
        response = self.post("signup/verify", {"code": self.code})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["user"]["email_verified"])
        self.assertFalse(self.blocked())

    def test_wrong_code_is_rejected(self):
        response = self.post("signup/verify", {"code": self.wrong})
        self.assertEqual(response.status_code, 400)
        self.assertIn("That code is not correct", response.json()["errors"]["code"][0])
        self.assertTrue(self.blocked())

    def test_too_many_wrong_codes_locks_code(self):
        for _ in range(5):
            response = self.post("signup/verify", {"code": self.wrong})
        self.assertIn("Too many wrong codes", response.json()["errors"]["code"][0])
        response = self.post("signup/verify", {"code": self.code})
        self.assertIn("Too many wrong codes", response.json()["errors"]["code"][0])
        self.assertTrue(self.blocked())

    def test_verify_needs_login(self):
        self.client.logout()
        self.assertEqual(self.post("signup/verify", {"code": self.code}).status_code, 401)
        self.assertEqual(self.post("signup/resend", {}).status_code, 401)

    def test_resend_code(self):
        old_code = self.code
        self.age_code(2)
        response = self.post("signup/resend", {})
        self.assertEqual(response.json()["detail"], "We emailed you a new code.")
        self.assertEqual(len(mail.outbox), 2)
        new_code = EmailVerification.objects.get(user=self.user).code
        self.assertIn(new_code, mail.outbox[1].body)
        if new_code != old_code:
            self.assertEqual(self.post("signup/verify", {"code": old_code}).status_code, 400)
        self.assertEqual(self.post("signup/verify", {"code": new_code}).status_code, 200)

    def test_resend_has_cooldown(self):
        response = self.post("signup/resend", {})
        self.assertEqual(response.status_code, 429)
        self.assertIn("Wait a minute", response.json()["detail"])
        self.assertEqual(len(mail.outbox), 1)
        # the code they already have still works
        self.assertEqual(EmailVerification.objects.get(user=self.user).code, self.code)

    def test_expired_code_is_rejected(self):
        self.age_code(11)
        response = self.post("signup/verify", {"code": self.code})
        self.assertIn("That code has expired", response.json()["errors"]["code"][0])
        self.assertTrue(self.blocked())
        self.post("signup/resend", {})
        new_code = EmailVerification.objects.get(user=self.user).code
        self.assertEqual(self.post("signup/verify", {"code": new_code}).status_code, 200)


class UniqueEmailDatabaseTests(TestCase):

    # the database itself refuses a second account with the same email (any capitals)
    def test_database_rejects_duplicate_email(self):
        User.objects.create_user(username="a", password="pw", email="ada@example.com")
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.create_user(username="b", password="pw", email="ADA@example.com")

    # old accounts with no email don't clash with each other
    def test_blank_emails_are_allowed(self):
        User.objects.create_user(username="a", password="pw")
        User.objects.create_user(username="b", password="pw")
        self.assertEqual(User.objects.filter(email="").count(), 2)

    # if two sign-ups race past the form check, the second gets the normal error, not a crash
    def test_race_shows_form_error(self):
        User.objects.create_user(username="other", password="pw", email="ada@example.com")
        User.objects.create_user(username="newuser", password=PW)
        self.client.login(username="newuser", password=PW)
        with patch("accounts.forms.ProfileForm.clean_email", lambda form: form.cleaned_data["email"]):
            response = self.client.post(
                "/api/auth/signup/profile",
                {"first_name": "Ada", "last_name": "Lovelace", "email": "ada@example.com"},
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["errors"]["email"], ["An account with this email already exists."])


# PR #77 review: two requests at the same moment can't get around the limits.
# Needs real row locks, so it only runs on PostgreSQL (what CI and prod use).
@unittest.skipUnless(connection.vendor == "postgresql", "row locks need PostgreSQL")
class ConcurrentCodeRequestTests(TransactionTestCase):

    def setUp(self):
        self.user = User.objects.create_user(username="newuser", password=PW, first_name="A", last_name="L", email="a@example.com")
        EmailVerification.objects.create(user=self.user, code="123456", sent_at=timezone.now() - timedelta(minutes=2))

    # sends the same request from many "tabs" at once and returns the status codes
    def burst(self, path, data, count=10):
        start = threading.Barrier(count)
        results = []

        def one():
            client = Client()
            client.force_login(self.user)
            start.wait()
            try:
                results.append(client.post(f"/api/auth/{path}", data, content_type="application/json").status_code)
            finally:
                connection.close()

        threads = [threading.Thread(target=one) for _ in range(count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return results

    def test_parallel_wrong_codes_are_all_counted(self):
        self.burst("signup/verify", {"code": "000000"})
        self.assertEqual(EmailVerification.objects.get(user=self.user).attempts, 5)

    def test_parallel_resends_send_one_email(self):
        results = self.burst("signup/resend", {})
        self.assertEqual(results.count(200), 1)
        self.assertEqual(len(mail.outbox), 1)


class DuplicateEmailMigrationTests(TestCase):
    """PR #77 review: migration 0003 can't fail on emails that differ only by capitals."""

    def test_duplicates_are_cleared_before_index(self):
        migration = importlib.import_module("accounts.migrations.0003_unique_user_email")
        with connection.cursor() as cursor:
            cursor.execute("DROP INDEX accounts_user_email_ci_uniq")
        first = User.objects.create_user(username="first", password="pw", email="ada@example.com")
        second = User.objects.create_user(username="second", password="pw", email="ADA@example.com")

        migration.clear_duplicate_emails(apps, None)

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.email, "ada@example.com")
        self.assertEqual(second.email, "")
        # the second account has to pick and verify a new email
        self.assertEqual(EmailVerification.objects.get(user=second).code, "")
        self.assertFalse(EmailVerification.objects.filter(user=first).exists())
        # and now the index can be created
        with connection.cursor() as cursor:
            cursor.execute("CREATE UNIQUE INDEX accounts_user_email_ci_uniq ON auth_user (LOWER(email)) WHERE email <> ''")


class UsernameAndRealNameTests(TestCase):
    """US1.4: a username separate from the real name, both saved, and people can find you by name."""

    def post(self, path, data):
        return self.client.post(f"/api/auth/{path}", data, content_type="application/json")

    def sign_up(self, username, first, last, email):
        self.post("signup", {"username": username, "password1": PW, "password2": PW})
        self.post("signup/profile", {"first_name": first, "last_name": last, "email": email})
        code = EmailVerification.objects.get(user__username=username).code
        return self.post("signup/verify", {"code": code}).json()["user"]

    def search(self, q):
        return self.client.get("/api/people/", {"q": q})

    def test_username_and_real_name_are_both_saved(self):
        user = self.sign_up("trailblazer", "Ada", "Lovelace", "ada@example.com")
        self.assertEqual(user["username"], "trailblazer")
        self.assertEqual((user["first_name"], user["last_name"]), ("Ada", "Lovelace"))
        # logging in uses the username, not the real name
        self.post("logout", {})
        self.assertEqual(self.post("login", {"username": "trailblazer", "password": PW}).status_code, 200)

    def test_username_is_unique_ignoring_capitals(self):
        User.objects.create_user(username="Trailblazer", password=PW)
        response = self.post("signup", {"username": "trailblazer", "password1": PW, "password2": PW})
        self.assertEqual(response.status_code, 400)
        self.assertIn("already exists", response.json()["errors"]["username"][0])

    def test_two_people_can_share_a_real_name(self):
        self.sign_up("ada1", "Ada", "Lovelace", "ada1@example.com")
        self.post("logout", {})
        self.sign_up("ada2", "Ada", "Lovelace", "ada2@example.com")
        names = [p["username"] for p in self.search("Ada Lovelace").json()["people"]]
        self.assertEqual(sorted(names), ["ada1", "ada2"])

    def test_find_people_by_real_name(self):
        User.objects.create_user(username="trailblazer", password=PW, first_name="Ada", last_name="Lovelace", email="ada@example.com")
        User.objects.create_user(username="grace", password=PW, first_name="Grace", last_name="Hopper", email="g@example.com")
        self.sign_up("me", "Dom", "I", "me@example.com")
        for q in ("ada", "LOVELACE", "ada love", "trailblazer"):
            people = self.search(q).json()["people"]
            self.assertEqual(people, [{"username": "trailblazer", "first_name": "Ada", "last_name": "Lovelace"}], q)
        # no email in the results, and short or no-match searches return nothing
        self.assertNotIn("email", str(self.search("grace").json()))
        self.assertEqual(self.search("a").json()["people"], [])
        self.assertEqual(self.search("ada hopper").json()["people"], [])
        # very long searches are cut down instead of building a huge query
        self.assertEqual(self.search("ada " * 500).status_code, 200)

    def test_unfinished_accounts_are_hidden(self):
        User.objects.create_user(username="half", password=PW, first_name="Half", last_name="Done")
        EmailVerification.objects.create(user=User.objects.get(username="half"), code="123456")
        self.sign_up("me", "Dom", "I", "me@example.com")
        self.assertEqual(self.search("half").json()["people"], [])

    def test_search_needs_finished_login(self):
        self.assertEqual(self.search("ada").status_code, 401)
        self.post("signup", {"username": "new", "password1": PW, "password2": PW})
        self.assertEqual(self.search("ada").status_code, 403)


class AccountUpdateTests(TestCase):
    """A finished account can view and edit its profile; a new email must be verified again."""

    def post(self, data):
        return self.client.post("/api/auth/account", data, content_type="application/json")

    def setUp(self):
        self.user = User.objects.create_user(
            username="acct", password=PW, first_name="Ada", last_name="L", email="ada@example.com"
        )
        self.client.login(username="acct", password=PW)  # no EmailVerification row = verified

    def test_needs_login(self):
        self.client.logout()
        self.assertEqual(self.post({}).status_code, 401)

    def test_name_change_saves_without_new_code(self):
        response = self.post({"first_name": "Ada", "last_name": "Lovelace", "email": "ada@example.com"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(User.objects.get(username="acct").last_name, "Lovelace")
        self.assertTrue(response.json()["user"]["email_verified"])
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(EMAIL_VERIFICATION=True)
    def test_new_email_is_saved_and_needs_a_code(self):
        response = self.post({"first_name": "Ada", "last_name": "L", "email": "new@example.com"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["user"]["email_verified"])
        self.assertEqual(User.objects.get(username="acct").email, "new@example.com")
        self.assertEqual(mail.outbox[-1].to, ["new@example.com"])
        code = EmailVerification.objects.get(user=self.user).code
        self.assertEqual(self.client.post("/api/auth/signup/verify", {"code": code}, content_type="application/json").status_code, 200)
        self.assertTrue(self.client.get("/api/auth/me").json()["user"]["email_verified"])

    @override_settings(EMAIL_VERIFICATION=False)
    def test_new_email_without_email_server_is_just_saved(self):
        response = self.post({"first_name": "Ada", "last_name": "L", "email": "new@example.com"})
        self.assertTrue(response.json()["user"]["email_verified"])
        self.assertFalse(EmailVerification.objects.filter(user=self.user).exists())

    def test_duplicate_email_is_refused(self):
        User.objects.create_user(username="other", password=PW, email="taken@example.com")
        response = self.post({"first_name": "Ada", "last_name": "L", "email": "TAKEN@example.com"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("already exists", response.json()["errors"]["email"][0])
        self.assertEqual(User.objects.get(username="acct").email, "ada@example.com")

    def test_blank_email_and_names_are_refused(self):
        response = self.post({"first_name": "", "last_name": "", "email": ""})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(User.objects.get(username="acct").email, "ada@example.com")

    @override_settings(EMAIL_VERIFICATION=True)
    def test_second_email_change_within_a_minute_is_refused(self):
        self.post({"first_name": "Ada", "last_name": "L", "email": "one@example.com"})
        response = self.post({"first_name": "Ada", "last_name": "L", "email": "two@example.com"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Wait a minute", response.json()["errors"]["email"][0])
        self.assertEqual(User.objects.get(username="acct").email, "one@example.com")
