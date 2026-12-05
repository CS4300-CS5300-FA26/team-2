"""Check whether a job's Apply link works, so the app can show a broken-link page instead of
sending someone to a dead page.

The server fetches these URLs, and they come from a third-party feed, so internal addresses
(localhost, private networks, cloud metadata) are refused BEFORE any connection is made, on
every redirect hop. Known limit: the name is resolved once here and again when the connection
opens, so a hostile DNS server could still swap the answer in between.
"""
import ipaddress
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_REDIRECTS = 4
TIMEOUT_SECONDS = 5
USER_AGENT = "Pathfinder/1.0 (CS4300 student project; apply-link check)"


class _NoRedirect(HTTPRedirectHandler):
    # we follow redirects ourselves so every hop gets the address check
    def redirect_request(self, *args, **kwargs):
        return None


_opener = build_opener(_NoRedirect)


def _is_public(host):
    """True if every address the name points to is a public one; None if it doesn't resolve."""
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        return None
    return all(ipaddress.ip_address(info[4][0]).is_global for info in infos)


def _fetch_status(url):
    """HEAD the URL without following redirects. Returns (status code, Location header)."""
    request = Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, response.headers.get("Location")
    except HTTPError as error:
        return error.code, error.headers.get("Location")


def check_apply_url(url):
    """Return "missing" (no usable link), "broken" (dead or unsafe), or "ok".

    Only a clear failure counts as broken: 404/410, a name that doesn't resolve, a refused
    connection, a redirect loop, or an address we won't contact. Sites that block bots (403,
    405, 429, 999), have server errors, or are slow are reported "ok", because we can't tell
    that the link is bad and a person can still open it.
    """
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return "missing"
    for _ in range(MAX_REDIRECTS):
        host = urlparse(url).hostname
        if not host or not _is_public(host):  # no host, doesn't resolve, or internal
            return "broken"
        try:
            status, location = _fetch_status(url)
        except TimeoutError:
            return "ok"
        except URLError as error:
            return "ok" if isinstance(error.reason, TimeoutError) else "broken"
        if status in (404, 410):
            return "broken"
        if status in (301, 302, 303, 307, 308) and location:
            url = urljoin(url, location)
            if not url.startswith(("http://", "https://")):
                return "broken"
            continue
        return "ok"
    return "broken"  # too many redirects
