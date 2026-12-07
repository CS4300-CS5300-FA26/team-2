# Steps for changing your email on the Account page (US1.3).
from behave import given, when, then

from django.contrib.auth.models import User
from django.core import mail

from accounts.models import EmailVerification


# GIVEN: a user who finished sign-up (no unused email code means "confirmed")
@given("I am logged in with a finished profile")
def step_finished_profile(context):
    context.user = User.objects.create_user(
        username="accountuser", password="testpass123",
        first_name="Test", last_name="User", email="old@example.com",
    )
    context.test.client.force_login(context.user)


@given('another account uses "{email}"')
def step_other_account(context, email):
    User.objects.create_user(username="otheruser", password="testpass123", email=email)


# WHEN: I save a new email on the Account page
@when('I change my email to "{email}"')
def step_change_email(context, email):
    context.response = context.test.client.post(
        "/api/auth/account",
        {"first_name": "Test", "last_name": "User", "email": email},
        content_type="application/json",
    )


# THEN
@then('my email is now "{email}" but not yet confirmed')
def step_unconfirmed(context, email):
    context.user.refresh_from_db()
    context.test.assertEqual(context.user.email, email)
    context.test.assertTrue(EmailVerification.objects.filter(user=context.user).exists())


@then('a confirmation code is emailed to "{email}"')
def step_code_emailed(context, email):
    context.test.assertEqual(mail.outbox[-1].to, [email])


@then("my email stays as it was")
def step_email_unchanged(context):
    context.user.refresh_from_db()
    context.test.assertEqual(context.user.email, "old@example.com")
    context.test.assertEqual(context.response.status_code, 400)
