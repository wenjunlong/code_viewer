from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

from .errors import AppError

SAFE_REF = re.compile(r"^[A-Z][A-Z0-9_]{1,100}$")


@dataclass(frozen=True, slots=True)
class DatabaseCredential:
    username: str
    password: str


def resolve_database_credential(reference: str) -> DatabaseCredential:
    if not SAFE_REF.fullmatch(reference):
        raise AppError(
            422,
            "invalid_credential_ref",
            "Credential reference must use uppercase letters, digits, and underscores",
        )
    raw = os.environ.get(f"A_SYSTEM_SECRET_{reference}")
    if raw is None:
        raise AppError(422, "credential_missing", "Credential reference is not configured")
    try:
        value = json.loads(raw)
        username = value["username"]
        password = value["password"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise AppError(500, "credential_invalid", "Configured credential is invalid") from exc
    if not isinstance(username, str) or not isinstance(password, str):
        raise AppError(500, "credential_invalid", "Configured credential is invalid")
    return DatabaseCredential(username, password)
