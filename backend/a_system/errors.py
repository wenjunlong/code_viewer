from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class AppError(Exception):
    status: int
    code: str
    title: str
    detail: str | None = None
    errors: list[dict[str, Any]] = field(default_factory=list)


def not_found(resource: str) -> AppError:
    return AppError(404, "not_found", "Resource not found", f"{resource} was not found")


def conflict(code: str, detail: str) -> AppError:
    return AppError(409, code, "Conflict", detail)
