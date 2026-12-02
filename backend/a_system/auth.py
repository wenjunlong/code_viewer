from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, Request

from .config import Settings, get_settings
from .errors import AppError


@dataclass(frozen=True, slots=True)
class UserContext:
    subject: str
    display_name: str
    role: str


def current_user(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    dev_role: Annotated[str | None, Header(alias="X-Dev-Role")] = None,
) -> UserContext:
    if settings.auth_mode == "dev":
        role = dev_role or "admin"
        if role not in {"admin", "reader"}:
            raise AppError(401, "invalid_identity", "Invalid development identity")
        return UserContext("dev-user", settings.dev_user_name, role)
    if settings.auth_mode != "oidc":
        raise AppError(501, "authentication_not_configured", "Authentication unavailable")

    from .oidc import decode_session

    token = request.cookies.get("a_session")
    if not token:
        raise AppError(401, "authentication_required", "Authentication required")
    try:
        claims = decode_session(token)
    except ValueError as exc:
        raise AppError(401, "invalid_session", "Session is invalid or expired") from exc
    return UserContext(
        subject=str(claims["sub"]),
        display_name=str(claims["name"]),
        role=str(claims["role"]),
    )


def require_admin(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    user: Annotated[UserContext, Depends(current_user)],
) -> UserContext:
    if user.role != "admin":
        raise AppError(403, "permission_denied", "Permission denied")
    if settings.auth_mode == "oidc":
        from .oidc import validate_csrf

        validate_csrf(request)
    return user


def require_feedback_writer(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    user: Annotated[UserContext, Depends(current_user)],
) -> UserContext:
    if settings.auth_mode == "oidc":
        from .oidc import validate_csrf

        validate_csrf(request)
    return user
