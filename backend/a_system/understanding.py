from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .artifacts import ArtifactStore
from .config import Settings
from .job_fencing import JobFenceLost, require_job_fence
from .model_client import (
    ExplanationResult,
    ModelOutputError,
    OpenAICompatibleModelClient,
    required_evidence_ids,
    validate_explanation_semantics,
)
from .models import (
    Artifact,
    Evidence,
    FactObject,
    InputUnderstanding,
    ModelRun,
    ProjectState,
    ResultDependency,
    UnderstandingEvidence,
    UnderstandingNode,
    UnderstandingVersion,
)


def _hash(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _evidence_ids(value: Any) -> set[int]:
    result: set[int] = set()
    if isinstance(value, dict):
        if isinstance(value.get("evidence"), list):
            for item in value["evidence"]:
                if isinstance(item, dict) and isinstance(item.get("id"), int):
                    result.add(item["id"])
        for item in value.values():
            result.update(_evidence_ids(item))
    elif isinstance(value, list):
        for item in value:
            result.update(_evidence_ids(item))
    return result


def understanding_target_key(session: Session, target_kind: str, target_id: int) -> str:
    target = session.get(FactObject, target_id)
    if target is None:
        raise ValueError("generation target fact does not exist")
    digest = hashlib.sha256(target.stable_key.encode()).hexdigest()
    return f"{target_kind}:{digest}"


def persist_validated_understanding(
    session: Session,
    store: ArtifactStore,
    *,
    project_id: int,
    input_id: int,
    target_kind: str,
    target_id: int,
    payload: dict[str, Any],
    result: ExplanationResult,
    model_run_id: int,
) -> dict[str, Any]:
    stable_key = understanding_target_key(session, target_kind, target_id)
    evidence_ids = sorted(
        {evidence_id for claim in result.claims for evidence_id in claim.evidence_ids}
    )
    evidence_rows = list(
        session.scalars(
            select(Evidence).where(
                Evidence.id.in_(evidence_ids),
                Evidence.input_id == input_id,
            )
        )
    )
    if {item.id for item in evidence_rows} != set(evidence_ids):
        raise ModelOutputError("understanding cited evidence outside the fixed input")
    result_data = result.model_dump(mode="json")
    result_artifact = store.put_bytes(
        session,
        project_id=project_id,
        artifact_kind="model_result",
        content=json.dumps(result_data, ensure_ascii=False, sort_keys=True).encode(),
        media_type="application/json",
    )
    run = session.get(ModelRun, model_run_id)
    if run is None or run.input_id != input_id:
        raise ValueError("understanding model run does not belong to the input")
    run.result_artifact_id = result_artifact.id

    node = session.scalar(
        select(UnderstandingNode).where(
            UnderstandingNode.project_id == project_id,
            UnderstandingNode.stable_key == stable_key,
        )
    )
    if node is None:
        node = UnderstandingNode(
            project_id=project_id,
            node_kind=target_kind,
            stable_key=stable_key,
            focus_object_id=target_id if target_kind == "data_object" else None,
        )
        session.add(node)
        session.flush()
    content_hash = _hash(result_data)
    version = session.scalar(
        select(UnderstandingVersion).where(
            UnderstandingVersion.node_id == node.id,
            UnderstandingVersion.content_hash == content_hash,
        )
    )
    if version is None:
        version = UnderstandingVersion(
            node_id=node.id,
            content_hash=content_hash,
            status="valid",
            title=result.title,
            summary=result.summary,
            completion_meaning=result.completion_meaning,
            details=result_data,
            model_run_id=model_run_id,
            author_type="model",
        )
        session.add(version)
        session.flush()
    mapping = session.get(InputUnderstanding, (input_id, node.id))
    if mapping is None:
        mapping = InputUnderstanding(
            input_id=input_id,
            node_id=node.id,
            understanding_version_id=version.id,
            validity="valid",
        )
        session.add(mapping)
    else:
        mapping.understanding_version_id = version.id
        mapping.validity = "valid"
    for evidence in evidence_rows:
        if session.get(UnderstandingEvidence, (version.id, evidence.id, "support")) is None:
            session.add(
                UnderstandingEvidence(
                    understanding_version_id=version.id,
                    evidence_id=evidence.id,
                    role="support",
                )
            )
        dependency_key = f"evidence:{evidence.id}"
        exists = session.scalar(
            select(ResultDependency).where(
                ResultDependency.understanding_version_id == version.id,
                ResultDependency.upstream_kind == "evidence",
                ResultDependency.upstream_key == dependency_key,
                ResultDependency.role == "support",
            )
        )
        if exists is None:
            session.add(
                ResultDependency(
                    understanding_version_id=version.id,
                    upstream_kind="evidence",
                    upstream_key=dependency_key,
                    upstream_hash=evidence.excerpt_sha256 or _hash(evidence.locator),
                    role="support",
                )
            )
    updated = dict(payload)
    updated.update(
        {
            "title": result.title,
            "summary": result.summary,
            "purpose": result.summary,
            "completion_meaning": result.completion_meaning,
            "understanding_status": "valid",
            "explanation": result_data,
        }
    )
    return updated


def generate_document_understanding(
    session: Session,
    store: ArtifactStore,
    settings: Settings,
    *,
    job_id: int,
    project_id: int,
    input_id: int,
    target_kind: str,
    target_id: int,
    payload: dict[str, Any],
    lease_owner: str,
    lease_attempt: int,
    expected_publication_id: int | None = None,
) -> dict[str, Any]:
    require_job_fence(
        session,
        job_id=job_id,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    )
    stable_key = understanding_target_key(session, target_kind, target_id)
    evidence_ids = sorted(_evidence_ids(payload))
    if not evidence_ids:
        raise ValueError("generation target has no evidence")
    model_run_count = session.scalar(
        select(func.count()).select_from(ModelRun).where(ModelRun.input_id == input_id)
    )
    input_tokens = session.scalar(
        select(func.coalesce(func.sum(ModelRun.input_tokens), 0)).where(
            ModelRun.input_id == input_id
        )
    )
    unmetered_runs = session.scalar(
        select(func.count())
        .select_from(ModelRun)
        .where(
            ModelRun.input_id == input_id,
            ModelRun.input_tokens.is_(None),
        )
    )
    if (
        (model_run_count or 0) >= settings.model_max_tasks
        or (unmetered_runs or 0) > 0
        or (input_tokens or 0) >= settings.model_max_input_tokens
    ):
        raise ModelOutputError("model generation budget is exhausted for this analysis input")
    evidence_rows: list[Evidence] = []
    context_evidence: list[dict[str, Any]] = []
    for evidence_id in evidence_ids:
        evidence = session.get(Evidence, evidence_id)
        if evidence is None or evidence.input_id != input_id:
            raise ValueError("generation target contains evidence from another input")
        evidence_rows.append(evidence)
        content = ""
        if evidence.artifact_id is not None:
            artifact = session.get(Artifact, evidence.artifact_id)
            if artifact is not None and artifact.project_id == project_id:
                content = store.read(artifact)[:50_000].decode("utf-8", errors="replace")
        context_evidence.append(
            {
                "id": evidence.id,
                "kind": evidence.evidence_kind,
                "locator": evidence.locator,
                "content": content,
            }
        )
    context = {
        "analysis_input_id": input_id,
        "output_language": "zh-CN",
        "target_kind": target_kind,
        "target_id": target_id,
        "target": payload,
        "evidence_ids": evidence_ids,
        "required_evidence_ids": required_evidence_ids(payload),
        "evidence": context_evidence,
    }
    run = ModelRun(
        job_id=job_id,
        input_id=input_id,
        target_key=stable_key,
        task_type=f"explain_{target_kind}",
        provider="openai-compatible",
        model=settings.model_name or "unknown",
        config_revision=1,
        status="running",
        started_at=datetime.now(UTC),
    )
    session.add(run)
    session.commit()
    client = OpenAICompatibleModelClient(settings)
    try:
        response = client.explain(context)
        run.input_tokens = response.usage.input_tokens
        run.output_tokens = response.usage.output_tokens
        validate_explanation_semantics(response.result, context)
    except Exception as exc:
        run.status = "failed"
        if isinstance(exc, ModelOutputError):
            if exc.input_tokens is not None:
                run.input_tokens = exc.input_tokens
            if exc.output_tokens is not None:
                run.output_tokens = exc.output_tokens
        run.error = {"type": type(exc).__name__, "message": str(exc)[:1000]}
        run.finished_at = datetime.now(UTC)
        session.commit()
        raise
    finally:
        client.close()

    try:
        require_job_fence(
            session,
            job_id=job_id,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
        )
        if expected_publication_id is not None:
            state = session.get(ProjectState, project_id)
            if state is None or state.current_publication_id != expected_publication_id:
                raise JobFenceLost(
                    "generation base publication changed while the model was running"
                )
    except JobFenceLost as exc:
        session.rollback()
        discarded = session.scalar(
            select(ModelRun).where(ModelRun.id == run.id).execution_options(populate_existing=True)
        )
        if discarded is not None and discarded.status == "running":
            discarded.status = "discarded"
            discarded.input_tokens = response.usage.input_tokens
            discarded.output_tokens = response.usage.output_tokens
            discarded.error = {"type": type(exc).__name__, "message": str(exc)}
            discarded.finished_at = datetime.now(UTC)
            session.commit()
        raise

    run.status = "succeeded"
    run.finished_at = datetime.now(UTC)
    updated = persist_validated_understanding(
        session,
        store,
        project_id=project_id,
        input_id=input_id,
        target_kind=target_kind,
        target_id=target_id,
        payload=payload,
        result=response.result,
        model_run_id=run.id,
    )
    session.commit()
    return updated
