# Diagnostic: python manage.py check_jobdatalake
# Makes ONE request (per_page=1, 1 credit) and says whether the key returns full job data.
# It never prints the key. Locally the key comes from backend/.env, on the server from app settings.

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from listings.jobdatalake import API_URL

IDENTITY_FIELDS = ("job_handle", "company_name", "domain_name", "url")


def key_problem(key):
    """Return a reason the key can't be right, or "" if its shape looks fine."""
    if not key:
        return "JOBDATALAKE_API_KEY is empty or not set."
    if key.startswith("@Microsoft.KeyVault"):
        return "the setting is an unresolved Key Vault reference, not a key (vault lookup failed)."
    if any(c.isspace() for c in key):
        return "the key contains whitespace or a newline (bad paste?)."
    if key[0] in "\"'" or key[-1] in "\"'":
        return "the key is wrapped in quote characters."
    if "=" in key:
        return "the key looks like a NAME=value paste (it should be only the key itself)."
    return ""


KEY_PREFIX = "jdl_"  # documented in JobDataLake's own examples (jdl_your_key_here)
LONGEST_PLAUSIBLE_KEY = 80


def key_warnings(key):
    """Non-fatal hints about a key's shape. Only counts and yes/no facts: never any key characters."""
    hints = []
    if not key.startswith(KEY_PREFIX):
        hints.append(f"the key does not start with {KEY_PREFIX} (documented JobDataLake keys do).")
    repeats = key.count(KEY_PREFIX)
    if repeats > 1:
        hints.append(f"{KEY_PREFIX} appears {repeats} times in the key: it may have been pasted twice.")
    if len(key) > LONGEST_PLAUSIBLE_KEY:
        hints.append(f"length {len(key)} is unusually long for a key.")
    return hints


class Command(BaseCommand):
    help = "Check the JobDataLake key with one request (1 credit). Never prints the key."

    def handle(self, *args, **options):
        key = settings.JOBDATALAKE_API_KEY or ""
        problem = key_problem(key)
        if problem:
            raise CommandError(f"KEY BAD: {problem}")
        # length only: no characters of the key are shown
        self.stdout.write(f"Key shape OK (length {len(key)}).")
        hints = key_warnings(key)
        for hint in hints:
            self.stdout.write(self.style.WARNING(f"WARNING: {hint}"))

        request = Request(
            API_URL + "?q=*&per_page=1&countries=US&job_function=eng",
            headers={"X-API-Key": key, "User-Agent": "Pathfinder/1.0 (CS4300 student project)"},
        )
        try:
            with urlopen(request, timeout=30) as response:
                status, headers, body = response.status, response.headers, response.read()
        except HTTPError as error:
            raise CommandError(f"HTTP {error.code}: the API rejected the request (401 = bad key, 402 = no credits).")
        except (URLError, TimeoutError) as error:
            raise CommandError(f"Could not reach JobDataLake: {error}")

        self.stdout.write(f"HTTP status: {status}")
        for name, value in headers.items():
            if any(word in name.lower() for word in ("credit", "ratelimit", "rate-limit", "quota", "retry-after")):
                self.stdout.write(f"  {name}: {value}")

        try:
            job = json.loads(body)["jobs"][0]
        except (ValueError, KeyError, IndexError, TypeError):
            raise CommandError("Reply was not the expected JSON with at least one job.")

        present = {field: bool(job.get(field)) for field in IDENTITY_FIELDS}
        for field, has in present.items():
            self.stdout.write(f"  {field}: {'present' if has else 'MISSING'}")

        if not present["job_handle"] or not present["company_name"]:
            # A valid key gets an X-Credits-Remaining header (their own client reads it) and a bad
            # key is normally a 401. A 200 without it means the request was treated as anonymous.
            has_credits = any(name.lower() == "x-credits-remaining" for name in headers.keys())
            if has_credits:
                why = ("the key IS recognised (credits are being counted) but the account still gets no company "
                       "or job IDs: check your JobDataLake plan, or ask them (mg@jobdatalake.com).")
            else:
                why = ("JobDataLake treated this request as an anonymous caller (no credits header, no 401): "
                       "the key is probably not the real one. Paste the key from your JobDataLake dashboard "
                       "again, or use another key.")
            extra = (" Hints: " + " ".join(hints)) if hints else ""
            raise CommandError(f"STRIPPED RESPONSE: {why}{extra}")
        self.stdout.write(self.style.SUCCESS("KEY OK: full fields. Next: python manage.py import_jobs --limit 20"))
