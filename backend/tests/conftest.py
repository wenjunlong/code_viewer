from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

TEST_ROOT = Path(tempfile.mkdtemp(prefix="a_system_acceptance_"))
DATABASE_PATH = TEST_ROOT / "acceptance.sqlite3"
ARTIFACT_ROOT = TEST_ROOT / "artifacts"

os.environ.update(
    {
        "A_SYSTEM_ENVIRONMENT": "testing",
        "A_SYSTEM_DATABASE_URL": f"sqlite:///{DATABASE_PATH}",
        "A_SYSTEM_ARTIFACT_ROOT": str(ARTIFACT_ROOT),
        "A_SYSTEM_ALLOWED_REPOSITORY_ROOTS": json.dumps([str(TEST_ROOT)]),
        "A_SYSTEM_AUTH_MODE": "dev",
        "A_SYSTEM_AUTO_CREATE_SCHEMA": "true",
    }
)


def _run_git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    return completed.stdout.strip()


@pytest.fixture(scope="session")
def source_repository() -> Iterator[Path]:
    source = Path(__file__).resolve().parents[2] / "fixtures" / "java-spring-mybatis"
    target = TEST_ROOT / "refund-service"
    shutil.copytree(source, target)
    _run_git(target, "init", "-b", "main")
    _run_git(target, "config", "user.name", "A System Acceptance")
    _run_git(target, "config", "user.email", "acceptance@example.invalid")
    _run_git(target, "add", ".")
    _run_git(target, "commit", "-m", "fixture baseline")
    yield target


@pytest.fixture(scope="session")
def python_source_repository() -> Iterator[Path]:
    source = Path(__file__).resolve().parents[2] / "fixtures" / "python-fastapi-sqlalchemy"
    target = TEST_ROOT / "python-refund-service"
    shutil.copytree(source, target)
    _run_git(target, "init", "-b", "main")
    _run_git(target, "config", "user.name", "A System Acceptance")
    _run_git(target, "config", "user.email", "acceptance@example.invalid")
    _run_git(target, "add", ".")
    _run_git(target, "commit", "-m", "python fixture baseline")
    yield target


@pytest.fixture(scope="session")
def invalid_repository() -> Path:
    target = TEST_ROOT / "not-a-git-repository"
    target.mkdir()
    (target / "README.txt").write_text("not a git repository\n", encoding="utf-8")
    return target


@pytest.fixture(scope="session")
def client():  # type: ignore[no-untyped-def]
    from fastapi.testclient import TestClient

    from a_system.database import engine
    from a_system.main import app

    with TestClient(app) as test_client:
        yield test_client
    engine.dispose()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    from a_system.database import engine

    engine.dispose()
    if os.environ.get("A_SYSTEM_KEEP_TEST_DATA") != "1":
        shutil.rmtree(TEST_ROOT, ignore_errors=True)
