import json
from io import BytesIO, StringIO
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from .models import Listing

FAKE_KEY = "unit-test-fake-key-123"
FULL = {"title": "Dev", "company_name": "Stripe", "job_handle": "stripe-dev-1", "url": "https://x.example/1"}
STRIPPED = {"title": "Dev", "locations": ["Denver, CO"]}


def reply(job, headers=None):
    response = MagicMock()
    response.status = 200
    response.headers = headers or {}
    response.read.return_value = json.dumps({"found": 1, "jobs": [job]}).encode()
    response.__enter__.return_value = response
    return response


def run():
    out = StringIO()
    try:
        call_command("check_jobdatalake", stdout=out)
    finally:
        text = out.getvalue()
    return text


@override_settings(JOBDATALAKE_API_KEY=FAKE_KEY)
class CheckJobDataLakeTests(TestCase):
    @patch("listings.management.commands.check_jobdatalake.urlopen")
    def test_full_response_is_ok_and_key_never_printed(self, mock_urlopen):
        mock_urlopen.return_value = reply(FULL, {"X-Credits-Remaining": "999"})
        text = run()
        self.assertIn("KEY OK", text)
        self.assertIn("X-Credits-Remaining: 999", text)
        self.assertNotIn(FAKE_KEY, text)
        self.assertEqual(mock_urlopen.call_count, 1)
        self.assertIn("per_page=1", mock_urlopen.call_args[0][0].full_url)

    @patch("listings.management.commands.check_jobdatalake.urlopen")
    def test_stripped_response_fails(self, mock_urlopen):
        mock_urlopen.return_value = reply(STRIPPED)
        with self.assertRaisesMessage(CommandError, "STRIPPED RESPONSE") as ctx:
            run()
        self.assertNotIn(FAKE_KEY, str(ctx.exception))

    @patch("listings.management.commands.check_jobdatalake.urlopen")
    def test_http_401_fails(self, mock_urlopen):
        mock_urlopen.side_effect = HTTPError("u", 401, "no", {}, BytesIO())
        with self.assertRaisesMessage(CommandError, "401"):
            run()

    @patch("listings.management.commands.check_jobdatalake.urlopen")
    def test_bad_key_shapes_send_nothing(self, mock_urlopen):
        for bad in ("", "@Microsoft.KeyVault(VaultName=v;SecretName=s)", "abc\n", '"abc"', "a b"):
            with override_settings(JOBDATALAKE_API_KEY=bad):
                with self.assertRaisesMessage(CommandError, "KEY BAD"):
                    run()
        mock_urlopen.assert_not_called()


@override_settings(JOBDATALAKE_API_KEY=FAKE_KEY)
class KeyShapeHintTests(TestCase):
    """JobDataLake keys look like jdl_...; a bad paste is the most likely reason for a stripped reply."""

    @patch("listings.management.commands.check_jobdatalake.urlopen")
    def test_key_without_the_jdl_prefix_warns_but_still_checks(self, mock_urlopen):
        mock_urlopen.return_value = reply(FULL, {"X-Credits-Remaining": "999"})
        text = run()  # FAKE_KEY has no jdl_ prefix
        self.assertIn("does not start with jdl_", text)
        self.assertEqual(mock_urlopen.call_count, 1)
        self.assertNotIn(FAKE_KEY, text)

    @patch("listings.management.commands.check_jobdatalake.urlopen")
    def test_real_looking_key_gets_no_warning(self, mock_urlopen):
        mock_urlopen.return_value = reply(FULL, {"X-Credits-Remaining": "999"})
        with override_settings(JOBDATALAKE_API_KEY="jdl_" + "a" * 40):
            text = run()
        self.assertNotIn("WARNING", text)

    @patch("listings.management.commands.check_jobdatalake.urlopen")
    def test_key_pasted_twice_is_called_out_without_printing_it(self, mock_urlopen):
        mock_urlopen.return_value = reply(STRIPPED)
        doubled = ("jdl_" + "b" * 48) * 2
        with override_settings(JOBDATALAKE_API_KEY=doubled):
            with self.assertRaises(CommandError) as ctx:
                run()
        self.assertIn("pasted twice", str(ctx.exception))
        self.assertNotIn("b" * 48, str(ctx.exception))

    @patch("listings.management.commands.check_jobdatalake.urlopen")
    def test_key_that_is_a_key_equals_value_paste_is_rejected(self, mock_urlopen):
        with override_settings(JOBDATALAKE_API_KEY="JOBDATALAKE_API_KEY=jdl_" + "c" * 40):
            with self.assertRaisesMessage(CommandError, "KEY BAD"):
                run()
        mock_urlopen.assert_not_called()

    @patch("listings.management.commands.check_jobdatalake.urlopen")
    def test_stripped_reply_without_credits_header_says_anonymous(self, mock_urlopen):
        mock_urlopen.return_value = reply(STRIPPED)  # no X-Credits-Remaining
        with self.assertRaises(CommandError) as ctx:
            run()
        self.assertIn("anonymous", str(ctx.exception).lower())

    @patch("listings.management.commands.check_jobdatalake.urlopen")
    def test_stripped_reply_with_credits_header_points_at_the_plan(self, mock_urlopen):
        mock_urlopen.return_value = reply(STRIPPED, {"X-Credits-Remaining": "998"})
        with self.assertRaises(CommandError) as ctx:
            run()
        self.assertIn("plan", str(ctx.exception).lower())
        self.assertNotIn("anonymous", str(ctx.exception).lower())


@override_settings(JOBDATALAKE_API_KEY=FAKE_KEY)
class ImportDryRunTests(TestCase):
    @patch("listings.jobdatalake.urlopen")
    def test_dry_run_saves_nothing(self, mock_urlopen):
        mock_urlopen.return_value = BytesIO(json.dumps({"jobs": [FULL]}).encode())
        out = StringIO()
        call_command("import_jobs", "--dry-run", stdout=out)
        self.assertIn("Dry run: fetched 1", out.getvalue())
        self.assertEqual(Listing.objects.count(), 0)
