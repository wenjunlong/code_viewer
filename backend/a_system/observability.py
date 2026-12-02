from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger("a_system")
SENSITIVE_KEY_PARTS = ("password", "secret", "token", "authorization", "cookie", "api_key")
AUTHORIZATION_PATTERN = re.compile(r"(?i)\b(?:bearer|basic)\s+[^\s,;]+")
URL_CREDENTIAL_PATTERN = re.compile(r"([a-z][a-z0-9+.-]*://)[^/@\s]+@", re.IGNORECASE)


def configure_logging() -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(message)s")
    logger.setLevel(logging.INFO)
    # httpx logs complete request URLs at INFO, including query parameters.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def _redact(value: Any, *, key: str | None = None) -> Any:
    if key is not None and any(part in key.casefold() for part in SENSITIVE_KEY_PARTS):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(item_key): _redact(item, key=str(item_key)) for item_key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        value = AUTHORIZATION_PATTERN.sub("[REDACTED]", value)
        return URL_CREDENTIAL_PATTERN.sub(r"\1[REDACTED]@", value)
    return value


def log_event(event: str, **fields: Any) -> None:
    payload = {
        "timestamp": datetime.now(UTC).isoformat(),
        "event": event,
        **{key: _redact(value, key=key) for key, value in fields.items() if value is not None},
    }
    logger.info(json.dumps(payload, ensure_ascii=True, separators=(",", ":"), default=str))
