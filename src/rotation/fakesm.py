"""An in-memory Secrets Manager with the API's version-staging rules, for tests and the
simulation.

It implements only what rotation uses, with the behaviour the real service has: versions
carry staging labels; `rotate()` stages a new, empty AWSPENDING version and then calls the
rotation function once per step, the way Secrets Manager does; `crash_after` stops a rotation
between two steps, as a Lambda timeout or a network error would.
"""

from __future__ import annotations

import secrets
import string
import uuid
from collections.abc import Callable
from typing import Any


class ResourceNotFoundError(Exception):
    pass


class _Exceptions:
    ResourceNotFoundException = ResourceNotFoundError


class FakeSecretsManager:
    exceptions = _Exceptions

    def __init__(self) -> None:
        self.secrets: dict[str, dict[str, Any]] = {}
        self.calls: list[str] = []

    def create_secret(self, name: str, value: str) -> str:
        arn = f"arn:aws:secretsmanager:eu-west-1:111122223333:secret:{name}-AbCdEf"
        v = str(uuid.uuid4())
        self.secrets[arn] = {"versions": {v: {"value": value, "stages": {"AWSCURRENT"}}}}
        return arn

    def describe_secret(self, SecretId: str) -> dict[str, Any]:
        s = self.secrets[SecretId]
        return {"ARN": SecretId, "RotationEnabled": True, "VersionIdsToStages": {k: sorted(v["stages"]) for k, v in s["versions"].items() if v["stages"]}}

    def get_secret_value(self, SecretId: str, VersionStage: str = "AWSCURRENT", VersionId: str | None = None) -> dict[str, Any]:
        self.calls.append("get")
        for vid, v in self.secrets[SecretId]["versions"].items():
            if (VersionId is None or vid == VersionId) and VersionStage in v["stages"] and v["value"] is not None:
                return {"SecretString": v["value"], "VersionId": vid}
        raise ResourceNotFoundError(f"{SecretId} {VersionStage} {VersionId}")

    def put_secret_value(self, SecretId: str, ClientRequestToken: str, SecretString: str, VersionStages: list[str]) -> None:
        versions = self.secrets[SecretId]["versions"]
        for stage in VersionStages:
            for v in versions.values():
                v["stages"].discard(stage)
        versions.setdefault(ClientRequestToken, {"value": None, "stages": set()})
        versions[ClientRequestToken]["value"] = SecretString
        versions[ClientRequestToken]["stages"] |= set(VersionStages)

    def update_secret_version_stage(self, SecretId: str, VersionStage: str, MoveToVersionId: str, RemoveFromVersionId: str | None = None) -> None:
        versions = self.secrets[SecretId]["versions"]
        if VersionStage == "AWSCURRENT":
            for v in versions.values():
                v["stages"].discard("AWSPREVIOUS")
        if RemoveFromVersionId:
            versions[RemoveFromVersionId]["stages"].discard(VersionStage)
            if VersionStage == "AWSCURRENT":
                versions[RemoveFromVersionId]["stages"].add("AWSPREVIOUS")
        versions[MoveToVersionId]["stages"].add(VersionStage)
        versions[MoveToVersionId]["stages"].discard("AWSPENDING")

    def get_random_password(self, PasswordLength: int = 32, ExcludeCharacters: str = "") -> dict[str, str]:
        alphabet = [c for c in string.ascii_letters + string.digits + "!#$%^&*()-_=+" if c not in ExcludeCharacters]
        return {"RandomPassword": "".join(secrets.choice(alphabet) for _ in range(PasswordLength))}

    def rotate(self, arn: str, fn: Callable[..., None], crash_after: str | None = None, token: str | None = None) -> str:
        """Run a rotation like the service does. Returns the version token; pass it back to resume."""
        token = token or str(uuid.uuid4())
        versions = self.secrets[arn]["versions"]
        if token not in versions:
            for v in versions.values():
                v["stages"].discard("AWSPENDING")
            versions[token] = {"value": None, "stages": {"AWSPENDING"}}
        for step in ("createSecret", "setSecret", "testSecret", "finishSecret"):
            fn({"SecretId": arn, "ClientRequestToken": token, "Step": step}, None, sm=self)
            if step == crash_after:
                break
        return token
