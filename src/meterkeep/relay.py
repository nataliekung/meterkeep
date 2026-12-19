"""Relay detection: one egress network plus client serving many accounts around
the clock."""

from datetime import timedelta

HTTP_LIBRARIES = frozenset(
    (
        "python-requests",
        "httpx",
        "aiohttp",
        "curl",
        "node-fetch",
        "go-http-client",
    )
)

RELAY_WINDOW = timedelta(hours=24)
RELAY_MIN_ACCOUNTS = 5
RELAY_MIN_HOURS = 18


def prune(entries, now):
    cutoff = now - RELAY_WINDOW
    return [(ts, account_id) for ts, account_id in entries if ts > cutoff]


def is_relay(entries, ua_family_value, plan_of):
    """A pair is a relay when it served at least RELAY_MIN_ACCOUNTS accounts in
    at least RELAY_MIN_HOURS distinct clock hours of the last 24 hours, and
    either its client is an HTTP library or more than half its accounts are
    free. ``entries`` are pruned (ts, account_id) pairs; the current request may
    be included by the caller."""
    accounts = {account_id for _ts, account_id in entries}
    if len(accounts) < RELAY_MIN_ACCOUNTS:
        return False
    hours = {ts.replace(minute=0, second=0, microsecond=0) for ts, _account in entries}
    if len(hours) < RELAY_MIN_HOURS:
        return False
    if ua_family_value in HTTP_LIBRARIES:
        return True
    free = sum(1 for account_id in accounts if plan_of(account_id) == "free")
    return free * 2 > len(accounts)
