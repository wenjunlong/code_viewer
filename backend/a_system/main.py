from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import perf_counter
from typing import Annotated

import uvicorn
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError

from .api import insight_issues, investigations, jobs, projects, reading, workers
from .auth import UserContext, current_user
from .config import get_settings
from .database import engine, initialize_database
from .errors import AppError
from .observability import configure_logging, log_event
from .oidc import get_oidc_config
from .oidc import router as oidc_router
from .schemas import SessionOut

CurrentUser = Annotated[UserContext, Depends(current_user)]
EXPECTED_SCHEMA_REVISION = "0007"


def _operation_id(route: APIRoute) -> str:
    if route.name == "session":
        return "getSession"
    head, *tail = route.name.split("_")
    return head + "".join(part.capitalize() for part in tail)


def problem_response(
    request: Request,
    *,
    status: int,
    code: str,
    title: str,
    detail: str | None = None,
    errors: list[dict[str, object]] | None = None,
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", "unknown")
    body: dict[str, object] = {
        "type": f"urn:a-system:error:{code}",
        "title": title,
        "status": status,
        "code": code,
        "request_id": request_id,
    }
    if detail:
        body["detail"] = detail
    if errors:
        body["errors"] = errors
    return JSONResponse(body, status_code=status, media_type="application/problem+json")


def create_app() -> FastAPI:
    configure_logging()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        settings = get_settings()
        if settings.auth_mode == "oidc":
            get_oidc_config()
        if settings.auto_create_schema:
            initialize_database(engine)
        log_event("web_started")
        try:
            yield
        finally:
            log_event("web_stopping")
            engine.dispose()

    app = FastAPI(
        title="A System API",
        version="1.0.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
        generate_unique_id_function=_operation_id,
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        started = perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            log_event(
                "http_request_failed",
                request_id=request.state.request_id,
                method=request.method,
                path=request.url.path,
                duration_ms=round((perf_counter() - started) * 1000, 2),
                error_type=type(exc).__name__,
            )
            raise
        response.headers["X-Request-ID"] = request.state.request_id
        log_event(
            "http_request_completed",
            request_id=request.state.request_id,
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            duration_ms=round((perf_counter() - started) * 1000, 2),
        )
        return response

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        return problem_response(
            request,
            status=exc.status,
            code=exc.code,
            title=exc.title,
            detail=exc.detail,
            errors=exc.errors,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = [
            {"field": ".".join(str(part) for part in item["loc"]), "message": item["msg"]}
            for item in exc.errors()
        ]
        return problem_response(
            request,
            status=422,
            code="validation_failed",
            title="Request validation failed",
            errors=errors,
        )

    @app.get("/health/live", include_in_schema=False)
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", include_in_schema=False)
    def ready() -> dict[str, str]:
        try:
            with engine.connect() as connection:
                connection.exec_driver_sql("SELECT 1")
                if get_settings().environment == "production":
                    revision = connection.exec_driver_sql(
                        "SELECT version_num FROM alembic_version"
                    ).scalar_one_or_none()
                    if revision != EXPECTED_SCHEMA_REVISION:
                        raise AppError(
                            503,
                            "schema_not_ready",
                            "Database migration is not current",
                        )
        except SQLAlchemyError as exc:
            raise AppError(
                503,
                "database_not_ready",
                "Database is unavailable",
            ) from exc
        return {"status": "ok"}

    @app.get("/api/v1/session", response_model=SessionOut, tags=["Projects"])
    def session(user: CurrentUser) -> SessionOut:
        return SessionOut(id=user.subject, display_name=user.display_name, role=user.role)

    authenticated = [Depends(current_user)]
    app.include_router(projects.router, prefix="/api/v1", dependencies=authenticated)
    app.include_router(jobs.router, prefix="/api/v1", dependencies=authenticated)
    app.include_router(reading.router, prefix="/api/v1", dependencies=authenticated)
    app.include_router(insight_issues.router, prefix="/api/v1", dependencies=authenticated)
    app.include_router(investigations.router, prefix="/api/v1", dependencies=authenticated)
    app.include_router(workers.router, prefix="/api/v1", dependencies=authenticated)
    app.include_router(oidc_router)
    frontend_root = get_settings().frontend_root
    if frontend_root is not None and (frontend_root / "index.html").is_file():
        assets = frontend_root / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/{client_path:path}", include_in_schema=False)
        def frontend(client_path: str) -> FileResponse:
            requested = (frontend_root / client_path).resolve()
            root = frontend_root.resolve()
            if requested.is_relative_to(root) and requested.is_file():
                return FileResponse(requested)
            return FileResponse(root / "index.html")

    return app


app = create_app()


def run() -> None:
    uvicorn.run("a_system.main:app", host="127.0.0.1", port=8000, reload=False)
