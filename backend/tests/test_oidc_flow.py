from __future__ import annotations

import base64
import time
from typing import Annotated
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from joserfc import jwk, jwt
from pydantic import ValidationError

from a_system import oidc
from a_system.auth import current_user, require_admin, require_feedback_writer
from a_system.config import Settings, get_settings
from a_system.errors import AppError

CurrentUser = Annotated[object, Depends(current_user)]
AdminUser = Annotated[object, Depends(require_admin)]


def _uses_dependency(route: APIRoute, dependency: object) -> bool:
    pending = list(route.dependant.dependencies)
    while pending:
        current = pending.pop()
        if current.call is dependency:
            return True
        pending.extend(current.dependencies)
    return False


def test_oidc_authorization_code_pkce_and_signed_session(tmp_path, monkeypatch) -> None:
    from a_system.main import app as production_app

    for invalid in (
        {"environment": "prod"},
        {"auth_mode": "disabled"},
        {"environment": "production", "auth_mode": "dev"},
    ):
        with pytest.raises(ValidationError):
            Settings(**invalid)

    unprotected_writes = [
        f"{method} {route.path}"
        for route in production_app.routes
        if isinstance(route, APIRoute) and route.path.startswith("/api/v1")
        for method in sorted(route.methods or set())
        if method in {"POST", "PUT", "PATCH", "DELETE"}
        and not _uses_dependency(route, require_admin)
        and not _uses_dependency(route, require_feedback_writer)
    ]
    assert unprotected_writes == []

    issuer = "https://identity.example.test"
    client_id = "a-system-test"
    redirect_uri = "https://a-system.example.test/auth/callback"
    client_secret_file = tmp_path / "oidc-client-secret"
    session_secret_file = tmp_path / "session-secret"
    client_secret_file.write_text("provider-client-secret", encoding="utf-8")
    session_secret_file.write_text(
        "session-signing-secret-with-at-least-32-bytes", encoding="utf-8"
    )
    monkeypatch.setenv("A_SYSTEM_OIDC_ISSUER", issuer)
    monkeypatch.setenv("A_SYSTEM_OIDC_CLIENT_ID", client_id)
    monkeypatch.setenv("A_SYSTEM_OIDC_REDIRECT_URI", redirect_uri)
    monkeypatch.setenv("A_SYSTEM_OIDC_CLIENT_SECRET_FILE", str(client_secret_file))
    monkeypatch.setenv("A_SYSTEM_SESSION_SECRET_FILE", str(session_secret_file))
    monkeypatch.setenv("A_SYSTEM_OIDC_ADMIN_SUBJECTS", "trusted-admin")
    oidc.get_oidc_config.cache_clear()

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_parameters = {"kid": "provider-key", "use": "sig", "alg": "RS256"}
    signing_key = jwk.RSAKey.import_key(private_key, key_parameters)
    public_jwk = jwk.RSAKey.import_key(private_key.public_key(), key_parameters).as_dict()
    provider_nonce = {"value": ""}

    def provider(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": issuer,
                    "authorization_endpoint": f"{issuer}/authorize",
                    "token_endpoint": f"{issuer}/token",
                    "jwks_uri": f"{issuer}/jwks",
                },
            )
        if request.url.path == "/token":
            form = parse_qs(request.content.decode("utf-8"))
            assert form["grant_type"] == ["authorization_code"]
            assert form["code"] == ["provider-code"]
            assert len(form["code_verifier"][0]) >= 43
            expected_basic = base64.b64encode(
                f"{client_id}:provider-client-secret".encode()
            ).decode()
            assert request.headers["authorization"] == f"Basic {expected_basic}"
            now = int(time.time())
            token = jwt.encode(
                {"alg": "RS256", "kid": "provider-key", "typ": "JWT"},
                {
                    "iss": issuer,
                    "sub": "trusted-admin",
                    "aud": client_id,
                    "name": "Test Administrator",
                    "nonce": provider_nonce["value"],
                    "iat": now,
                    "exp": now + 300,
                },
                signing_key,
                algorithms=["RS256"],
            )
            return httpx.Response(200, json={"id_token": token, "token_type": "Bearer"})
        if request.url.path == "/jwks":
            return httpx.Response(200, json={"keys": [public_jwk]})
        return httpx.Response(404)

    transport = httpx.MockTransport(provider)
    monkeypatch.setattr(
        oidc,
        "create_http_client",
        lambda: httpx.AsyncClient(transport=transport, timeout=5),
    )

    app = FastAPI()
    app.include_router(oidc.router)
    oidc_settings = Settings(auth_mode="oidc", environment="testing")
    app.dependency_overrides[get_settings] = lambda: oidc_settings

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse({"code": exc.code}, status_code=exc.status)

    @app.get("/me")
    def me(user: CurrentUser):
        return {"sub": user.subject, "name": user.display_name, "role": user.role}

    @app.post("/admin-write")
    def admin_write(_admin: AdminUser):
        return {"status": "accepted"}

    with TestClient(app, base_url="https://a-system.example.test") as client:
        login = client.get("/auth/login?next=/projects", follow_redirects=False)
        assert login.status_code == 302
        authorization = urlparse(login.headers["location"])
        assert f"{authorization.scheme}://{authorization.netloc}{authorization.path}" == (
            f"{issuer}/authorize"
        )
        query = parse_qs(authorization.query)
        assert query["response_type"] == ["code"]
        assert query["code_challenge_method"] == ["S256"]
        assert len(query["code_challenge"][0]) >= 43
        provider_nonce["value"] = query["nonce"][0]
        state_cookie = login.headers["set-cookie"].lower()
        assert "httponly" in state_cookie
        assert "secure" in state_cookie
        assert "samesite=lax" in state_cookie

        callback_query = urlencode({"code": "provider-code", "state": query["state"][0]})
        callback = client.get(f"/auth/callback?{callback_query}", follow_redirects=False)
        assert callback.status_code == 302
        assert callback.headers["location"] == "/projects"
        session_cookie = callback.headers.get_list("set-cookie")
        assert any(
            "a_session=" in item and "HttpOnly" in item and "Secure" in item
            for item in session_cookie
        )

        identity = client.get("/me")
        assert identity.status_code == 200
        assert identity.json() == {
            "sub": "trusted-admin",
            "name": "Test Administrator",
            "role": "admin",
        }

        csrf = client.cookies.get("a_csrf")
        assert csrf
        missing_write_csrf = client.post("/admin-write")
        assert missing_write_csrf.status_code == 403
        assert missing_write_csrf.json()["code"] == "csrf_failed"
        forged_write_csrf = client.post(
            "/admin-write", headers={"X-CSRF-Token": "forged"}
        )
        assert forged_write_csrf.status_code == 403
        assert forged_write_csrf.json()["code"] == "csrf_failed"
        valid_write = client.post("/admin-write", headers={"X-CSRF-Token": csrf})
        assert valid_write.status_code == 200
        assert valid_write.json() == {"status": "accepted"}
        missing_csrf = client.post("/auth/logout", follow_redirects=False)
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["code"] == "csrf_failed"
        forged_csrf = client.post(
            "/auth/logout", headers={"X-CSRF-Token": "forged"}, follow_redirects=False
        )
        assert forged_csrf.status_code == 403
        assert forged_csrf.json()["code"] == "csrf_failed"
        logout = client.post("/auth/logout", headers={"X-CSRF-Token": csrf}, follow_redirects=False)
        assert logout.status_code == 303
        forged = client.get("/me", headers={"X-Dev-Role": "admin"})
        assert forged.status_code == 401
        assert forged.json()["code"] == "authentication_required"

    oidc.get_oidc_config.cache_clear()
