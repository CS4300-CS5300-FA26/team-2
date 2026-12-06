"""Tiny fixed-window counters on Django's cache, for the plain Django views (DRF views use
DRF throttles instead).

ponytail: the default cache is per-process (LocMem), so with N workers/instances the real limit
is up to N times higher. Point CACHES at a shared backend (Redis, DB cache) to make it exact.
"""
import hashlib

from django.core.cache import cache


def _key(scope, ident):
    return f"throttle:{scope}:{hashlib.sha256(str(ident).lower().encode()).hexdigest()}"


def is_limited(scope, ident, limit):
    return cache.get(_key(scope, ident), 0) >= limit


def hit(scope, ident, window):
    key = _key(scope, ident)
    cache.add(key, 0, window)  # starts the window only if there isn't one running
    try:
        cache.incr(key)
    except ValueError:  # expired between add and incr
        cache.set(key, 1, window)


def reset(scope, ident):
    cache.delete(_key(scope, ident))
