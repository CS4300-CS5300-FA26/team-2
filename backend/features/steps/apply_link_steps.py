# Steps for the Apply button (US4.2). The link check is faked, so these never touch the internet.
from unittest.mock import patch

from behave import given, when, then

from django.contrib.auth.models import User

from listings.models import Listing


def _log_in(context):
    context.user = User.objects.create_user(
        username="applyuser", password="testpass123",
        first_name="Test", last_name="User", email="applyuser@example.com",
    )
    context.test.client.force_login(context.user)


# GIVEN: a job, and what the link check will say about its link
@given("a job whose apply link works")
def step_working(context):
    context.listing = Listing.objects.create(title="Data Analyst", company="Acme", apply_url="https://acme.example/jobs/1")
    context.link_check = "ok"


@given("a job whose apply link is dead")
def step_dead(context):
    context.listing = Listing.objects.create(title="Data Analyst", company="Acme", apply_url="https://acme.example/gone")
    context.link_check = "broken"


@given("a job with no apply link")
def step_none(context):
    context.listing = Listing.objects.create(title="Data Analyst", company="Acme", apply_url="")
    context.link_check = None  # never asked: there is no link to check


# WHEN: I press the Apply button (the app asks the server about the link)
@when("I press Apply on it")
def step_press_apply(context):
    _log_in(context)
    url = f"/api/listings/{context.listing.id}/apply/"
    if context.link_check is None:
        context.response = context.test.client.get(url)
    else:
        with patch("listings.api.check_apply_url", return_value=context.link_check):
            context.response = context.test.client.get(url)
    context.result = context.response.json()


# THEN
@then("I am sent on to the employer's page")
def step_sent_on(context):
    context.test.assertEqual(context.result["status"], "ok")
    context.test.assertEqual(context.result["url"], "https://acme.example/jobs/1")


@then("I am told the link is not working and shown which job it was")
def step_broken(context):
    context.test.assertEqual(context.result["status"], "broken")
    context.test.assertEqual((context.result["title"], context.result["company"]), ("Data Analyst", "Acme"))


@then("I am told there is no application link for that job")
def step_missing(context):
    context.test.assertEqual(context.result["status"], "missing")
    context.test.assertEqual(context.result["url"], "")
