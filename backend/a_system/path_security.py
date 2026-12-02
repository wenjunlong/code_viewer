from __future__ import annotations

from pathlib import Path

from .errors import AppError


def resolve_allowed_repository(path_value: str, allowed_roots: list[Path]) -> Path:
    candidate = Path(path_value).expanduser().resolve(strict=True)
    if not candidate.is_dir():
        raise AppError(422, "invalid_repository", "Invalid repository", "Path is not a directory")
    for root_value in allowed_roots:
        root = root_value.expanduser().resolve(strict=True)
        if candidate == root or candidate.is_relative_to(root):
            return candidate
    raise AppError(
        422,
        "repository_path_not_allowed",
        "Repository path is not allowed",
        "The resolved path is outside ALLOWED_REPOSITORY_ROOTS",
    )
