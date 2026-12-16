"""How an application should read a rotating database secret.

Fetching the secret on every connection costs a Secrets Manager call each time; caching it
forever means the app never learns about a rotation. The usual middle ground is a cache with
a TTL, which still leaves a window after each rotation where the cached password is wrong.

`CachedSecret` closes that window with one more rule: when a login fails with "password
authentication failed" (SQLSTATE 28P01), fetch the secret again immediately and retry once.
A failed login then costs one extra round trip instead of an outage until the TTL expires.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import psycopg

AUTH_FAILED = "28P01"


class CachedSecret:
    def __init__(self, fetch: Callable[[], dict[str, Any]], ttl_seconds: float = 3600, clock: Callable[[], float] = time.monotonic) -> None:
        self._fetch, self._ttl, self._clock = fetch, ttl_seconds, clock
        self._value: dict[str, Any] | None = None
        self._at = float("-inf")
        self.fetches = 0

    def get(self, force: bool = False) -> dict[str, Any]:
        if force or self._value is None or self._clock() - self._at >= self._ttl:
            self._value = self._fetch()
            self._at = self._clock()
            self.fetches += 1
        return self._value

    @staticmethod
    def from_secrets_manager(client: Any, secret_id: str, ttl_seconds: float = 3600) -> CachedSecret:
        return CachedSecret(lambda: dict(json.loads(client.get_secret_value(SecretId=secret_id)["SecretString"])), ttl_seconds)


def connect(secret: CachedSecret, refresh_on_auth_failure: bool = True, **kw: Any) -> psycopg.Connection[Any]:
    """Open a connection with the cached credentials, refreshing once if the password is stale."""
    for attempt in (0, 1):
        s = secret.get(force=attempt == 1)
        try:
            return psycopg.connect(host=s["host"], port=int(s.get("port", 5432)), dbname=s["dbname"], user=s["username"], password=s["password"], **kw)
        except psycopg.OperationalError as e:
            stale = getattr(e, "sqlstate", None) == AUTH_FAILED or "password authentication failed" in str(e)
            if attempt == 0 and refresh_on_auth_failure and stale:
                continue
            raise
    raise AssertionError("unreachable")
