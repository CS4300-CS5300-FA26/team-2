# Steps for the email alert emails (US5.2): one combined email, and only safe links in it.
from behave import given, when, then

from django.contrib.auth.models import User
from django.core import mail

from listings.models import Listing


# GIVEN: some jobs a "backend" alert will match
@given("there are {count:d} backend jobs")
def step_backend_jobs(context, count):
    for number in range(count):
        Listing.objects.create(title=f"Backend Engineer {number}", company="Acme")


@given('there is a backend job with the apply link "{link}"')
def step_job_with_link(context, link):
    Listing.objects.create(title="Backend Engineer", company="Acme", apply_url=link)


# WHEN: a logged-in user (with a finished profile and an email) makes an email alert
@when('I create an email alert for "{keywords}"')
def step_create_alert(context, keywords):
    context.user = User.objects.create_user(
        username="alertuser", password="testpass123",
        first_name="Test", last_name="User", email="alertuser@example.com",
    )
    context.test.client.force_login(context.user)
    context.test.client.post(
        "/api/alerts/",
        {"keywords": keywords, "notify_method": "email"},
        content_type="application/json",
    )


# THEN: exactly one email (the confirmation and all the matches together), not one per job
@then("I get exactly one email")
def step_one_email(context):
    context.test.assertEqual(len(mail.outbox), 1)
    context.test.assertEqual(mail.outbox[0].to, ["alertuser@example.com"])


@then("that email lists all {count:d} jobs")
def step_lists_all(context, count):
    body = mail.outbox[0].body
    for number in range(count):
        context.test.assertIn(f"Backend Engineer {number}", body)


@then("the email lists the job but has no link for it")
def step_no_link(context):
    message = mail.outbox[0]
    for text in (message.body, message.alternatives[0][0]):
        context.test.assertIn("Backend Engineer", text)
        context.test.assertNotIn("javascript:", text)
