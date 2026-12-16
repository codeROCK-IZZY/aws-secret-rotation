"""Secrets Manager rotation for a PostgreSQL login, in the two shapes AWS supports.

Secrets Manager calls this function four times per rotation, once per step, with the same
ClientRequestToken (the new version id). Any step can fail and be retried, so each one checks
what is already done before acting:

    createSecret  generate a password and store it as the AWSPENDING version
    setSecret     make the database accept it
    testSecret    log in with it
    finishSecret  move the AWSCURRENT label to it

Strategy "single-user": the app's own login gets the new password in setSecret. From that
moment the old password is wrong, but every app instance holding a cached copy still has
it until it refreshes. And if the rotation dies between setSecret and finishSecret, the
database has the new password while AWSCURRENT still hands out the old one, to everyone.

Strategy "alternating-users": two logins with the same privileges, `app` and `app_clone`.
Each rotation changes the password of the login that is *not* current and then makes it
current. The previous login keeps working until the following rotation, so cached copies stay
valid, and a rotation that dies halfway has changed a login nobody is using yet. This is what
AWS's "multi-user" rotation template does, written out here so it can be tested.

The secret's value is JSON: {"engine": "postgres", "host", "port", "dbname", "username",
"password", "strategy", "masterarn"?}. With alternating users, creating the clone the first time
needs the master secret named by `masterarn`.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import psycopg
from psycopg import sql

log = logging.getLogger()
log.setLevel(logging.INFO)

CLONE_SUFFIX = "_clone"
STEPS = ("createSecret", "setSecret", "testSecret", "finishSecret")


def _client() -> Any:
    import boto3

    make: Any = boto3.client
    return make("secretsmanager", endpoint_url=os.environ.get("SECRETS_MANAGER_ENDPOINT"))


def _value(sm: Any, arn: str, stage: str, version: str | None = None) -> dict[str, Any]:
    kw: dict[str, Any] = {"SecretId": arn, "VersionStage": stage}
    if version:
        kw["VersionId"] = version
    return dict(json.loads(sm.get_secret_value(**kw)["SecretString"]))


def _connect(s: dict[str, Any], timeout: int = 5) -> psycopg.Connection[Any]:
    return psycopg.connect(host=s["host"], port=int(s.get("port", 5432)), dbname=s["dbname"], user=s["username"], password=s["password"], connect_timeout=timeout, autocommit=True)


def _other_user(username: str) -> str:
    return username[: -len(CLONE_SUFFIX)] if username.endswith(CLONE_SUFFIX) else username + CLONE_SUFFIX


def handler(event: dict[str, Any], context: Any, sm: Any | None = None) -> None:
    arn, token, step = event["SecretId"], event["ClientRequestToken"], event["Step"]
    sm = sm or _client()
    meta = sm.describe_secret(SecretId=arn)
    if not meta.get("RotationEnabled", True):
        raise ValueError(f"rotation is not enabled for {arn}")
    stages = meta["VersionIdsToStages"]
    if token not in stages:
        raise ValueError(f"version {token} is not a version of {arn}")
    if "AWSCURRENT" in stages[token]:
        log.info("version %s is already current; nothing to do", token)
        return
    if "AWSPENDING" not in stages[token]:
        raise ValueError(f"version {token} is not AWSPENDING")
    {"createSecret": create_secret, "setSecret": set_secret, "testSecret": test_secret, "finishSecret": finish_secret}[step](sm, arn, token)


def create_secret(sm: Any, arn: str, token: str) -> None:
    current = _value(sm, arn, "AWSCURRENT")
    try:
        _value(sm, arn, "AWSPENDING", token)
        log.info("createSecret: pending version already exists")
        return
    except sm.exceptions.ResourceNotFoundException:
        pass
    pending = dict(current)
    if current.get("strategy", "single-user") == "alternating-users":
        pending["username"] = _other_user(current["username"])
    pending["password"] = sm.get_random_password(PasswordLength=32, ExcludeCharacters="/@\"'\\:")["RandomPassword"]
    sm.put_secret_value(SecretId=arn, ClientRequestToken=token, SecretString=json.dumps(pending), VersionStages=["AWSPENDING"])


def set_secret(sm: Any, arn: str, token: str) -> None:
    pending = _value(sm, arn, "AWSPENDING", token)
    try:
        with _connect(pending):
            log.info("setSecret: the pending password already works")
            return
    except psycopg.OperationalError:
        pass
    current = _value(sm, arn, "AWSCURRENT")
    if pending.get("strategy", "single-user") == "alternating-users":
        # Changing another role's password needs rights the app login shouldn't have: use the
        # master secret, and create the clone with the same memberships the first time.
        admin = _value(sm, current["masterarn"], "AWSCURRENT")
        admin = {**admin, "dbname": current["dbname"], "host": current.get("host", admin.get("host")), "port": current.get("port", admin.get("port"))}
        with _connect(admin) as conn:
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (pending["username"],)).fetchone()
            if not exists:
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(pending["username"])))
                conn.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(_base(current["username"]) + "_rw"), sql.Identifier(pending["username"])))
            conn.execute(sql.SQL("ALTER ROLE {} WITH PASSWORD {}").format(sql.Identifier(pending["username"]), sql.Literal(pending["password"])))
        return
    # Single user: the app's login changes its own password.
    with _connect(current) as conn:
        conn.execute(sql.SQL("ALTER ROLE {} WITH PASSWORD {}").format(sql.Identifier(pending["username"]), sql.Literal(pending["password"])))


def _base(username: str) -> str:
    return username[: -len(CLONE_SUFFIX)] if username.endswith(CLONE_SUFFIX) else username


def test_secret(sm: Any, arn: str, token: str) -> None:
    pending = _value(sm, arn, "AWSPENDING", token)
    with _connect(pending) as conn:
        conn.execute("SELECT 1")


def finish_secret(sm: Any, arn: str, token: str) -> None:
    stages = sm.describe_secret(SecretId=arn)["VersionIdsToStages"]
    current = next((v for v, s in stages.items() if "AWSCURRENT" in s), None)
    if current == token:
        return
    sm.update_secret_version_stage(SecretId=arn, VersionStage="AWSCURRENT", MoveToVersionId=token, RemoveFromVersionId=current)
