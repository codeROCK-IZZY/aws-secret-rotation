"""The rotation steps' bookkeeping (no database) and the simulation's invariants."""

from __future__ import annotations

import json

import numpy as np
import pytest

from rotation import lambda_handler
from rotation.fakesm import FakeSecretsManager
from rotation.simulate import CONFIGS, Fleet, one_rotation


def test_create_secret_is_idempotent_and_alternates_the_user(monkeypatch: pytest.MonkeyPatch) -> None:
    sm = FakeSecretsManager()
    arn = sm.create_secret("app", json.dumps({"username": "app", "password": "p0", "strategy": "alternating-users", "host": "h", "dbname": "d"}))
    monkeypatch.setattr(lambda_handler, "set_secret", lambda *a: None)
    monkeypatch.setattr(lambda_handler, "test_secret", lambda *a: None)
    token = sm.rotate(arn, lambda_handler.handler, crash_after="createSecret")
    first = json.loads(sm.get_secret_value(SecretId=arn, VersionStage="AWSPENDING", VersionId=token)["SecretString"])
    sm.rotate(arn, lambda_handler.handler, crash_after="createSecret", token=token)  # retried
    again = json.loads(sm.get_secret_value(SecretId=arn, VersionStage="AWSPENDING", VersionId=token)["SecretString"])
    assert first == again
    assert first["username"] == "app_clone"
    sm.rotate(arn, lambda_handler.handler, token=token)
    stages = sm.describe_secret(SecretId=arn)["VersionIdsToStages"]
    assert stages[token] == ["AWSCURRENT"]
    assert sum("AWSPREVIOUS" in s for s in stages.values()) == 1


def test_handler_refuses_a_version_that_is_not_pending() -> None:
    sm = FakeSecretsManager()
    arn = sm.create_secret("app", json.dumps({"username": "app", "password": "p"}))
    with pytest.raises(ValueError, match="not a version"):
        lambda_handler.handler({"SecretId": arn, "ClientRequestToken": "nope", "Step": "createSecret"}, None, sm=sm)


@pytest.mark.parametrize("cfg", CONFIGS, ids=lambda c: c.name)
def test_alternating_users_never_fail_a_login(cfg) -> None:  # type: ignore[no-untyped-def]
    rng = np.random.default_rng(1)
    fails = sum(one_rotation(cfg, Fleet(crash_p=0.5), rng)[0] for _ in range(50))
    if cfg.alternating:
        assert fails == 0
    else:
        assert fails > 0
