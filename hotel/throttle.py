"""Small fixed-window counters kept in Django's cache.

The default LocMemCache is per process. For several server processes, set CACHES to a shared
backend such as Redis or Memcached so the limits apply everywhere.
"""
from django.core.cache import cache


def count(key):
    return cache.get(key, 0)


def hit(key, window):
    """Add one to the counter. The window starts at the first hit and is not extended."""
    cache.add(key, 0, window)
    try:
        return cache.incr(key)
    except ValueError:  # expired between add and incr
        cache.set(key, 1, window)
        return 1


def client_ip(request):
    return request.META.get("REMOTE_ADDR", "unknown")
