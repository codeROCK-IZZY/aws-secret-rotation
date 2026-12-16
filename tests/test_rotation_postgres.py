"""Rotation against a real PostgreSQL (set PG_ADMIN_DSN; CI runs a service container)."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg import sql

from rotation import lambda_handler
from rotation.client import CachedSecret, connect
from rotation.fakesm import FakeSecretsManager

ADMIN = os.environ.get("PG_ADMIN_DSN", "postgresql://ledger:ledger@localhost:55432/ledger")


def admin() -> psycopg.Connection[Any]:
    return psycopg.connect(ADMIN, autocommit=True)


try:
    admin().close()
    HAVE_PG = True
except psycopg.OperationalError:
    HAVE_PG = False

pytestmark = pytest.mark.skipif(not HAVE_PG, reason="PostgreSQL not reachable")


@pytest.fixture
def setup() -> Iterator[dict[str, Any]]:
    base = f"rot_{uuid.uuid4().hex[:8]}"
    info = psycopg.conninfo.conninfo_to_dict(ADMIN)
    with admin() as c:
        c.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(base + "_rw")))
        c.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'initial-password' IN ROLE {}").format(sql.Identifier(base), sql.Identifier(base + "_rw")))
        c.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(str(info["dbname"])), sql.Identifier(base + "_rw")))
    sm = FakeSecretsManager()
    master = sm.create_secret(
        "master",
        json.dumps({"engine": "postgres", "username": info["user"], "password": info["password"], "host": info["host"], "port": info["port"], "dbname": info["dbname"]}),
    )
    common = {
        "engine": "postgres",
        "host": info["host"],
        "port": int(str(info["port"])),
        "dbname": info["dbname"],
        "username": base,
        "password": "initial-password",
        "masterarn": master,
    }
    yield {"sm": sm, "base": base, "common": common}
    drop_roles(base, str(info["dbname"]))


def drop_roles(base: str, dbname: str) -> None:
    with admin() as c:
        c.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM {}").format(sql.Identifier(dbname), sql.Identifier(base + "_rw")))
        for r in (base, base + "_clone", base + "_rw"):
            c.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(r)))


def can_login(s: dict[str, Any]) -> bool:
    try:
        psycopg.connect(host=s["host"], port=s["port"], dbname=s["dbname"], user=s["username"], password=s["password"], connect_timeout=5).close()
        return True
    except psycopg.OperationalError:
        return False


def current(sm: FakeSecretsManager, arn: str) -> dict[str, Any]:
    return dict(json.loads(sm.get_secret_value(SecretId=arn)["SecretString"]))


def test_single_user_rotation_invalidates_the_old_password(setup: dict[str, Any]) -> None:
    sm, common = setup["sm"], setup["common"]
    arn = sm.create_secret("app", json.dumps({**common, "strategy": "single-user"}))
    old = current(sm, arn)
    sm.rotate(arn, lambda_handler.handler)
    new = current(sm, arn)
    assert new["password"] != old["password"]
    assert can_login(new)
    assert not can_login(old)  # any instance still holding the old copy now fails


def test_alternating_users_keep_the_previous_login_working(setup: dict[str, Any]) -> None:
    sm, common, base = setup["sm"], setup["common"], setup["base"]
    arn = sm.create_secret("app", json.dumps({**common, "strategy": "alternating-users"}))
    old = current(sm, arn)
    sm.rotate(arn, lambda_handler.handler)
    first = current(sm, arn)
    assert first["username"] == base + "_clone"
    assert can_login(first)
    assert can_login(old)  # cached copies of the previous version still work
    sm.rotate(arn, lambda_handler.handler)
    second = current(sm, arn)
    assert second["username"] == base
    assert can_login(second)
    assert can_login(first)
    assert not can_login(old)  # two rotations ago: gone


@pytest.mark.parametrize(("strategy", "outage"), [("single-user", True), ("alternating-users", False)])
def test_a_rotation_that_dies_after_set_secret(setup: dict[str, Any], strategy: str, outage: bool) -> None:
    sm, common = setup["sm"], setup["common"]
    arn = sm.create_secret("app", json.dumps({**common, "strategy": strategy}))
    token = sm.rotate(arn, lambda_handler.handler, crash_after="setSecret")
    # Every instance that fetches the secret now gets AWSCURRENT, the old version.
    assert can_login(current(sm, arn)) is not outage
    # The retry repeats every step from the start; each one notices what is already done.
    sm.rotate(arn, lambda_handler.handler, token=token)
    assert can_login(current(sm, arn))


def test_client_refreshes_once_on_a_stale_password(setup: dict[str, Any]) -> None:
    sm, common = setup["sm"], setup["common"]
    arn = sm.create_secret("app", json.dumps({**common, "strategy": "single-user"}))
    cache = CachedSecret(lambda: current(sm, arn), ttl_seconds=3600)
    connect(cache, connect_timeout=5).close()
    sm.rotate(arn, lambda_handler.handler)
    with pytest.raises(psycopg.OperationalError):
        connect(cache, refresh_on_auth_failure=False, connect_timeout=5)
    connect(cache, connect_timeout=5).close()  # one refresh, then it works
    assert cache.fetches == 2
