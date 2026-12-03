from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from release_status_init import GATES

HASH = re.compile(r"^[0-9a-f]{64}$")
SUPPORTED_GATES = {"G01", "G02", "G03", "G04", "G05", "G06", "G07", "G08"}
REQUIRED_GRAPH_SPECS = {
    "关系图的语义、几何、搜索和键盘路径保持一致",
    "空图显示中文限制而不渲染空画布",
    "200 节点图完整渲染且通过滚动保持节点可读",
    "数据对象可在数据流和 ER 图之间切换",
    "总览金字塔的流程层和数据层可下钻",
}
REQUIRED_FILES = {
    "G01": {"static.log", "backend.log"},
    "G02": {
        "package-lock.json",
        "dist-index.html",
        "mock-results.json",
        "real-api-results.json",
        "fastapi.log",
        "worker.log",
    },
    "G03": {
        *(f"postgres-{version}-acceptance.log" for version in (14, 15, 16, 17)),
        *(f"postgres-{version}-sql-audit.json" for version in (14, 15, 16, 17)),
    },
    "G04": {"reliability.log"},
    "G05": {
        "compose-acceptance.log",
        "graceful-shutdown.log",
        "ready-outage.json",
        "worker-recovery.json",
        "web-image-inspect.json",
    },
    "G06": {
        "backup-restore-acceptance.log",
        "backup-manifest.json",
        "backup-manifest.sha256",
        "restore-result.json",
    },
    "G07": {
        "summary.json",
        "python-audit.json",
        "npm-audit.json",
        "image-audit.json",
        "image-sbom.cdx.json",
    },
    "G08": {"reliability.log"},
}


class DecisionError(ValueError):
    pass


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DecisionError(f"{path.name} is not valid JSON") from exc


def _playwright_results(path: Path) -> tuple[set[str], int, set[tuple[str, str]]]:
    report = _json(path)
    if not isinstance(report, dict) or not isinstance(report.get("suites"), list):
        raise DecisionError(f"{path.name} is not a Playwright JSON report")
    projects: set[str] = set()
    passed_specs: set[tuple[str, str]] = set()
    passed = 0
    failed = 0

    def visit(suite: Any) -> None:
        nonlocal passed, failed
        if not isinstance(suite, dict):
            raise DecisionError(f"{path.name} contains an invalid suite")
        for spec in suite.get("specs", []):
            if not isinstance(spec, dict):
                raise DecisionError(f"{path.name} contains an invalid spec")
            title = spec.get("title")
            for test in spec.get("tests", []):
                if not isinstance(test, dict):
                    raise DecisionError(f"{path.name} contains an invalid test")
                project = test.get("projectName")
                if isinstance(project, str):
                    projects.add(project)
                results = test.get("results")
                if not isinstance(results, list) or not results:
                    failed += 1
                elif results[-1].get("status") == "passed":
                    passed += 1
                    if isinstance(project, str) and isinstance(title, str):
                        passed_specs.add((project, title))
                else:
                    failed += 1
        for child in suite.get("suites", []):
            visit(child)

    for suite in report["suites"]:
        visit(suite)
    if failed or passed == 0:
        raise DecisionError(f"{path.name} contains failed or missing Playwright results")
    return projects, passed, passed_specs


def _validate_gate_files(gate_id: str, files: dict[str, Path], build_digest: str | None) -> None:
    names = set(files)
    required = REQUIRED_FILES[gate_id]
    if not required <= names:
        raise DecisionError(f"{gate_id} decision is missing required evidence: {sorted(required - names)}")
    if gate_id == "G02":
        lock = _json(files["package-lock.json"])
        if not isinstance(lock, dict) or lock.get("lockfileVersion") not in {2, 3}:
            raise DecisionError("G02 package-lock.json is not a supported npm lock")
        projects, passed, passed_specs = _playwright_results(files["mock-results.json"])
        if not {"desktop", "mobile"} <= projects or passed < 12:
            raise DecisionError("G02 must pass at least six journeys in desktop and mobile projects")
        missing_graph_specs = {
            (project, title)
            for project in ("desktop", "mobile")
            for title in REQUIRED_GRAPH_SPECS
            if (project, title) not in passed_specs
        }
        if missing_graph_specs:
            raise DecisionError(
                "G02 is missing required desktop/mobile graph journeys: "
                f"{sorted(missing_graph_specs)!r}"
            )
        _projects, real_passed, _real_specs = _playwright_results(
            files["real-api-results.json"]
        )
        if real_passed < 1:
            raise DecisionError("G02 real API browser smoke did not pass")
        if "<script" not in files["dist-index.html"].read_text(encoding="utf-8"):
            raise DecisionError("G02 production frontend index is invalid")
    elif gate_id == "G03":
        versions = set()
        for version in (14, 15, 16, 17):
            audit = _json(files[f"postgres-{version}-sql-audit.json"])
            if (
                not isinstance(audit, dict)
                or audit.get("status") != "passed"
                or str(audit.get("postgres_version")) != str(version)
                or audit.get("business_select_count") != 0
                or not isinstance(audit.get("statement_count"), int)
                or audit["statement_count"] <= 0
            ):
                raise DecisionError(f"G03 PostgreSQL {version} SQL audit did not pass")
            versions.add(str(audit["postgres_version"]))
        if versions != {"14", "15", "16", "17"}:
            raise DecisionError("G03 does not contain all four PostgreSQL versions")
    elif gate_id == "G05":
        outage = _json(files["ready-outage.json"])
        recovery = _json(files["worker-recovery.json"])
        image = _json(files["web-image-inspect.json"])
        if not isinstance(outage, dict) or outage.get("code") != "database_not_ready":
            raise DecisionError("G05 database outage evidence is invalid")
        if not isinstance(recovery, dict) or re.fullmatch(
            r"(?:succeeded|failed):2", str(recovery.get("result", ""))
        ) is None:
            raise DecisionError("G05 worker recovery evidence is invalid")
        if not isinstance(image, list) or not image or not isinstance(image[0], dict):
            raise DecisionError("G05 image inspection evidence is invalid")
        if build_digest is not None and image[0].get("Id") != f"sha256:{build_digest}":
            raise DecisionError("G05 operational image differs from the release candidate")
        if '"event":"web_stopping"' not in files["graceful-shutdown.log"].read_text(
            encoding="utf-8"
        ):
            raise DecisionError("G05 graceful shutdown evidence is invalid")
    elif gate_id == "G06":
        manifest = _json(files["backup-manifest.json"])
        result = _json(files["restore-result.json"])
        manifest_hash = files["backup-manifest.sha256"].read_text(encoding="ascii").split()
        if len(manifest_hash) != 2 or manifest_hash[1] != "manifest.json":
            raise DecisionError("G06 backup manifest hash file is invalid")
        if sha256(files["backup-manifest.json"]) != manifest_hash[0]:
            raise DecisionError("G06 backup manifest hash does not match")
        if (
            not isinstance(manifest, dict)
            or set(manifest) != {"format_version", "created_at", "database", "artifacts", "tools"}
            or manifest.get("format_version") != 1
        ):
            raise DecisionError("G06 backup manifest is invalid")
        try:
            created_at = datetime.fromisoformat(manifest["created_at"])
        except (TypeError, ValueError) as exc:
            raise DecisionError("G06 backup manifest timestamp is invalid") from exc
        if created_at.tzinfo is None:
            raise DecisionError("G06 backup manifest timestamp has no timezone")
        for section, expected_file, expected_format in (
            ("database", "database.dump", "postgresql-custom"),
            ("artifacts", "artifacts.tar", "pax-tar"),
        ):
            value = manifest.get(section)
            if (
                not isinstance(value, dict)
                or set(value) != {"file", "format", "sha256", "size_bytes"}
                or value.get("file") != expected_file
                or value.get("format") != expected_format
                or not isinstance(value.get("sha256"), str)
                or HASH.fullmatch(value["sha256"]) is None
                or not isinstance(value.get("size_bytes"), int)
                or value["size_bytes"] < 0
            ):
                raise DecisionError(f"G06 backup manifest {section} entry is invalid")
        tools = manifest.get("tools")
        if (
            not isinstance(tools, dict)
            or set(tools) != {"pg_dump", "pg_restore", "tar"}
            or any(not isinstance(value, str) or not value.strip() for value in tools.values())
        ):
            raise DecisionError("G06 backup tool metadata is invalid")
        required_results = {
            "actual_schema",
            "artifacts_equal",
            "backup_verified",
            "current_and_history",
            "database_equal",
            "evidence_and_artifact_refs",
            "feedback_issue_and_events",
            "overwrite_refused",
            "restore_completed",
        }
        if (
            not isinstance(result, dict)
            or set(result) != required_results
            or any(value is not True for value in result.values())
        ):
            raise DecisionError("G06 restore reconciliation did not pass")
    elif gate_id == "G07":
        summary = _json(files["summary.json"])
        if (
            not isinstance(summary, dict)
            or summary.get("gate") != "G07"
            or summary.get("status") != "passed"
            or (build_digest is not None and summary.get("build_digest") != build_digest)
        ):
            raise DecisionError("G07 supply-chain summary does not match the candidate")
        python_audit = _json(files["python-audit.json"])
        dependencies = python_audit.get("dependencies") if isinstance(python_audit, dict) else None
        if not isinstance(dependencies, list) or any(
            not isinstance(item, dict) or item.get("vulns") != []
            for item in dependencies
        ):
            raise DecisionError("G07 Python audit report is invalid or contains vulnerabilities")
        npm_audit = _json(files["npm-audit.json"])
        npm_counts = (
            npm_audit.get("metadata", {}).get("vulnerabilities", {})
            if isinstance(npm_audit, dict)
            else {}
        )
        if (
            not isinstance(npm_audit, dict)
            or npm_audit.get("auditReportVersion") != 2
            or npm_counts.get("high") != 0
            or npm_counts.get("critical") != 0
        ):
            raise DecisionError("G07 npm audit report is invalid or contains high vulnerabilities")
        image_audit = _json(files["image-audit.json"])
        results = image_audit.get("Results") if isinstance(image_audit, dict) else None
        if not isinstance(results, list) or any(not isinstance(result, dict) for result in results) or any(
            any(
                str(vulnerability.get("Severity", "")).upper() in {"HIGH", "CRITICAL"}
                for vulnerability in (result.get("Vulnerabilities") or [])
                if isinstance(vulnerability, dict)
            )
            for result in results
        ):
            raise DecisionError("G07 image audit report is invalid or contains high vulnerabilities")
        sbom = _json(files["image-sbom.cdx.json"])
        if not isinstance(sbom, dict) or sbom.get("bomFormat") != "CycloneDX":
            raise DecisionError("G07 image SBOM is not CycloneDX")


def validate(
    decision_path: Path,
    *,
    gate_id: str,
    source_revision: str,
    build_digest: str | None = None,
) -> list[tuple[str, Path, str]]:
    decision = _json(decision_path)
    fields = {
        "schema_version",
        "kind",
        "gate_id",
        "status",
        "source_revision",
        "policy_command",
        "executed_command",
        "executed_at",
        "evidence",
    }
    if not isinstance(decision, dict) or set(decision) != fields:
        raise DecisionError("repository decision has missing or unknown fields")
    if (
        gate_id not in SUPPORTED_GATES
        or decision.get("schema_version") != 1
        or decision.get("kind") != "repository-gate-decision"
        or decision.get("gate_id") != gate_id
        or decision.get("status") != "passed"
        or decision.get("source_revision") != source_revision
        or decision.get("policy_command") != GATES[gate_id][1]
        or not isinstance(decision.get("executed_command"), str)
        or not decision["executed_command"].strip()
    ):
        raise DecisionError("repository decision identity or status is invalid")
    try:
        timestamp = datetime.fromisoformat(decision["executed_at"])
    except (TypeError, ValueError) as exc:
        raise DecisionError("repository decision executed_at is invalid") from exc
    if timestamp.tzinfo is None:
        raise DecisionError("repository decision executed_at must include a timezone")
    declarations = decision.get("evidence")
    if not isinstance(declarations, list) or not declarations:
        raise DecisionError("repository decision has no evidence files")
    dependencies: list[tuple[str, Path, str]] = []
    files: dict[str, Path] = {}
    seen_paths: set[str] = set()
    for declaration in declarations:
        if (
            not isinstance(declaration, dict)
            or set(declaration) != {"path", "sha256"}
            or not isinstance(declaration.get("path"), str)
            or not isinstance(declaration.get("sha256"), str)
            or HASH.fullmatch(declaration["sha256"]) is None
        ):
            raise DecisionError("repository decision evidence declaration is invalid")
        relative = PurePosixPath(declaration["path"])
        if (
            relative.is_absolute()
            or not relative.parts
            or any(part in {"", ".", ".."} for part in relative.parts)
            or relative.as_posix() in seen_paths
        ):
            raise DecisionError("repository decision evidence path is invalid or duplicated")
        path = decision_path.parent.joinpath(*relative.parts)
        current = decision_path.parent
        for part in relative.parts:
            current /= part
            if current.is_symlink():
                raise DecisionError("repository decision evidence path is symbolic")
        if not path.is_file() or sha256(path) != declaration["sha256"]:
            raise DecisionError("repository decision evidence is missing or changed")
        seen_paths.add(relative.as_posix())
        if path.name in files:
            raise DecisionError("repository decision contains duplicate evidence file names")
        files[path.name] = path
        dependencies.append((relative.as_posix(), path, declaration["sha256"]))
    _validate_gate_files(gate_id, files, build_digest)
    return dependencies
