"""Bound per-person unsafe request bursts without storing user content or credentials."""

from collections import deque
from time import monotonic

from fastapi import Request
from suite_auth import CurrentUser
from suite_common import SuiteError


async def rate_limit(request: Request, user: CurrentUser):
    """Sixty unsafe calls per minute; preview is read-only and uses its own bounded bucket."""
    if request.method not in {"POST", "PATCH", "PUT", "DELETE"}:
        return
    now = monotonic()
    buckets = request.app.state.rate_buckets
    for key in list(buckets):
        if not buckets[key] or buckets[key][-1] <= now - 60:
            del buckets[key]
    key = (user.sub, "preview" if request.url.path == "/api/v1/preview" else "mutate")
    bucket = buckets.setdefault(key, deque())
    while bucket and bucket[0] <= now - 60:
        bucket.popleft()
    if len(bucket) >= 60:
        raise SuiteError("rate_limited", status=429, headers={"Retry-After": "60"})
    bucket.append(now)
