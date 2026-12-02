from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "docs" / "schemas" / "release-status.schema.json"
EXCLUDED_PARTS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "artifacts",
    "build",
    "dist",
    "node_modules",
    "playwright-report",
    "test-results",
    "__pycache__",
}
EXCLUDED_NAMES = {".DS_Store"}
EXCLUDED_SUFFIXES = {".pyc", ".sqlite", ".sqlite3"}

GATES: dict[str, tuple[str, str]] = {
    "G01": ("OpenAPI, fixture, lint, and backend scenarios", "./scripts/verify.sh static && ./scripts/verify.sh backend"),
    "G02": ("locked frontend build, browser journeys, and real API smoke", "./scripts/verify.sh e2e && ./scripts/verify_frontend_real_api.sh"),
    "G03": ("PostgreSQL 14-17 and worker scenarios", "./scripts/verify.sh postgres-matrix"),
    "G04": ("fault, security, and 100 update cycles", "A_SYSTEM_UPDATE_CYCLES=100 ./scripts/verify.sh reliability"),
    "G05": ("production Compose operations", "./scripts/verify.sh compose-operational"),
    "G06": ("PostgreSQL and artifact backup restore", "./scripts/verify.sh backup"),
    "G07": ("dependency and image supply chain", "./scripts/verify.sh supply-chain"),
    "G08": ("controlled model failures and late results", "./scripts/verify.sh reliability"),
    "G09": ("three-run real model rubric", "./scripts/verify.sh model"),
    "G11a": ("initial deterministic performance", "./scripts/verify.sh performance-acceptance --scenario initial-deterministic --report-dir artifacts/performance"),
    "G11b": ("initial model performance", "./scripts/verify.sh performance-acceptance --scenario initial-model --report-dir artifacts/performance"),
    "G11c": ("small source update performance", "./scripts/verify.sh performance-acceptance --scenario small-update --report-dir artifacts/performance"),
    "G11d": ("constraint update performance", "./scripts/verify.sh performance-acceptance --scenario constraint-update --report-dir artifacts/performance"),
    "G11e": ("published page read performance", "./scripts/verify.sh performance-acceptance --scenario page-read --report-dir artifacts/performance"),
    "G11f": ("evidence read performance", "./scripts/verify.sh performance-acceptance --scenario evidence-read --report-dir artifacts/performance"),
    "G11g": ("publication transaction performance", "./scripts/verify.sh performance-acceptance --scenario publication --report-dir artifacts/performance"),
    "G11h": ("worker takeover performance", "./scripts/verify.sh performance-acceptance --scenario worker-takeover --report-dir artifacts/performance"),
    "G11i": ("background analysis availability", "./scripts/verify.sh performance-acceptance --scenario background-availability --report-dir artifacts/performance"),
    "G11j": ("retained publication capacity", "./scripts/verify.sh performance-acceptance --scenario retained-capacity --report-dir artifacts/performance"),
}


def _paths(root: Path, candidates: list[Path] | None = None) -> list[Path]:
    paths = candidates if candidates is not None else list(root.rglob("*"))
    result: list[Path] = []
    for path in paths:
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if (
            path.name in EXCLUDED_NAMES
            or path.suffix in EXCLUDED_SUFFIXES
            or any(part in EXCLUDED_PARTS for part in relative.parts)
            or relative.parts[:2] == ("deploy", "secrets")
        ):
            continue
        result.append(path)
    return sorted(result)


def _tree_hash(root: Path, paths: list[Path] | None = None) -> str:
    digest = hashlib.sha256()
    for path in _paths(root, paths):
        relative = path.relative_to(root).as_posix().encode()
        content_hash = hashlib.sha256(path.read_bytes()).hexdigest().encode()
        digest.update(relative + b"\0" + content_hash + b"\n")
    return digest.hexdigest()


def _existing(relative_paths: list[str]) -> list[Path]:
    return [ROOT / path for path in relative_paths if (ROOT / path).is_file()]


def _source_revision(root: Path) -> str:
    if shutil.which("git") is None:
        return _tree_hash(root)
    inside = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    if inside.returncode != 0 or Path(inside.stdout.strip()).resolve() != root.resolve():
        return _tree_hash(root)
    dirty = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain=v1", "--untracked-files=all"],
        capture_output=True,
        check=False,
    )
    if dirty.returncode != 0:
        raise ValueError("could not inspect Git worktree state")
    if dirty.stdout:
        raise ValueError("Git worktree must be clean before initializing a release candidate")
    revision = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    value = revision.stdout.strip()
    if revision.returncode != 0 or re.fullmatch(r"[0-9a-f]{40}", value) is None:
        raise ValueError("Git HEAD is not a full commit SHA")
    return value


def candidate() -> dict[str, str | None]:
    build_digest = os.environ.get("A_SYSTEM_RELEASE_BUILD_DIGEST", "").strip()
    if build_digest.startswith("sha256:"):
        build_digest = build_digest.removeprefix("sha256:")
    if not build_digest:
        raise ValueError(
            "A_SYSTEM_RELEASE_BUILD_DIGEST is required and must identify the built release image"
        )
    if re.fullmatch(r"[0-9a-f]{64}", build_digest) is None:
        raise ValueError("A_SYSTEM_RELEASE_BUILD_DIGEST must be a SHA-256 image digest")
    tool_paths = _existing(
        [
            "backend/a_system/analysis.py",
            "backend/a_system/worker.py",
            "backend/a_system/model_client.py",
            "backend/a_system/understanding.py",
            "backend/a_system/java_analysis.py",
            "backend/a_system/python_analysis.py",
            "backend/a_system/sql_analysis.py",
            *[
                path.relative_to(ROOT).as_posix()
                for path in (ROOT / "backend/a_system/source_adapters").rglob("*.py")
            ],
            "backend/a_system/unsupported.yaml",
        ]
    )
    fixture_paths = list((ROOT / "fixtures").rglob("*"))
    model_config = os.environ.get("A_SYSTEM_RELEASE_MODEL_CONFIG_FILE", "").strip()
    configured_model_hash = os.environ.get("A_SYSTEM_RELEASE_MODEL_CONFIG_HASH", "").strip()
    if model_config and configured_model_hash:
        raise ValueError(
            "set only one of A_SYSTEM_RELEASE_MODEL_CONFIG_FILE or A_SYSTEM_RELEASE_MODEL_CONFIG_HASH"
        )
    if configured_model_hash and re.fullmatch(r"[0-9a-f]{64}", configured_model_hash) is None:
        raise ValueError("A_SYSTEM_RELEASE_MODEL_CONFIG_HASH must be a SHA-256 digest")
    model_hash = configured_model_hash or None
    if model_config:
        model_path = Path(model_config)
        if not model_path.is_absolute() or not model_path.is_file():
            raise ValueError("A_SYSTEM_RELEASE_MODEL_CONFIG_FILE must be an absolute readable file")
        model_hash = hashlib.sha256(model_path.read_bytes()).hexdigest()
    return {
        "source_revision": _source_revision(ROOT),
        "build_digest": build_digest,
        "fixture_hash": _tree_hash(ROOT, fixture_paths),
        "tool_config_hash": _tree_hash(ROOT, tool_paths),
        "model_config_hash": model_hash,
    }


def manifest() -> dict[str, Any]:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    required_ids = schema["$defs"]["gate"]["properties"]["gate_id"]["enum"]
    if set(required_ids) != set(GATES):
        raise ValueError("release initializer gate mapping does not match the release schema")
    provenance = candidate()
    owner = os.environ.get("A_SYSTEM_RELEASE_OWNER", "release-owner").strip()
    if not owner:
        raise ValueError("A_SYSTEM_RELEASE_OWNER must be non-empty")
    gates = []
    for gate_id in required_ids:
        requirement, command = GATES[gate_id]
        gates.append(
            {
                "gate_id": gate_id,
                "requirement": requirement,
                "command": command,
                "environment": "not assigned",
                "status": "not-run",
                **provenance,
                "executed_at": None,
                "valid_until": None,
                "tool_versions": {"release_status_init": "1"},
                "evidence_path": None,
                "evidence_sha256": None,
                "owner": owner,
                "provide_by": None,
                "input_or_secret": None,
                "scope": requirement,
                "blocked_by": "acceptance evidence has not been provided",
            }
        )
    return {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "candidate": provenance,
        "gates": gates,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize all A System release gates fail-closed")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists():
        print("release status output already exists; refusing to overwrite", file=sys.stderr)
        return 1
    try:
        value = manifest()
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"gate_count": len(value["gates"]), "output": str(output), "status": "not-run"}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
