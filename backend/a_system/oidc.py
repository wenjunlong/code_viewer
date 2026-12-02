from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from joserfc import errors as jose_errors
from joserfc import jwk, jwt
from joserfc.jwt import JWTClaimsRegistry

from .errors import AppError

router = APIRouter(prefix="/auth", tags=["Authentication"])

SESSION_COOKIE = "a_session"
CSRF_COOKIE = "a_csrf"
STATE_COOKIE = "a_oidc_state"
STATE_TTL_SECONDS = 600
SESSION_TTL_SECONDS = 8 * 60 * 60


@dataclass(frozen=True, slots=True)
class OIDCConfig:
    issuer: str
    client_id: str
    client_secret: str
    redirect_uri: str
    session_secret: bytes
    admin_subjects: frozenset[str]

    @classmethod
    def from_environment(cls) -> OIDCConfig:
        issuer = _required_env("A_SYSTEM_OIDC_ISSUER").rstrip("/")
        parsed_issuer = urlparse(issuer)
        if parsed_issuer.scheme != "https" or not parsed_issuer.netloc:
            raise RuntimeError("A_SYSTEM_OIDC_ISSUER must be an HTTPS URL")
        client_id = _required_env("A_SYSTEM_OIDC_CLIENT_ID")
        redirect_uri = _required_env("A_SYSTEM_OIDC_REDIRECT_URI")
        parsed_redirect = urlparse(redirect_uri)
        if parsed_redirect.scheme != "https" or not parsed_redirect.netloc:
            raise RuntimeError("A_SYSTEM_OIDC_REDIRECT_URI must be an HTTPS URL")
        client_secret = _read_secret("A_SYSTEM_OIDC_CLIENT_SECRET_FILE")
        session_secret = _read_secret("A_SYSTEM_SESSION_SECRET_FILE").encode("utf-8")
        if len(session_secret) < 32:
            raise RuntimeError("session secret must contain at least 32 bytes")
        subjects = frozenset(
            item.strip()
            for item in os.environ.get("A_SYSTEM_OIDC_ADMIN_SUBJECTS", "").split(",")
            if item.strip()
        )
        return cls(issuer, client_id, client_secret, redirect_uri, session_secret, subjects)


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def _read_secret(name: str) -> str:
    path = Path(_required_env(name))
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RuntimeError(f"{name} cannot be read") from exc
    if not value:
        raise RuntimeError(f"{name} is empty")
    return value


@lru_cache(maxsize=1)
def get_oidc_config() -> OIDCConfig:
    return OIDCConfig.from_environment()


def create_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(10.0), follow_redirects=False)


def _same_secure_origin(url: str, issuer: str) -> bool:
    target = urlparse(url)
    source = urlparse(issuer)
    return (
        target.scheme == "https"
        and target.hostname == source.hostname
        and (target.port or 443) == (source.port or 443)
    )


async def _discovery(config: OIDCConfig) -> dict[str, Any]:
    url = f"{config.issuer}/.well-known/openid-configuration"
    async with create_http_client() as client:
        response = await client.get(url)
        response.raise_for_status()
        document = response.json()
    if document.get("issuer") != config.issuer:
        raise AppError(502, "oidc_issuer_mismatch", "OIDC provider metadata is invalid")
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        value = document.get(key)
        if not isinstance(value, str) or not _same_secure_origin(value, config.issuer):
            raise AppError(502, "oidc_endpoint_invalid", "OIDC provider endpoint is invalid")
    return document


def _safe_next(value: str | None) -> str:
    if not value or not value.startswith("/") or value.startswith("//"):
        return "/"
    return value


def _encode_claims(payload: dict[str, Any], secret: bytes) -> str:
    key = jwk.OctKey.import_key(secret)
    return jwt.encode({"alg": "HS256", "typ": "JWT"}, payload, key, algorithms=["HS256"])


def _decode_claims(token: str, secret: bytes) -> dict[str, Any]:
    try:
        decoded = jwt.decode(
            token,
            jwk.OctKey.import_key(secret),
            algorithms=["HS256"],
        )
        JWTClaimsRegistry(leeway=30).validate(decoded.claims)
    except jose_errors.JoseError as exc:
        raise ValueError("invalid signed claims") from exc
    return dict(decoded.claims)


def encode_session(*, subject: str, name: str, role: str) -> str:
    config = get_oidc_config()
    now = int(time.time())
    return _encode_claims(
        {
            "iss": "a-system",
            "sub": subject,
            "name": name[:200],
            "role": role,
            "iat": now,
            "exp": now + SESSION_TTL_SECONDS,
        },
        config.session_secret,
    )


def decode_session(token: str) -> dict[str, Any]:
    claims = _decode_claims(token, get_oidc_config().session_secret)
    if claims.get("iss") != "a-system" or claims.get("role") not in {"admin", "reader"}:
        raise ValueError("invalid session claims")
    if not isinstance(claims.get("sub"), str) or not isinstance(claims.get("name"), str):
        raise ValueError("invalid session identity")
    return claims


def validate_csrf(request: Request) -> None:
    cookie = request.cookies.get(CSRF_COOKIE, "")
    header = request.headers.get("X-CSRF-Token", "")
    if not cookie or not header or not secrets.compare_digest(cookie, header):
        raise AppError(403, "csrf_failed", "CSRF validation failed")


def _jwt_header(token: str) -> dict[str, Any]:
    try:
        encoded = token.split(".", 1)[0]
        padding = "=" * (-len(encoded) % 4)
        return json.loads(base64.urlsafe_b64decode(encoded + padding))
    except (ValueError, UnicodeError, json.JSONDecodeError) as exc:
        raise AppError(401, "invalid_id_token", "OIDC ID token is invalid") from exc


def _validate_id_token(
    token: str,
    jwks: dict[str, Any],
    *,
    config: OIDCConfig,
    nonce: str,
) -> dict[str, Any]:
    header = _jwt_header(token)
    if header.get("alg") not in {"RS256", "PS256", "ES256"}:
        raise AppError(401, "invalid_id_token", "OIDC ID token algorithm is not allowed")
    try:
        key_set = jwk.KeySet.import_key_set(jwks)
        decoded = jwt.decode(
            token,
            key_set,
            algorithms=["RS256", "PS256", "ES256"],
        )
        JWTClaimsRegistry(leeway=30).validate(decoded.claims)
    except (jose_errors.JoseError, ValueError) as exc:
        raise AppError(401, "invalid_id_token", "OIDC ID token is invalid") from exc
    values = dict(decoded.claims)
    if values.get("iss") != config.issuer:
        raise AppError(401, "invalid_id_token", "OIDC issuer does not match")
    audience = values.get("aud")
    audiences = {audience} if isinstance(audience, str) else set(audience or [])
    if config.client_id not in audiences:
        raise AppError(401, "invalid_id_token", "OIDC audience does not match")
    if len(audiences) > 1 and values.get("azp") != config.client_id:
        raise AppError(401, "invalid_id_token", "OIDC authorized party does not match")
    if not secrets.compare_digest(str(values.get("nonce", "")), nonce):
        raise AppError(401, "invalid_id_token", "OIDC nonce does not match")
    if not isinstance(values.get("sub"), str) or not values["sub"]:
        raise AppError(401, "invalid_id_token", "OIDC subject is missing")
    return values


@router.get("/login", include_in_schema=False)
async def login(next: str | None = None) -> RedirectResponse:
    config = get_oidc_config()
    metadata = await _discovery(config)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    now = int(time.time())
    state_token = _encode_claims(
        {
            "state": state,
            "nonce": nonce,
            "verifier": verifier,
            "next": _safe_next(next),
            "iat": now,
            "exp": now + STATE_TTL_SECONDS,
        },
        config.session_secret,
    )
    query = urlencode(
        {
            "response_type": "code",
            "client_id": config.client_id,
            "redirect_uri": config.redirect_uri,
            "scope": "openid profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    response = RedirectResponse(f"{metadata['authorization_endpoint']}?{query}", status_code=302)
    response.set_cookie(
        STATE_COOKIE,
        state_token,
        max_age=STATE_TTL_SECONDS,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/auth",
    )
    return response


@router.get("/callback", include_in_schema=False)
async def callback(request: Request, code: str, state: str) -> RedirectResponse:
    config = get_oidc_config()
    state_token = request.cookies.get(STATE_COOKIE)
    if not state_token:
        raise AppError(401, "oidc_state_missing", "OIDC login state is missing")
    try:
        saved = _decode_claims(state_token, config.session_secret)
    except ValueError as exc:
        raise AppError(401, "oidc_state_invalid", "OIDC login state is invalid") from exc
    if not secrets.compare_digest(str(saved.get("state", "")), state):
        raise AppError(401, "oidc_state_mismatch", "OIDC login state does not match")
    metadata = await _discovery(config)
    async with create_http_client() as client:
        token_response = await client.post(
            metadata["token_endpoint"],
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": config.redirect_uri,
                "code_verifier": saved["verifier"],
            },
            auth=(config.client_id, config.client_secret),
            headers={"Accept": "application/json"},
        )
        if token_response.status_code >= 400:
            raise AppError(401, "oidc_token_exchange_failed", "OIDC token exchange failed")
        token_data = token_response.json()
        jwks_response = await client.get(metadata["jwks_uri"])
        jwks_response.raise_for_status()
    id_token = token_data.get("id_token")
    if not isinstance(id_token, str):
        raise AppError(401, "oidc_id_token_missing", "OIDC ID token is missing")
    claims = _validate_id_token(
        id_token,
        jwks_response.json(),
        config=config,
        nonce=str(saved["nonce"]),
    )
    subject = str(claims["sub"])
    name = str(claims.get("name") or claims.get("preferred_username") or subject)
    role = "admin" if subject in config.admin_subjects else "reader"
    response = RedirectResponse(_safe_next(str(saved.get("next", "/"))), status_code=302)
    response.set_cookie(
        SESSION_COOKIE,
        encode_session(subject=subject, name=name, role=role),
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        secrets.token_urlsafe(32),
        max_age=SESSION_TTL_SECONDS,
        httponly=False,
        secure=True,
        samesite="lax",
        path="/",
    )
    response.delete_cookie(STATE_COOKIE, path="/auth", secure=True, httponly=True, samesite="lax")
    return response


@router.post("/logout", include_in_schema=False)
def logout(request: Request) -> RedirectResponse:
    validate_csrf(request)
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    response.delete_cookie(CSRF_COOKIE, path="/", secure=True, httponly=False, samesite="lax")
    response.delete_cookie(STATE_COOKIE, path="/auth", secure=True, httponly=True, samesite="lax")
    return response
