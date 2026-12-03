from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .artifacts import ArtifactStore
from .config import Settings
from .investigation_agent import (
    AgentAction,
    AgentFinal,
    InvestigationResult,
    OpenAICompatibleInvestigationClient,
)
from .investigation_tools import (
    InvestigationToolError,
    execute_investigation_tool,
    normalize_tool_arguments,
)
from .job_fencing import JobFenceLost, read_job_fence, require_job_fence
from .model_client import (
    ExplanationClaim,
    ExplanationResult,
    ModelOutputError,
    required_evidence_ids,
    validate_explanation_semantics,
)
from .models import (
    AnalysisJob,
    Artifact,
    Evidence,
    FactObject,
    FactRelation,
    InputFact,
    Investigation,
    InvestigationClaim,
    InvestigationClaimEvidence,
    InvestigationStep,
    ModelRun,
)
from .understanding import persist_validated_understanding

POLICY_VERSION = 1


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def content_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def model_config_hash(settings: Settings) -> str:
    provider_hash = hashlib.sha256((settings.model_base_url or "").encode()).hexdigest()
    return content_hash(
        {
            "provider_hash": provider_hash,
            "model": settings.model_name,
            "policy_version": POLICY_VERSION,
            "max_steps": settings.investigation_max_steps,
            "max_input_tokens": settings.investigation_max_input_tokens,
            "max_output_tokens": settings.investigation_max_output_tokens,
            "max_seconds": settings.investigation_max_seconds,
            "max_observation_bytes_per_step": settings.investigation_observation_bytes,
            "max_total_observation_bytes": settings.investigation_total_observation_bytes,
            "max_claims": settings.investigation_max_claims,
            "tools": [
                "get_flow_context",
                "get_data_context",
                "get_object_definition",
                "read_source",
                "find_usage",
                "query_analysis",
                "compare_publications",
            ],
            "prompt_contract": "bounded-react-untrusted-data-v1",
        }
    )


def investigation_budget(settings: Settings) -> dict[str, int]:
    return {
        "max_steps": settings.investigation_max_steps,
        "max_input_tokens": settings.investigation_max_input_tokens,
        "max_output_tokens": settings.investigation_max_output_tokens,
        "max_seconds": settings.investigation_max_seconds,
        "max_observation_bytes_per_step": settings.investigation_observation_bytes,
        "max_total_observation_bytes": settings.investigation_total_observation_bytes,
        "max_claims": settings.investigation_max_claims,
    }


def _client(settings: Settings) -> OpenAICompatibleInvestigationClient:
    return OpenAICompatibleInvestigationClient(settings)


def _cancelled(
    session: Session,
    investigation: Investigation,
    *,
    lease_owner: str,
    lease_attempt: int,
) -> bool:
    job = read_job_fence(
        session,
        job_id=investigation.job_id,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    )
    if not job.cancel_requested:
        return False
    job = require_job_fence(
        session,
        job_id=investigation.job_id,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    )
    investigation = session.get(Investigation, investigation.id)
    if investigation is None:
        raise ValueError("investigation no longer exists")
    job.status = "cancelled"
    job.finished_at = datetime.now(UTC)
    job.lease_owner = None
    job.lease_until = None
    investigation.status = "cancelled"
    investigation.stop_reason = {"code": "cancel_requested"}
    investigation.finished_at = datetime.now(UTC)
    session.commit()
    return True


def _record_model_failure(session: Session, run: ModelRun, exc: Exception) -> None:
    run.status = "failed"
    if isinstance(exc, ModelOutputError):
        run.input_tokens = exc.input_tokens
        run.output_tokens = exc.output_tokens
    run.error = {"type": type(exc).__name__, "message": str(exc)[:1000]}
    run.finished_at = datetime.now(UTC)
    session.commit()


def _required_target_context_action(investigation: Investigation) -> AgentAction:
    if investigation.target_kind == "flow":
        tool = "get_flow_context"
        arguments = {"target_id": int(investigation.target_key or "")}
    elif investigation.target_kind == "data_object":
        tool = "get_data_context"
        arguments = {"target_id": int(investigation.target_key or "")}
    elif investigation.target_kind == "fact":
        tool = "get_object_definition"
        arguments = {"stable_key": investigation.target_key}
    else:
        raise ModelOutputError("targeted investigation has an unsupported target")
    return AgentAction(
        type="action",
        rationale_summary="Controller-required target grounding after a premature final result.",
        tool=tool,
        arguments=arguments,
    )


def _known_keys(
    session: Session, investigation: Investigation
) -> tuple[set[str], dict[str, FactRelation]]:
    facts = set(
        session.scalars(
            select(FactObject.stable_key)
            .join(InputFact, InputFact.object_id == FactObject.id)
            .where(
                InputFact.input_id == investigation.input_id,
                FactObject.project_id == investigation.project_id,
            )
        )
    )
    relations = {
        item.relation_key: item
        for item in session.scalars(
            select(FactRelation).where(FactRelation.input_id == investigation.input_id)
        )
    }
    return facts, relations


def validate_investigation_result(
    session: Session,
    investigation: Investigation,
    result: InvestigationResult,
    *,
    max_claims: int,
    observed_evidence_ids: set[int],
    observed_fact_keys: set[str],
    observed_relation_keys: set[str],
    require_supported_answer: bool = False,
) -> None:
    if len(result.claims) > max_claims:
        raise ModelOutputError("investigation result exceeds the claim budget")
    if require_supported_answer and not result.claims:
        raise ModelOutputError("targeted investigation result has no claims")
    if require_supported_answer and not any(
        claim.support_level == "supported" for claim in result.claims
    ):
        raise ModelOutputError("targeted investigation result has no supported claim")
    facts, relations = _known_keys(session, investigation)
    for claim in result.claims:
        evidence_ids = set(claim.evidence_ids) | set(claim.counter_evidence_ids)
        if evidence_ids:
            existing = set(
                session.scalars(
                    select(Evidence.id).where(
                        Evidence.id.in_(evidence_ids),
                        Evidence.input_id == investigation.input_id,
                    )
                )
            )
            if existing != evidence_ids:
                raise ModelOutputError("investigation cited evidence outside the fixed input")
        if claim.support_level == "supported" and not claim.evidence_ids:
            raise ModelOutputError("supported investigation claim has no evidence")
        if not set(claim.evidence_ids).issubset(observed_evidence_ids):
            raise ModelOutputError("investigation cited evidence that was not observed")
        if not set(claim.counter_evidence_ids).issubset(observed_evidence_ids):
            raise ModelOutputError("investigation cited counter-evidence that was not observed")
        if not set(claim.fact_keys).issubset(facts):
            raise ModelOutputError("investigation cited facts outside the fixed input")
        if not set(claim.fact_keys).issubset(observed_fact_keys):
            raise ModelOutputError("investigation cited facts that were not observed")
        if not set(claim.relation_keys).issubset(relations):
            raise ModelOutputError("investigation cited relations outside the fixed input")
        if not set(claim.relation_keys).issubset(observed_relation_keys):
            raise ModelOutputError("investigation cited relations that were not observed")
        if claim.support_level == "supported" and any(
            relations[key].certainty in {"possible", "unknown"} for key in claim.relation_keys
        ):
            raise ModelOutputError("supported investigation claim relies on uncertain relations")
        folded = claim.statement.casefold()
        negated = any(term in folded for term in ("not ", "isn't", "is not", "不是", "并非"))
        if (
            not negated
            and any(term in folded for term in (" join", "join ", "sql join", "连接"))
            and any(term in folded for term in ("foreign key", " fk", "外键"))
        ):
            raise ModelOutputError("investigation claim equates a SQL join with a foreign key")


def _persist_result(
    session: Session,
    settings: Settings,
    investigation: Investigation,
    result: InvestigationResult,
    *,
    model_run_id: int | None,
    sequence: int,
    status: str,
    stop_reason: dict[str, Any],
    lease_owner: str,
    lease_attempt: int,
    observed_evidence_ids: set[int],
    observed_fact_keys: set[str],
    observed_relation_keys: set[str],
) -> None:
    validate_investigation_result(
        session,
        investigation,
        result,
        max_claims=int(investigation.budget["max_claims"]),
        observed_evidence_ids=observed_evidence_ids,
        observed_fact_keys=observed_fact_keys,
        observed_relation_keys=observed_relation_keys,
        require_supported_answer=status == "succeeded" and investigation.target_kind is not None,
    )
    require_job_fence(
        session,
        job_id=investigation.job_id,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    )
    result_data = result.model_dump(mode="json")
    artifact = ArtifactStore(settings.artifact_root).put_bytes(
        session,
        project_id=investigation.project_id,
        artifact_kind="investigation_result",
        content=canonical_json(result_data),
        media_type="application/json",
    )
    session.add(
        InvestigationStep(
            investigation_id=investigation.id,
            sequence=sequence,
            model_run_id=model_run_id,
            action_kind="final",
            item_count=len(result.claims),
            truncated=False,
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
        )
    )
    for index, claim in enumerate(result.claims, start=1):
        row = InvestigationClaim(
            investigation_id=investigation.id,
            sequence=index,
            claim_kind=claim.claim_kind,
            statement=claim.statement,
            statement_hash=hashlib.sha256(claim.statement.encode()).hexdigest(),
            support_level=claim.support_level,
            fact_keys=claim.fact_keys,
            relation_keys=claim.relation_keys,
            counter_evidence_ids=claim.counter_evidence_ids,
            limitations=claim.limitations,
        )
        session.add(row)
        session.flush()
        for evidence_id in sorted(set(claim.evidence_ids)):
            session.add(InvestigationClaimEvidence(claim_id=row.id, evidence_id=evidence_id))
    investigation.result_artifact_id = artifact.id
    investigation.result_sha256 = artifact.sha256
    investigation.status = status
    investigation.stop_reason = stop_reason
    investigation.finished_at = datetime.now(UTC)
    job = require_job_fence(
        session,
        job_id=investigation.job_id,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    )
    job.status = "succeeded"
    job.progress = {
        **(job.progress or {}),
        "stage": "completed",
        "completed_units": sequence,
        "total_units": sequence,
        "message": "Investigation completed",
    }
    job.finished_at = datetime.now(UTC)
    job.lease_owner = None
    job.lease_until = None
    session.commit()


def _finish_without_result(
    session: Session,
    settings: Settings,
    investigation: Investigation,
    *,
    sequence: int,
    status: str,
    code: str,
    lease_owner: str,
    lease_attempt: int,
    observed_evidence_ids: set[int],
    observed_fact_keys: set[str],
    observed_relation_keys: set[str],
) -> None:
    result = InvestigationResult(
        summary="The investigation ended before a supported conclusion was produced.",
        claims=[],
        open_questions=[investigation.question],
        limitations=[f"Investigation stopped: {code}."],
    )
    _persist_result(
        session,
        settings,
        investigation,
        result,
        model_run_id=None,
        sequence=sequence,
        status=status,
        stop_reason={"code": code},
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
        observed_evidence_ids=observed_evidence_ids,
        observed_fact_keys=observed_fact_keys,
        observed_relation_keys=observed_relation_keys,
    )


def _collect_observed_references(
    value: Any,
    evidence_ids: set[int],
    fact_keys: set[str],
    relation_keys: set[str],
    *,
    evidence_context: bool = False,
) -> None:
    if isinstance(value, dict):
        evidence_id = value.get("evidence_id")
        if isinstance(evidence_id, int):
            evidence_ids.add(evidence_id)
        stable_key = value.get("stable_key")
        if isinstance(stable_key, str):
            fact_keys.add(stable_key)
        relation_key = value.get("relation_key")
        if isinstance(relation_key, str):
            relation_keys.add(relation_key)
        if evidence_context and isinstance(value.get("id"), int):
            evidence_ids.add(value["id"])
        for key, item in value.items():
            _collect_observed_references(
                item,
                evidence_ids,
                fact_keys,
                relation_keys,
                evidence_context=key in {"evidence", "evidence_ids"},
            )
    elif isinstance(value, list):
        for item in value:
            if evidence_context and isinstance(item, int):
                evidence_ids.add(item)
            _collect_observed_references(
                item,
                evidence_ids,
                fact_keys,
                relation_keys,
                evidence_context=evidence_context,
            )


def _resume_history(
    session: Session,
    settings: Settings,
    investigation: Investigation,
) -> tuple[
    list[dict[str, Any]],
    int,
    int,
    int,
    int,
    str | None,
    set[int],
    set[str],
    set[str],
]:
    history: list[dict[str, Any]] = []
    total_observation_bytes = 0
    previous_action_hash: str | None = None
    observed_evidence_ids: set[int] = set()
    observed_fact_keys: set[str] = set()
    observed_relation_keys: set[str] = set()
    steps = list(
        session.scalars(
            select(InvestigationStep)
            .where(
                InvestigationStep.investigation_id == investigation.id,
                InvestigationStep.action_kind == "tool",
            )
            .order_by(InvestigationStep.sequence)
        )
    )
    store = ArtifactStore(settings.artifact_root)
    for step in steps:
        artifact = (
            session.get(Artifact, step.observation_artifact_id)
            if step.observation_artifact_id is not None
            else None
        )
        if artifact is None or artifact.project_id != investigation.project_id:
            raise ValueError("persisted investigation observation is unavailable")
        raw = store.read(artifact)
        observation = json.loads(raw)
        total_observation_bytes += len(raw)
        arguments = dict(step.arguments or {})
        history.append(
            {
                "sequence": step.sequence,
                "tool": step.tool_name,
                "arguments": arguments,
                "observation": observation,
            }
        )
        previous_action_hash = content_hash({"tool": step.tool_name, "arguments": arguments})
        _collect_observed_references(
            observation,
            observed_evidence_ids,
            observed_fact_keys,
            observed_relation_keys,
        )
    token_totals = session.execute(
        select(
            func.coalesce(func.sum(ModelRun.input_tokens), 0),
            func.coalesce(func.sum(ModelRun.output_tokens), 0),
        ).where(ModelRun.job_id == investigation.job_id)
    ).one()
    return (
        history,
        len(steps) + 1,
        int(token_totals[0]),
        int(token_totals[1]),
        total_observation_bytes,
        previous_action_hash,
        observed_evidence_ids,
        observed_fact_keys,
        observed_relation_keys,
    )


def process_investigation_job(
    session: Session,
    settings: Settings,
    job: AnalysisJob,
    *,
    lease_owner: str,
    lease_attempt: int,
) -> None:
    investigation = session.scalar(select(Investigation).where(Investigation.job_id == job.id))
    if investigation is None:
        raise ValueError("investigation job has no investigation")
    if investigation.input_id != job.input_id:
        raise ValueError("investigation input does not match its job")
    if _cancelled(
        session,
        investigation,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    investigation.status = "running"
    investigation.started_at = investigation.started_at or datetime.now(UTC)
    job.progress = {
        **(job.progress or {}),
        "stage": "deciding",
        "completed_units": 0,
        "total_units": investigation.budget["max_steps"],
        "message": "Investigating published knowledge",
    }
    session.commit()

    stale_runs = list(
        session.scalars(
            select(ModelRun).where(
                ModelRun.job_id == job.id,
                ModelRun.status == "running",
            )
        )
    )
    for stale_run in stale_runs:
        stale_run.status = "discarded"
        stale_run.error = {
            "type": "WorkerTakeover",
            "message": "incomplete model call was discarded during worker takeover",
        }
        stale_run.finished_at = datetime.now(UTC)
    session.commit()
    (
        history,
        start_sequence,
        total_input_tokens,
        total_output_tokens,
        total_observation_bytes,
        previous_action_hash,
        observed_evidence_ids,
        observed_fact_keys,
        observed_relation_keys,
    ) = _resume_history(session, settings, investigation)
    started = investigation.started_at or datetime.now(UTC)
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    client = _client(settings)
    try:
        for sequence in range(start_sequence, int(investigation.budget["max_steps"]) + 1):
            if _cancelled(
                session,
                investigation,
                lease_owner=lease_owner,
                lease_attempt=lease_attempt,
            ):
                return
            elapsed_seconds = (datetime.now(UTC) - started).total_seconds()
            remaining_seconds = int(investigation.budget["max_seconds"]) - elapsed_seconds
            if remaining_seconds <= 0:
                _finish_without_result(
                    session,
                    settings,
                    investigation,
                    sequence=sequence,
                    status="partial" if history else "exhausted",
                    code="time_budget_exhausted",
                    lease_owner=lease_owner,
                    lease_attempt=lease_attempt,
                    observed_evidence_ids=observed_evidence_ids,
                    observed_fact_keys=observed_fact_keys,
                    observed_relation_keys=observed_relation_keys,
                )
                return
            context = {
                "analysis_input_id": investigation.input_id,
                "publication_id": investigation.publication_id,
                "investigation_kind": investigation.investigation_kind,
                "question": investigation.question,
                "target": {
                    "kind": investigation.target_kind,
                    "key": investigation.target_key,
                },
                "step": sequence,
                "max_steps": investigation.budget["max_steps"],
                "remaining_seconds": max(1, int(remaining_seconds)),
                "tools": [
                    "get_flow_context",
                    "get_data_context",
                    "get_object_definition",
                    "read_source",
                    "find_usage",
                    "query_analysis",
                    "compare_publications",
                ],
                "history": history,
            }
            run = ModelRun(
                job_id=job.id,
                input_id=investigation.input_id,
                target_key=f"investigation:{investigation.id}",
                task_type="react_decision",
                provider="openai-compatible",
                model=settings.model_name or "unknown",
                config_revision=POLICY_VERSION,
                status="running",
                started_at=datetime.now(UTC),
            )
            session.add(run)
            session.commit()
            try:
                response = client.decide(context)
                require_job_fence(
                    session,
                    job_id=job.id,
                    lease_owner=lease_owner,
                    lease_attempt=lease_attempt,
                )
                run.input_tokens = response.usage.input_tokens
                run.output_tokens = response.usage.output_tokens
                fresh_job = read_job_fence(
                    session,
                    job_id=job.id,
                    lease_owner=lease_owner,
                    lease_attempt=lease_attempt,
                )
                if fresh_job.cancel_requested:
                    run.status = "discarded"
                    run.error = {
                        "type": "CancelledResult",
                        "message": "model result arrived after cancellation",
                    }
                    run.finished_at = datetime.now(UTC)
                    session.commit()
                    _cancelled(
                        session,
                        investigation,
                        lease_owner=lease_owner,
                        lease_attempt=lease_attempt,
                    )
                    return
                total_input_tokens += response.usage.input_tokens or 0
                total_output_tokens += response.usage.output_tokens or 0
                if total_input_tokens > int(
                    investigation.budget["max_input_tokens"]
                ) or total_output_tokens > int(investigation.budget["max_output_tokens"]):
                    run.status = "discarded"
                    run.error = {
                        "type": "BudgetExceeded",
                        "message": "investigation token budget exhausted",
                    }
                    run.finished_at = datetime.now(UTC)
                    session.commit()
                    _finish_without_result(
                        session,
                        settings,
                        investigation,
                        sequence=sequence,
                        status="partial" if history else "exhausted",
                        code="token_budget_exhausted",
                        lease_owner=lease_owner,
                        lease_attempt=lease_attempt,
                        observed_evidence_ids=observed_evidence_ids,
                        observed_fact_keys=observed_fact_keys,
                        observed_relation_keys=observed_relation_keys,
                    )
                    return
            except Exception as exc:
                try:
                    require_job_fence(
                        session,
                        job_id=job.id,
                        lease_owner=lease_owner,
                        lease_attempt=lease_attempt,
                    )
                except JobFenceLost:
                    session.rollback()
                    raise
                _record_model_failure(session, run, exc)
                raise
            if (datetime.now(UTC) - started).total_seconds() > int(
                investigation.budget["max_seconds"]
            ):
                run.status = "discarded"
                run.finished_at = datetime.now(UTC)
                session.commit()
                _finish_without_result(
                    session,
                    settings,
                    investigation,
                    sequence=sequence,
                    status="partial" if history else "exhausted",
                    code="time_budget_exhausted",
                    lease_owner=lease_owner,
                    lease_attempt=lease_attempt,
                    observed_evidence_ids=observed_evidence_ids,
                    observed_fact_keys=observed_fact_keys,
                    observed_relation_keys=observed_relation_keys,
                )
                return
            run.status = "succeeded"
            run.finished_at = datetime.now(UTC)
            decision = response.decision
            if isinstance(decision, AgentFinal):
                if investigation.target_kind is not None and not history:
                    run.status = "discarded"
                    run.error = {
                        "type": "PrematureFinal",
                        "message": "controller required target context before accepting a final",
                    }
                    decision = _required_target_context_action(investigation)
                else:
                    result_data = decision.result.model_dump(mode="json")
                    run.result_artifact_id = (
                        ArtifactStore(settings.artifact_root)
                        .put_bytes(
                            session,
                            project_id=investigation.project_id,
                            artifact_kind="investigation_decision",
                            content=canonical_json(result_data),
                            media_type="application/json",
                        )
                        .id
                    )
                    try:
                        _persist_result(
                            session,
                            settings,
                            investigation,
                            decision.result,
                            model_run_id=run.id,
                            sequence=sequence,
                            status="succeeded",
                            stop_reason={"code": "completed"},
                            lease_owner=lease_owner,
                            lease_attempt=lease_attempt,
                            observed_evidence_ids=observed_evidence_ids,
                            observed_fact_keys=observed_fact_keys,
                            observed_relation_keys=observed_relation_keys,
                        )
                    except Exception as exc:
                        session.rollback()
                        failed_run = session.get(ModelRun, run.id)
                        if failed_run is not None:
                            _record_model_failure(session, failed_run, exc)
                        raise
                    return
            if not isinstance(decision, AgentAction):
                raise ModelOutputError("unknown investigation decision")
            try:
                normalized_arguments = normalize_tool_arguments(decision.tool, decision.arguments)
                argument_error: str | None = None
            except InvestigationToolError as exc:
                normalized_arguments = {}
                argument_error = str(exc)
            normalized_action = {
                "tool": decision.tool,
                "arguments": normalized_arguments,
                "invalid": argument_error is not None,
            }
            action_hash = content_hash(normalized_action)
            if action_hash == previous_action_hash:
                run.error = {"type": "RepeatedAction", "message": "identical consecutive action"}
                session.commit()
                _finish_without_result(
                    session,
                    settings,
                    investigation,
                    sequence=sequence,
                    status="partial" if history else "exhausted",
                    code="repeated_action",
                    lease_owner=lease_owner,
                    lease_attempt=lease_attempt,
                    observed_evidence_ids=observed_evidence_ids,
                    observed_fact_keys=observed_fact_keys,
                    observed_relation_keys=observed_relation_keys,
                )
                return
            previous_action_hash = action_hash
            step_started = datetime.now(UTC)
            require_job_fence(
                session,
                job_id=job.id,
                lease_owner=lease_owner,
                lease_attempt=lease_attempt,
            )
            if argument_error is None:
                observation = execute_investigation_tool(
                    session,
                    settings,
                    investigation,
                    decision.tool,
                    normalized_arguments,
                )
                observation_payload = observation.payload
                item_count = observation.item_count
                truncated = observation.truncated
            else:
                observation_payload = {
                    "tool": decision.tool,
                    "status": "failed",
                    "items": [],
                    "limitations": [argument_error],
                }
                item_count = 0
                truncated = False
            if _cancelled(
                session,
                investigation,
                lease_owner=lease_owner,
                lease_attempt=lease_attempt,
            ):
                return
            require_job_fence(
                session,
                job_id=job.id,
                lease_owner=lease_owner,
                lease_attempt=lease_attempt,
            )
            observation_bytes = canonical_json(observation_payload)
            total_observation_bytes += len(observation_bytes)
            if total_observation_bytes > int(investigation.budget["max_total_observation_bytes"]):
                _finish_without_result(
                    session,
                    settings,
                    investigation,
                    sequence=sequence,
                    status="partial" if history else "exhausted",
                    code="observation_budget_exhausted",
                    lease_owner=lease_owner,
                    lease_attempt=lease_attempt,
                    observed_evidence_ids=observed_evidence_ids,
                    observed_fact_keys=observed_fact_keys,
                    observed_relation_keys=observed_relation_keys,
                )
                return
            artifact = ArtifactStore(settings.artifact_root).put_bytes(
                session,
                project_id=investigation.project_id,
                artifact_kind="investigation_observation",
                content=observation_bytes,
                media_type="application/json",
            )
            session.add(
                InvestigationStep(
                    investigation_id=investigation.id,
                    sequence=sequence,
                    model_run_id=run.id,
                    action_kind="tool",
                    rationale_summary=decision.rationale_summary,
                    tool_name=decision.tool,
                    arguments=normalized_arguments,
                    arguments_sha256=content_hash(normalized_arguments),
                    observation_artifact_id=artifact.id,
                    observation_sha256=artifact.sha256,
                    item_count=item_count,
                    truncated=truncated,
                    started_at=step_started,
                    finished_at=datetime.now(UTC),
                )
            )
            job.progress = {
                **(job.progress or {}),
                "stage": "observing",
                "completed_units": sequence,
                "total_units": investigation.budget["max_steps"],
                "message": f"Completed {decision.tool}",
            }
            history.append(
                {
                    "sequence": sequence,
                    "tool": decision.tool,
                    "arguments": normalized_arguments,
                    "observation": observation_payload,
                }
            )
            _collect_observed_references(
                observation_payload,
                observed_evidence_ids,
                observed_fact_keys,
                observed_relation_keys,
            )
            session.commit()
        _finish_without_result(
            session,
            settings,
            investigation,
            sequence=int(investigation.budget["max_steps"]) + 1,
            status="partial" if history else "exhausted",
            code="step_budget_exhausted",
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
            observed_evidence_ids=observed_evidence_ids,
            observed_fact_keys=observed_fact_keys,
            observed_relation_keys=observed_relation_keys,
        )
    finally:
        client.close()


def apply_refinement_document(
    session: Session,
    settings: Settings,
    *,
    investigation_id: int,
    job: AnalysisJob,
    payload: dict[str, Any],
    target_kind: str,
    target_id: int,
    lease_owner: str,
    lease_attempt: int,
) -> dict[str, Any]:
    investigation = session.get(Investigation, investigation_id)
    if (
        investigation is None
        or investigation.project_id != job.project_id
        or investigation.input_id != job.input_id
        or investigation.investigation_kind != "refinement"
        or investigation.status != "succeeded"
        or investigation.result_artifact_id is None
    ):
        raise ValueError("refinement investigation is not applicable")
    if investigation.target_kind != target_kind or investigation.target_key != str(target_id):
        raise ValueError("refinement target does not match the investigation")
    artifact = session.get(Artifact, investigation.result_artifact_id)
    if artifact is None or artifact.project_id != job.project_id:
        raise ValueError("refinement result artifact is unavailable")
    result = InvestigationResult.model_validate_json(
        ArtifactStore(settings.artifact_root).read(artifact)
    )
    support_mapping = {
        "supported": "supported",
        "possible": "inferred",
        "unknown": "unknown",
        "contradicted": "unknown",
    }
    explanation = ExplanationResult(
        title=result.title or str(payload.get("title") or "Refined explanation"),
        summary=result.summary,
        completion_meaning=(
            result.completion_meaning
            if target_kind == "flow"
            else result.completion_meaning or payload.get("completion_meaning")
        ),
        claims=[
            ExplanationClaim(
                kind=claim.claim_kind,
                text=claim.statement,
                support_level=support_mapping[claim.support_level],
                evidence_ids=claim.evidence_ids,
            )
            for claim in result.claims
        ],
        limitations=[*result.limitations, *result.open_questions],
    )
    evidence_ids = sorted(
        {evidence_id for claim in explanation.claims for evidence_id in claim.evidence_ids}
    )
    context = {
        "analysis_input_id": investigation.input_id,
        "target_kind": target_kind,
        "target_id": target_id,
        "target": payload,
        "evidence_ids": evidence_ids,
        "required_evidence_ids": required_evidence_ids(payload),
        "evidence": [],
    }
    validate_explanation_semantics(explanation, context)
    require_job_fence(
        session,
        job_id=job.id,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    )
    final_run = session.scalar(
        select(ModelRun)
        .where(
            ModelRun.job_id == investigation.job_id,
            ModelRun.status == "succeeded",
        )
        .order_by(ModelRun.id.desc())
    )
    if final_run is None:
        raise ValueError("refinement investigation has no successful model result")
    return persist_validated_understanding(
        session,
        ArtifactStore(settings.artifact_root),
        project_id=job.project_id,
        input_id=investigation.input_id,
        target_kind=target_kind,
        target_id=target_id,
        payload=payload,
        result=explanation,
        model_run_id=final_run.id,
    )
