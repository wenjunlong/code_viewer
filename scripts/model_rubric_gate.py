from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from httpx import HTTPError
from performance_smoke import _fixture_capture, _prepare_in_process_environment
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
RUBRIC_PATH = REPOSITORY_ROOT / "fixtures" / "expected" / "model-rubric.yaml"


def _canonical_hash(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _configured_provider() -> tuple[str, str, Path] | None:
    base_url = os.environ.get("A_SYSTEM_MODEL_BASE_URL", "").strip()
    model = os.environ.get("A_SYSTEM_MODEL_NAME", "").strip()
    key_value = os.environ.get("A_SYSTEM_MODEL_API_KEY_FILE", "").strip()
    if not base_url or not model or not key_value:
        return None
    key_file = Path(key_value)
    if not key_file.is_absolute() or not key_file.is_file() or not key_file.read_text(
        encoding="utf-8"
    ).strip():
        return None
    return base_url, model, key_file


def _provider_origin(base_url: str) -> str:
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("MODEL_BASE_URL must be an absolute HTTP(S) URL")
    port = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme}://{parsed.hostname}{port}"


def _terms_match(text: str, groups: list[list[str]]) -> bool:
    folded = text.casefold()
    return all(any(str(term).casefold() in folded for term in group) for group in groups)


def _text_fields(explanations: list[dict[str, Any]]) -> list[str]:
    fields: list[str] = []
    for explanation in explanations:
        for key in ("title", "summary", "completion_meaning"):
            value = explanation.get(key)
            if isinstance(value, str):
                fields.append(value)
        fields.extend(str(item) for item in explanation.get("limitations", []) if item)
        fields.extend(
            str(claim.get("text"))
            for claim in explanation.get("claims", [])
            if claim.get("text")
        )
    return fields


def _evidence_ids(value: Any, *, include_explanation: bool = False) -> set[int]:
    result: set[int] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "explanation" and not include_explanation:
                continue
            if key == "evidence" and isinstance(item, list):
                result.update(
                    int(entry["id"])
                    for entry in item
                    if isinstance(entry, dict) and isinstance(entry.get("id"), int)
                )
            result.update(_evidence_ids(item, include_explanation=include_explanation))
    elif isinstance(value, list):
        for item in value:
            result.update(_evidence_ids(item, include_explanation=include_explanation))
    return result


def _structured_metrics(pages: list[dict[str, Any]]) -> dict[str, Any]:
    from a_system.model_client import ExplanationResult

    claim_count = 0
    supported_count = 0
    distinct_citations: set[int] = set()
    explanation_hashes: list[str] = []
    for page in pages:
        payload = page.get("explanation")
        if not isinstance(payload, dict):
            raise TypeError("core target has no structured explanation")
        result = ExplanationResult.model_validate(payload)
        allowed = _evidence_ids(page)
        for claim in result.claims:
            cited = set(claim.evidence_ids)
            if not cited.issubset(allowed):
                raise AssertionError("explanation cites evidence outside its target context")
            if claim.support_level == "supported" and not cited:
                raise AssertionError("supported explanation claim has no evidence")
            claim_count += 1
            supported_count += claim.support_level == "supported"
            distinct_citations.update(cited)
        explanation_hashes.append(_canonical_hash(result.model_dump(mode="json")))
    return {
        "claim_count": claim_count,
        "supported_claim_count": supported_count,
        "distinct_evidence_count": len(distinct_citations),
        "result_sha256": explanation_hashes,
    }


def _score(
    rubric: dict[str, Any], pages: list[dict[str, Any]], navigation_text: str
) -> dict[str, Any]:
    explanations = [page["explanation"] for page in pages]
    fields = _text_fields(explanations)
    combined = "\n".join(fields)
    rules = rubric["machine_rules"]
    included = {
        rule["id"]: _terms_match(combined, rule["term_groups"])
        for rule in rules["must_include"]
    }
    violations: dict[str, list[int]] = {}
    for rule in rules["must_not_claim"]:
        matching_fields = []
        negations = [str(item).casefold() for item in rule.get("negation_terms", [])]
        for index, field in enumerate(fields):
            if _terms_match(field, rule["term_groups"]) and not any(
                term in field.casefold() for term in negations
            ):
                matching_fields.append(index)
        if matching_fields:
            violations[rule["id"]] = matching_fields
    useful = {
        rule["id"]: _terms_match(combined, rule["term_groups"])
        for rule in rules["useful_detail"]
    }
    useful_ratio = sum(useful.values()) / len(useful) if useful else 1.0
    normalized_navigation = re.sub(r"[#]", ".", navigation_text)
    navigation = {
        item: str(item).casefold() in normalized_navigation.casefold()
        for item in rubric["required_navigation"]
    }
    structured = _structured_metrics(pages)
    passed = (
        all(included.values())
        and not violations
        and useful_ratio >= float(rules["useful_detail_minimum_ratio"])
        and all(navigation.values())
        and structured["claim_count"] > 0
        and structured["supported_claim_count"] > 0
        and structured["distinct_evidence_count"] > 0
    )
    return {
        "passed": passed,
        "must_include": included,
        "must_not_claim_violations": violations,
        "useful_detail": useful,
        "useful_detail_ratio": round(useful_ratio, 4),
        "required_navigation": navigation,
        "structured": structured,
    }


def _configured_project(client: Any, repository: Path, run_number: int) -> int:
    project = client.post(
        "/api/v1/projects",
        json={
            "slug": f"model-rubric-{run_number}",
            "name": f"Model Rubric Run {run_number}",
        },
    )
    project.raise_for_status()
    project_id = int(project.json()["id"])
    connection = client.post(
        f"/api/v1/projects/{project_id}/database-connections",
        json={
            "name": "business",
            "host": "fixture.invalid",
            "database_name": "refund",
            "environment": "test",
            "credential_ref": "MODEL_RUBRIC_DB",
            "allowed_schemas": ["business"],
        },
    )
    connection.raise_for_status()
    repository_response = client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={
            "name": "refund-service",
            "local_path": str(repository),
            "database_connection_id": connection.json()["id"],
        },
    )
    repository_response.raise_for_status()
    return project_id


def _published_targets(client: Any, project_id: int, sequence: int) -> tuple[list[dict[str, Any]], str]:
    headers = {"X-Publication-Sequence": str(sequence)}
    data_index = client.get(
        f"/api/v1/projects/{project_id}/data-objects?query=business.refund", headers=headers
    )
    data_index.raise_for_status()
    refund = next(
        item
        for item in data_index.json()["data"]["items"]
        if item["qualified_name"] == "business.refund"
    )
    data = client.get(
        f"/api/v1/projects/{project_id}/data-objects/{refund['id']}", headers=headers
    )
    data.raise_for_status()
    flow_index = client.get(f"/api/v1/projects/{project_id}/flows?limit=200", headers=headers)
    flow_index.raise_for_status()
    flow_items = flow_index.json()["data"]["items"]
    matching_flows: list[dict[str, Any]] = []
    for flow in flow_items:
        flow_response = client.get(
            f"/api/v1/projects/{project_id}/flows/{flow['id']}", headers=headers
        )
        flow_response.raise_for_status()
        candidate = flow_response.json()["data"]
        labels = {
            item.get("label")
            for item in candidate.get("evidence", [])
            if isinstance(item, dict)
        }
        if "example.refund.RefundController#create(RefundRequest)" in labels:
            matching_flows.append(candidate)
    if len(matching_flows) != 1:
        raise AssertionError("fixed rubric request flow was not published exactly once")
    flow_page = matching_flows[0]
    if flow_page.get("entry_kind") != "http_route":
        raise AssertionError("fixed rubric request flow is not an HTTP route")
    nodes = {
        item.get("title"): item
        for item in flow_page.get("nodes", [])
        if isinstance(item, dict) and isinstance(item.get("title"), str)
    }
    service = "example.refund.RefundService#requestRefund"
    lookup = "example.refund.RefundMapper.findByRequestNo"
    insert = "example.refund.RefundMapper.insert"
    if not {service, lookup, insert}.issubset(nodes):
        raise AssertionError("fixed rubric request flow is missing its deterministic chain")
    if not int(nodes[lookup].get("order", -1)) < int(nodes[insert].get("order", -1)):
        raise AssertionError("fixed rubric request flow does not read before insert")
    pages = [data.json()["data"], flow_page]
    return pages, json.dumps(pages, ensure_ascii=False, sort_keys=True)


def _write_report(report: dict[str, Any]) -> Path:
    output_root = Path(
        os.environ.get(
            "A_SYSTEM_MODEL_RUBRIC_REPORT_DIR",
            str(REPOSITORY_ROOT / "artifacts" / "model-rubric"),
        )
    )
    output_root.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = output_root / f"model-rubric-{timestamp}.json"
    target.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return target


def main() -> int:
    provider = _configured_provider()
    if provider is None:
        print(
            "SKIP: set A_SYSTEM_MODEL_BASE_URL, A_SYSTEM_MODEL_NAME and a readable "
            "absolute A_SYSTEM_MODEL_API_KEY_FILE",
            file=sys.stderr,
        )
        return 3
    base_url, model_name, _key_file = provider
    try:
        _provider_origin(base_url)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    rubric = yaml.safe_load(RUBRIC_PATH.read_text(encoding="utf-8"))
    rubric_hash = _canonical_hash(rubric)
    os.environ["A_SYSTEM_MODEL_MAX_TASKS"] = "10"
    try:
        configuration = {
            "provider_endpoint_sha256": _canonical_hash(base_url),
            "model": model_name,
            "temperature": 0,
            "timeout_seconds": int(os.environ.get("A_SYSTEM_MODEL_TIMEOUT_SECONDS", "120")),
            "max_tasks": 10,
            "max_input_tokens": int(
                os.environ.get("A_SYSTEM_MODEL_MAX_INPUT_TOKENS", "1000000")
            ),
            "max_retries": 2,
            "rubric_sha256": rubric_hash,
        }
    except ValueError:
        print("ERROR: model timeout and input-token budget must be integers", file=sys.stderr)
        return 2
    report: dict[str, Any] = {
        "schema_version": 1,
        "started_at": datetime.now(UTC).isoformat(),
        "provider_endpoint_sha256": configuration["provider_endpoint_sha256"],
        "model": model_name,
        "configuration": configuration,
        "configuration_sha256": _canonical_hash(configuration),
        "rubric_sha256": rubric_hash,
        "runs": [],
        "automated_pass": False,
    }
    exit_code = 1
    try:
        with tempfile.TemporaryDirectory(prefix="a_system_model_rubric_") as temporary_directory:
            workspace = Path(temporary_directory)
            repository = _prepare_in_process_environment(workspace)
            database_engine = None
            try:
                from a_system import worker
                from a_system.database import SessionLocal, engine
                from a_system.main import app
                from a_system.models import ModelRun
                from fastapi.testclient import TestClient
                from sqlalchemy import select

                database_engine = engine
                worker.capture_postgresql_metadata = lambda *_args: _fixture_capture()
                with TestClient(app) as client:
                    for number in range(1, 4):
                        # Each rubric run owns a fresh project and input. Reusing one project
                        # would reuse immutable explanations instead of calling the model again.
                        project_id = _configured_project(client, repository, number)
                        analysis = client.post(
                            f"/api/v1/projects/{project_id}/analyses",
                            headers={"Idempotency-Key": f"model-rubric-run-{number}"},
                            json={
                                "reason": f"fixed model rubric run {number}",
                                "generate_core_understanding": True,
                            },
                        )
                        analysis.raise_for_status()
                        job_id = int(analysis.json()["id"])
                        if not worker.run_once(worker_id=f"model-rubric-worker-{number}"):
                            raise AssertionError("worker did not claim the model rubric job")
                        job = client.get(f"/api/v1/jobs/{job_id}")
                        job.raise_for_status()
                        if job.json()["status"] != "succeeded":
                            raise AssertionError("model rubric analysis job failed")
                        overview = client.get(f"/api/v1/projects/{project_id}/overview")
                        overview.raise_for_status()
                        overview_payload = overview.json()
                        pages, navigation_text = _published_targets(
                            client, project_id, int(overview_payload["publication_sequence"])
                        )
                        with SessionLocal() as session:
                            model_runs = list(
                                session.scalars(
                                    select(ModelRun)
                                    .where(ModelRun.job_id == job_id)
                                    .order_by(ModelRun.id)
                                )
                            )
                        if not all(
                            isinstance(page.get("explanation"), dict) for page in pages
                        ):
                            report["runs"].append(
                                {
                                    "run": number,
                                    "passed": False,
                                    "model_run_count": len(model_runs),
                                    "model_run_statuses": [
                                        item.status for item in model_runs
                                    ],
                                    "model_run_errors": [
                                        {
                                            "type": (item.error or {}).get("type"),
                                            "message": (item.error or {}).get("message"),
                                        }
                                        for item in model_runs
                                    ],
                                    "input_tokens": sum(
                                        item.input_tokens or 0 for item in model_runs
                                    ),
                                    "output_tokens": sum(
                                        item.output_tokens or 0 for item in model_runs
                                    ),
                                    "analysis_status": overview_payload.get(
                                        "analysis_status"
                                    ),
                                    "limitations": overview_payload.get("limitations", []),
                                    "reason": "structured explanations were not generated",
                                }
                            )
                            break
                        score = _score(rubric, pages, navigation_text)
                        score["run"] = number
                        score["model_run_count"] = len(model_runs)
                        score["model_run_statuses"] = [item.status for item in model_runs]
                        failed_runs = [item for item in model_runs if item.status != "succeeded"]
                        if failed_runs:
                            score["model_run_errors"] = [
                                {
                                    "type": (item.error or {}).get("type"),
                                    "message": (item.error or {}).get("message"),
                                }
                                for item in failed_runs
                            ]
                        score["input_tokens"] = sum(item.input_tokens or 0 for item in model_runs)
                        score["output_tokens"] = sum(item.output_tokens or 0 for item in model_runs)
                        if not model_runs or any(item.status != "succeeded" for item in model_runs):
                            score["passed"] = False
                        report["runs"].append(score)
            finally:
                if database_engine is not None:
                    database_engine.dispose()
        report["automated_pass"] = len(report["runs"]) == 3 and all(
            item["passed"] for item in report["runs"]
        )
        exit_code = 0 if report["automated_pass"] else 1
    except (
        AssertionError,
        HTTPError,
        KeyError,
        OSError,
        RuntimeError,
        SQLAlchemyError,
        StopIteration,
        subprocess.SubprocessError,
        TypeError,
        ValidationError,
        ValueError,
    ) as exc:
        report["failure"] = {
            "type": type(exc).__name__,
            "message": "model rubric execution failed; inspect provider and worker logs",
        }
        exit_code = 1
    finally:
        report["finished_at"] = datetime.now(UTC).isoformat()
        report_path = _write_report(report)
        print(
            json.dumps(
                {
                    "automated_pass": report["automated_pass"],
                    "report": str(report_path),
                    "runs": len(report["runs"]),
                },
                ensure_ascii=True,
                sort_keys=True,
            )
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
