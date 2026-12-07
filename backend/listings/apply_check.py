"""Check whether a job's Apply link works, so the app can show a broken-link page instead of
sending someone to a dead page.

The server fetches these URLs, and they come from a third-party feed, so internal addresses
(localhost, private networks, cloud metadata) are refused BEFORE any connection is made, on
every redirect hop. The name is resolved ONCE; every address must be public and the connection
is then pinned to that address (the hostname is kept for TLS and the Host header), so DNS
rebinding between "check" and "connect" is not possible.
"""
import http.client
import ipaddress
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from urllib.parse import urljoin, urlsplit

MAX_REDIRECTS = 4
MAX_URL_LENGTH = 2048
TIMEOUT_SECONDS = 5
TOTAL_DEADLINE_SECONDS = 10  # whole check, redirects included
DNS_TIMEOUT_SECONDS = 3
CACHE_SECONDS = 300
CACHE_MAX = 512
USER_AGENT = "Pathfinder/1.0 (CS4300 student project; apply-link check)"

# getaddrinfo cannot be given a timeout, so it runs in a small worker pool and we stop waiting
# after DNS_TIMEOUT_SECONDS. A stuck lookup keeps its worker, but only 4 can ever be stuck, so
# outbound work stays bounded. Admission is bounded too: a slot is taken before a lookup is queued
# and given back when it finishes, so a stuck pool turns new checks away instead of queueing them
# ("ok" is the answer then, since we can't tell the link is bad).
_DNS_SLOTS = 4
_dns_pool = ThreadPoolExecutor(max_workers=_DNS_SLOTS, thread_name_prefix="apply-dns")
_dns_slots = threading.BoundedSemaphore(_DNS_SLOTS)
# Results per URL are cached briefly so repeated clicks cost nothing. ponytail: process-local
# dict; use django's cache framework if the app ever runs several workers and it matters.
_cache = {}
_BAD_CHARS = re.compile(r"[\x00-\x20\x7f-\x9f\\]")  # control chars, whitespace, backslash


def _is_global(address):
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6:
        embedded = ip.ipv4_mapped or ip.sixtofour  # ::ffff:127.0.0.1, 2002:7f00:1::
        if embedded:
            ip = embedded
    return ip.is_global


def _resolve_public(host, port):
    """Resolve once. Returns the IP to connect to if EVERY address is public, None if the
    name doesn't resolve, False if any address is internal. Raises TimeoutError if DNS hangs.
    getaddrinfo also normalises decimal/octal/hex IPv4 literals (2130706433, 0177.1, 0x7f.1)."""
    if not _dns_slots.acquire(blocking=False):
        raise TimeoutError("dns busy")
    try:
        future = _dns_pool.submit(socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM)
    except BaseException:
        _dns_slots.release()
        raise
    future.add_done_callback(lambda _f: _dns_slots.release())
    try:
        infos = future.result(timeout=DNS_TIMEOUT_SECONDS)
    except FutureTimeout:
        raise TimeoutError("dns") from None
    except (socket.gaierror, UnicodeError, ValueError):
        return None
    addresses = [info[4][0] for info in infos]
    if not addresses:
        return None
    try:
        if not all(_is_global(a) for a in addresses):
            return False
    except ValueError:
        return False
    # prefer IPv4: App Service often has no IPv6 route out, and a dual-stack site that lists its
    # IPv6 address first would otherwise look broken
    addresses.sort(key=lambda a: ":" in a)
    return addresses[0]


def _parse(url):
    """(scheme, host, port) for a safe-looking web URL, else None. Never raises."""
    if not isinstance(url, str) or len(url) > MAX_URL_LENGTH or _BAD_CHARS.search(url):
        return None
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port  # port raises ValueError if bad
        if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc:
            return None  # no host, or embedded credentials like http://a@127.0.0.1/
        if "%" in host:
            return None  # IPv6 zone ids
        host.encode("idna")  # UnicodeError for bad labels
    except (ValueError, UnicodeError):
        return None
    return parts.scheme, host, port or (443 if parts.scheme == "https" else 80)


class _Pinned:
    """Mixin: connect to a pre-validated IP; self.host stays the name for SNI/cert and Host."""
    pinned_ip = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # http.client sets this as an instance attribute, so a class-level override is ignored
        self._create_connection = self._connect_pinned

    def _connect_pinned(self, address, timeout=None, source_address=None):
        return socket.create_connection((self.pinned_ip, address[1]), timeout, source_address)


class _PinnedHTTP(_Pinned, http.client.HTTPConnection):
    pass


class _PinnedHTTPS(_Pinned, http.client.HTTPSConnection):
    pass


def _abort(connection):
    """Watchdog: shutting the socket down wakes a blocked read, which a trickling server would
    otherwise keep going forever (socket timeouts only fire on silence)."""
    try:
        if connection.sock:
            connection.sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _fetch_status(url, ip, remaining):
    """HEAD the URL at the given (already validated) IP without following redirects, giving up
    after `remaining` seconds in total. Returns (status code, Location header)."""
    parts = urlsplit(url)
    scheme, host, port = _parse(url)
    connection = (_PinnedHTTPS if scheme == "https" else _PinnedHTTP)(host, port, timeout=min(TIMEOUT_SECONDS, remaining))
    connection.pinned_ip = ip
    watchdog = threading.Timer(remaining, _abort, (connection,))
    watchdog.daemon = True
    watchdog.start()
    try:
        target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        connection.request("HEAD", target, headers={"User-Agent": USER_AGENT})
        response = connection.getresponse()
        return response.status, response.getheader("Location")
    finally:
        watchdog.cancel()
        connection.close()


def _check(url):
    deadline = time.monotonic() + TOTAL_DEADLINE_SECONDS
    for _ in range(MAX_REDIRECTS):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "ok"  # too slow to judge
        parsed = _parse(url)
        if not parsed:
            return "broken"
        try:
            ip = _resolve_public(parsed[1], parsed[2])
            if not ip:  # None = doesn't resolve, False = internal address
                return "broken"
            status, location = _fetch_status(url, ip, deadline - time.monotonic())
        except TimeoutError:
            return "ok"
        except (OSError, http.client.HTTPException, ValueError, UnicodeError):
            return "broken"  # refused, TLS failure, malformed reply, ...
        if status in (404, 410):
            return "broken"
        if status in (301, 302, 303, 307, 308) and location:
            if len(location) > MAX_URL_LENGTH:
                return "broken"
            try:
                url = urljoin(url, location)
            except ValueError:
                return "broken"
            continue
        return "ok"
    return "broken"  # too many redirects


def check_apply_url(url):
    """Return "missing" (no usable link), "broken" (dead or unsafe), or "ok".

    Only a clear failure counts as broken: 404/410, a name that doesn't resolve, a refused
    connection, a redirect loop, a malformed URL, or an address we won't contact. Sites that
    block bots (403, 405, 429, 999), have server errors, or are slow are reported "ok", because
    we can't tell that the link is bad and a person can still open it.
    """
    if not isinstance(url, str) or not url[:8].lower().startswith(("http://", "https://")):
        return "missing"
    now = time.monotonic()
    hit = _cache.get(url)
    if hit and hit[0] > now:
        return hit[1]
    result = _check(url)
    if len(_cache) >= CACHE_MAX:
        _cache.clear()
    _cache[url] = (now + CACHE_SECONDS, result)
    return result
