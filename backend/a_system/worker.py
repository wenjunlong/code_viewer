from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.orm import Session

from . import __version__
from .analysis import (
    AnalysisSummary,
    analyze_repository,
    bind_repository_database_facts,
    canonical_hash,
    store_database_capture,
)
from .artifacts import ArtifactStore
from .capabilities import unsupported_capabilities
from .config import Settings, get_settings
from .database import SessionLocal, initialize_database
from .database_capture import MetadataCapture, capture_postgresql_metadata
from .errors import AppError
from .graph_projection import build_graph_documents
from .investigations import apply_refinement_document, process_investigation_job
from .job_fencing import read_job_fence, require_job_fence
from .models import (
    AnalysisInput,
    AnalysisJob,
    DatabaseConnection,
    InputUnderstanding,
    Investigation,
    ModelRun,
    Project,
    ProjectState,
    Publication,
    ReadDocument,
    Repository,
    RepositorySnapshot,
    UnderstandingNode,
    UnderstandingVersion,
    WorkerHeartbeat,
)
from .observability import configure_logging, log_event
from .presentation import (
    build_understanding_map,
    ranked_overview_items,
    understanding_candidates,
)
from .publishing import publish, stage_document
from .snapshots import SnapshotResult, capture_snapshot
from .source_adapters import localized_diagnostic
from .source_adapters import registry as source_adapter_registry
from .understanding import generate_document_understanding, understanding_target_key


def _utcnow() -> datetime:
    return datetime.now(UTC)


ANALYSIS_CONTRACT_REVISION = 9
REUSABLE_DOCUMENT_KINDS = {
    "overview",
    "source_index",
    "data_index",
    "flow_index",
    "graph_index",
    "changes",
}


def _worker_capabilities() -> list[str]:
    adapter_keys = [item.key for item in source_adapter_registry.builtin_registry().capabilities]
    return [
        "git_snapshot",
        "source_facts",
        *adapter_keys,
        "postgresql_metadata",
        "bounded_investigation",
    ]


def _analysis_packages() -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                source.removeprefix("package:")
                for tool in source_adapter_registry.builtin_registry().tools
                for source in (tool.version_source, *tool.signature_sources)
                if source.startswith("package:")
            }
        )
    )


PUBLIC_FAILURE_MESSAGES = {
    "configured repository path must be the Git worktree root",
    "repository must have at least one commit",
    "worktree kept changing while the snapshot was being captured",
    "staged documents reference missing evidence",
    "staged documents reference evidence from another analysis input",
    "staged documents reference evidence from another project",
    "staged documents reference objects from another project",
    "staged documents reference objects from another analysis input",
    "analysis job was superseded by a newer target",
    "job input is no longer the project target",
    "publication changed before detail generation started",
}


def _public_failure_message(exc: Exception) -> str:
    message = str(exc)
    if message in PUBLIC_FAILURE_MESSAGES:
        return message
    if message.startswith("database metadata capture was incomplete;"):
        return "database metadata capture was incomplete; current publication was preserved"
    return "Analysis failed; see the worker log for the error type"


def _analysis_signature() -> dict[str, object]:
    packages: dict[str, str | None] = {}
    for package in _analysis_packages():
        try:
            packages[package] = version(package)
        except PackageNotFoundError:
            packages[package] = None
    return {
        "contract_revision": ANALYSIS_CONTRACT_REVISION,
        "application_version": __version__,
        "packages": packages,
        "tools": {
            tool.key: _tool_version(tool.version_source, packages)
            for tool in source_adapter_registry.builtin_registry().tools
        },
    }


def _tool_version(version_source: str, packages: dict[str, object]) -> str:
    if version_source == "application":
        return __version__
    if version_source == "python":
        return f"{sys.version_info.major}.{sys.version_info.minor}"
    if version_source.startswith("package:"):
        value = packages.get(version_source.removeprefix("package:"))
        return str(value or "unavailable")
    return "unavailable"


def _git_version() -> str:
    result = subprocess.run(
        ["git", "--version"],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result.stdout.strip()


def _tool_result(
    *,
    tool: str,
    version: str,
    input_hash: str,
    status: str,
    completed_scopes: list[str],
    failed_scopes: list[str],
) -> dict[str, object]:
    return {
        "tool": tool,
        "version": version,
        "input_hash": input_hash,
        "status": status,
        "completed_scopes": completed_scopes,
        "failed_scopes": failed_scopes,
    }


def _record_tool_runs(
    session: Session,
    job: AnalysisJob,
    tool_runs: list[dict[str, object]],
    *,
    commit: bool = False,
) -> None:
    job.progress = {**(job.progress or {}), "tool_runs": tool_runs}
    if commit:
        session.commit()


def _analysis_options(
    settings: Settings,
    *,
    generate_core_understanding: bool,
) -> dict[str, object]:
    provider_hash = None
    if settings.model_base_url:
        provider_hash = hashlib.sha256(settings.model_base_url.encode()).hexdigest()
    return {
        "generate_core_understanding": generate_core_understanding,
        "model": {
            "configured": bool(settings.model_base_url and settings.model_name),
            "provider_hash": provider_hash,
            "name": settings.model_name,
            "max_tasks": settings.model_max_tasks,
            "max_input_tokens": settings.model_max_input_tokens,
            "timeout_seconds": settings.model_timeout_seconds,
        },
    }


def _record_heartbeat(
    session: Session,
    *,
    worker_id: str,
    current_job_id: int | None,
) -> None:
    now = _utcnow()
    heartbeat = session.get(WorkerHeartbeat, worker_id)
    if heartbeat is None:
        heartbeat = WorkerHeartbeat(
            worker_id=worker_id,
            version=__version__,
            capabilities=_worker_capabilities(),
            current_job_id=current_job_id,
            started_at=now,
            heartbeat_at=now,
        )
        session.add(heartbeat)
    else:
        heartbeat.version = __version__
        heartbeat.capabilities = _worker_capabilities()
        heartbeat.current_job_id = current_job_id
        heartbeat.heartbeat_at = now


class LeaseKeeper:
    def __init__(
        self,
        *,
        session_factory,
        settings: Settings,
        worker_id: str,
        job_id: int,
        lease_attempt: int,
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.worker_id = worker_id
        self.job_id = job_id
        self.lease_attempt = lease_attempt
        self.interval = min(30.0, max(5.0, settings.worker_lease_seconds / 3))
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name=f"a-system-lease-{job_id}",
            daemon=True,
        )

    def _renew(self) -> bool:
        now = _utcnow()
        try:
            with self.session_factory.begin() as session:
                result = session.execute(
                    update(AnalysisJob)
                    .where(
                        AnalysisJob.id == self.job_id,
                        AnalysisJob.status == "running",
                        AnalysisJob.lease_owner == self.worker_id,
                        AnalysisJob.attempt == self.lease_attempt,
                        AnalysisJob.lease_until >= now,
                    )
                    .values(lease_until=now + timedelta(seconds=self.settings.worker_lease_seconds))
                )
                _record_heartbeat(
                    session,
                    worker_id=self.worker_id,
                    current_job_id=self.job_id,
                )
                return bool(result.rowcount)
        except Exception:
            # A transient heartbeat failure must not kill the analysis. The next interval retries;
            # if the database stays unavailable, the lease expires and another worker can recover.
            return True

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            if not self._renew():
                return

    def __enter__(self) -> LeaseKeeper:
        self._renew()
        self._thread.start()
        return self

    def __exit__(self, _exc_type, _exc, _traceback) -> None:  # type: ignore[no-untyped-def]
        self._stop.set()
        self._thread.join(timeout=self.interval + 1)
        try:
            with self.session_factory.begin() as session:
                _record_heartbeat(
                    session,
                    worker_id=self.worker_id,
                    current_job_id=None,
                )
        except Exception:
            pass


def claim_job(session: Session, settings: Settings, worker_id: str) -> AnalysisJob | None:
    now = _utcnow()
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(1094931537)"))
    active = session.scalar(
        select(func.count())
        .select_from(AnalysisJob)
        .where(
            AnalysisJob.status == "running",
            AnalysisJob.lease_until >= now,
        )
    )
    if (active or 0) >= settings.max_active_jobs:
        session.rollback()
        return None
    active_investigations = session.scalar(
        select(func.count())
        .select_from(AnalysisJob)
        .where(
            AnalysisJob.status == "running",
            AnalysisJob.lease_until >= now,
            AnalysisJob.job_kind == "investigate",
        )
    )
    running_projects = select(AnalysisJob.project_id).where(
        AnalysisJob.status == "running",
        AnalysisJob.lease_until >= now,
    )
    statement = select(AnalysisJob).where(
        or_(
            and_(
                AnalysisJob.status == "queued",
                AnalysisJob.project_id.not_in(running_projects),
            ),
            (AnalysisJob.status == "running") & (AnalysisJob.lease_until < now),
        )
    )
    if (active_investigations or 0) >= max(0, settings.max_active_jobs - 1):
        statement = statement.where(AnalysisJob.job_kind != "investigate")
    statement = statement.order_by(AnalysisJob.priority, AnalysisJob.created_at).limit(1)
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        statement = statement.with_for_update(skip_locked=True)
    job = session.scalar(statement)
    if job is None:
        session.rollback()
        return None
    job.status = "running"
    job.lease_owner = worker_id
    job.lease_until = now + timedelta(seconds=settings.worker_lease_seconds)
    job.attempt += 1
    job.started_at = job.started_at or now
    session.commit()
    return job


def _set_progress(session: Session, job: AnalysisJob, stage: str, message: str) -> None:
    progress: dict[str, object] = {
        **(job.progress or {}),
        "stage": stage,
        "completed_units": 0,
        "total_units": None,
        "message": message,
    }
    job.progress = progress
    session.commit()


def _cancel_at_boundary(
    session: Session,
    job: AnalysisJob,
    *,
    lease_owner: str,
    lease_attempt: int,
) -> bool:
    fresh = read_job_fence(
        session,
        job_id=job.id,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    )
    if not fresh.cancel_requested:
        return False
    fresh = require_job_fence(
        session,
        job_id=job.id,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    )
    if not fresh.cancel_requested:
        return False
    fresh.status = "cancelled"
    fresh.finished_at = _utcnow()
    fresh.lease_owner = None
    fresh.lease_until = None
    session.commit()
    return True


def _input_fingerprint(
    project: Project,
    branch_key: str,
    snapshots: list[tuple[Repository, SnapshotResult]],
    database_results: list[tuple[DatabaseConnection, MetadataCapture | None, str | None]],
    analysis_options: dict[str, object],
) -> tuple[str, dict[str, object]]:
    connection_names = {connection.id: connection.name for connection, _, _ in database_results}
    config = {
        "project_revision": project.config_revision,
        "branch_key": branch_key,
        "analysis_signature": _analysis_signature(),
        "analysis_options": analysis_options,
        "repositories": [
            {
                "name": repository.name,
                "revision": repository.config_revision,
                "tree_oid": snapshot.tree_oid,
                "database_connection": connection_names.get(repository.database_connection_id),
            }
            for repository, snapshot in sorted(snapshots, key=lambda item: item[0].name)
        ],
        "databases": [
            {
                "name": connection.name,
                "revision": connection.config_revision,
                "capture_hash": (
                    hashlib.sha256(capture.raw_bytes()).hexdigest() if capture else None
                ),
                "failure": failure,
            }
            for connection, capture, failure in sorted(
                database_results, key=lambda item: item[0].name
            )
        ],
    }
    raw = json.dumps(config, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest(), config


def _reusable_current_publication(
    session: Session,
    *,
    state: ProjectState,
    analysis_input: AnalysisInput,
) -> Publication | None:
    if analysis_input.state != "published" or state.current_publication_id is None:
        return None
    publication = session.get(Publication, state.current_publication_id)
    if publication is None or publication.input_id != analysis_input.id:
        return None
    rows = list(
        session.scalars(select(ReadDocument).where(ReadDocument.publication_id == publication.id))
    )
    document_kinds = {row.document_kind for row in rows}
    if not REUSABLE_DOCUMENT_KINDS <= document_kinds:
        return None
    documents = {(row.document_kind, row.document_key): row for row in rows}
    for index_kind, detail_kind in (("data_index", "data_object"), ("flow_index", "flow")):
        index = documents.get((index_kind, "main"))
        if index is None or not isinstance(index.payload.get("items"), list):
            return None
        for item in index.payload["items"]:
            if not isinstance(item, dict) or not isinstance(item.get("id"), int):
                return None
            if (detail_kind, str(item["id"])) not in documents:
                return None
    graph_index = documents.get(("graph_index", "main"))
    if graph_index is None or not isinstance(graph_index.payload.get("items"), list):
        return None
    for item in graph_index.payload["items"]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            return None
        if ("graph", item["id"]) not in documents:
            return None
    return publication


def _publish_identical_input(
    session: Session,
    *,
    job: AnalysisJob,
    base: Publication,
    lease_owner: str,
    lease_attempt: int,
) -> None:
    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    stage_document(
        session,
        job_id=job.id,
        document_kind="changes",
        document_key="main",
        payload={
            "base_publication_sequence": base.sequence,
            "items": [],
            "summary": "No deterministic changes; reused the identical analysis input.",
        },
    )
    job.progress = {**(job.progress or {}), "analysis_mode": "identical_input_reuse"}
    session.commit()
    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    _set_progress(session, job, "publish", "Publishing reused analysis documents")
    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    _publish_with_observation(
        session,
        job_id=job.id,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    )


def _publish_with_observation(
    session: Session,
    *,
    job_id: int,
    lease_owner: str,
    lease_attempt: int,
) -> Publication:
    started = time.perf_counter()
    log_event("publication_started", job_id=job_id)
    try:
        publication = publish(
            session,
            job_id=job_id,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
        )
    except Exception:
        log_event(
            "publication_finished",
            job_id=job_id,
            status="failed",
            duration_ms=round((time.perf_counter() - started) * 1000, 6),
        )
        raise
    log_event(
        "publication_finished",
        job_id=job_id,
        publication_id=publication.id,
        status="succeeded",
        duration_ms=round((time.perf_counter() - started) * 1000, 6),
    )
    return publication


def _merge_summaries(items: list[AnalysisSummary]) -> AnalysisSummary:
    result = AnalysisSummary()
    for item in items:
        result.files += item.files
        result.mapper_statements += item.mapper_statements
        result.source_items.extend(item.source_items)
        result.data_items.extend(item.data_items)
        result.flow_items.extend(item.flow_items)
        for limitation in item.limitations:
            if limitation not in result.limitations:
                result.limitations.append(localized_diagnostic(limitation))
    return result


def _evidence_id(payload: dict[str, object]) -> int | None:
    evidence = payload.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        return None
    first = evidence[0]
    return first.get("id") if isinstance(first, dict) and isinstance(first.get("id"), int) else None


def _deterministic_page(payload: dict[str, object]) -> dict[str, object]:
    generated_keys = {
        "summary",
        "purpose",
        "completion_meaning",
        "understanding_status",
        "explanation",
    }

    def clean(value: object, *, evidence: bool = False) -> object:
        if isinstance(value, dict):
            return {
                key: clean(item, evidence=evidence or key == "evidence")
                for key, item in value.items()
                if not (evidence and key == "id")
            }
        if isinstance(value, list):
            return [clean(item, evidence=evidence) for item in value]
        return value

    return {
        key: clean(value, evidence=key == "evidence")
        for key, value in payload.items()
        if key not in generated_keys
    }


def _prepare_changes(
    session: Session,
    *,
    state: ProjectState,
    input_id: int,
    summary: AnalysisSummary,
) -> dict[str, object]:
    if state.current_publication_id is None:
        return {
            "base_publication_sequence": None,
            "items": [],
            "summary": "Initial source snapshot",
        }
    base = session.get(Publication, state.current_publication_id)
    if base is None:
        raise ValueError("current publication does not exist")
    old_documents = {
        (item.document_kind, item.document_key): item.payload
        for item in session.scalars(
            select(ReadDocument).where(
                ReadDocument.publication_id == base.id,
                ReadDocument.document_kind.in_(("data_object", "flow")),
            )
        )
    }
    new_documents: dict[tuple[str, str], dict[str, object]] = {
        ("data_object", str(item["id"])): item["detail"] for item in summary.data_items
    }
    new_documents.update({("flow", str(item["id"])): item["detail"] for item in summary.flow_items})
    items: list[dict[str, object]] = []
    all_keys = sorted(set(old_documents) | set(new_documents))
    for kind, key in all_keys:
        old = old_documents.get((kind, key))
        new = new_documents.get((kind, key))
        target_id = int(key)
        if old is None and new is not None:
            label = new.get("qualified_name") or new.get("title") or key
            items.append(
                {
                    "target_kind": kind,
                    "target_id": target_id,
                    "change_kind": "added",
                    "description": f"{label} was added.",
                    "new_evidence_id": _evidence_id(new),
                }
            )
            continue
        if new is None and old is not None:
            label = old.get("qualified_name") or old.get("title") or key
            items.append(
                {
                    "target_kind": kind,
                    "target_id": target_id,
                    "change_kind": "removed",
                    "description": f"{label} was removed.",
                    "old_evidence_id": _evidence_id(old),
                }
            )
            continue
        if (
            old is None
            or new is None
            or canonical_hash(_deterministic_page(old)) == canonical_hash(_deterministic_page(new))
        ):
            continue
        specific_change = False
        if kind == "data_object":
            old_constraints = {
                str(item.get("name")): item
                for item in old.get("constraints", [])
                if isinstance(item, dict) and item.get("name")
            }
            new_constraints = {
                str(item.get("name")): item
                for item in new.get("constraints", [])
                if isinstance(item, dict) and item.get("name")
            }
            qualified_name = new.get("qualified_name") or old.get("qualified_name") or key
            for name in sorted(old_constraints.keys() - new_constraints.keys()):
                specific_change = True
                items.append(
                    {
                        "target_kind": kind,
                        "target_id": target_id,
                        "change_kind": "removed",
                        "description": f"Constraint {name} was removed from {qualified_name}.",
                        "old_evidence_id": _evidence_id(old),
                        "new_evidence_id": _evidence_id(new),
                    }
                )
            for name in sorted(new_constraints.keys() - old_constraints.keys()):
                specific_change = True
                items.append(
                    {
                        "target_kind": kind,
                        "target_id": target_id,
                        "change_kind": "added",
                        "description": f"Constraint {name} was added to {qualified_name}.",
                        "old_evidence_id": _evidence_id(old),
                        "new_evidence_id": _evidence_id(new),
                    }
                )
        if not specific_change:
            label = new.get("qualified_name") or new.get("title") or key
            items.append(
                {
                    "target_kind": kind,
                    "target_id": target_id,
                    "change_kind": "changed",
                    "description": f"{label} changed.",
                    "old_evidence_id": _evidence_id(old),
                    "new_evidence_id": _evidence_id(new),
                }
            )
        if old.get("understanding_status") == "valid":
            node = session.scalar(
                select(UnderstandingNode).where(
                    UnderstandingNode.project_id == base.project_id,
                    UnderstandingNode.stable_key
                    == understanding_target_key(session, kind, target_id),
                )
            )
            previous = session.get(InputUnderstanding, (base.input_id, node.id)) if node else None
            if node is not None and previous is not None:
                mapping = session.get(InputUnderstanding, (input_id, node.id))
                if mapping is None:
                    session.add(
                        InputUnderstanding(
                            input_id=input_id,
                            node_id=node.id,
                            understanding_version_id=previous.understanding_version_id,
                            validity="stale",
                        )
                    )
                items.append(
                    {
                        "target_kind": kind,
                        "target_id": target_id,
                        "change_kind": "invalidated",
                        "description": "The previous explanation was invalidated by fact changes.",
                        "old_evidence_id": _evidence_id(old),
                        "new_evidence_id": _evidence_id(new),
                    }
                )
    return {
        "base_publication_sequence": base.sequence,
        "items": items,
        "summary": f"{len(items)} deterministic changes since publication {base.sequence}",
    }


def _generate_core_understanding(
    session: Session,
    *,
    settings: Settings,
    store: ArtifactStore,
    job: AnalysisJob,
    project: Project,
    input_id: int,
    summary: AnalysisSummary,
    lease_owner: str,
    lease_attempt: int,
) -> bool:
    if not settings.model_base_url or not settings.model_name:
        summary.limitations.append("未生成核心解释，因为未配置模型服务。")
        return False
    candidates = understanding_candidates(summary.flow_items, summary.data_items)
    for target_kind, item in candidates[: settings.model_max_tasks]:
        target_key = understanding_target_key(session, target_kind, int(item["id"]))
        node = session.scalar(
            select(UnderstandingNode).where(
                UnderstandingNode.project_id == project.id,
                UnderstandingNode.stable_key == target_key,
            )
        )
        mapping = session.get(InputUnderstanding, (input_id, node.id)) if node is not None else None
        version = (
            session.get(UnderstandingVersion, mapping.understanding_version_id)
            if mapping is not None and mapping.understanding_version_id is not None
            else None
        )
        if mapping is not None and mapping.validity == "valid" and version is not None:
            updated = dict(item["detail"])
            updated.update(
                {
                    "title": version.title,
                    "summary": version.summary,
                    "purpose": version.summary,
                    "completion_meaning": version.completion_meaning,
                    "understanding_status": "valid",
                    "explanation": version.details,
                }
            )
            item["detail"] = updated
            for key in ("title", "summary", "understanding_status"):
                if key in updated:
                    item[key] = updated[key]
            continue
        used_tokens = session.scalar(
            select(func.coalesce(func.sum(ModelRun.input_tokens), 0)).where(
                ModelRun.input_id == input_id
            )
        )
        if (used_tokens or 0) >= settings.model_max_input_tokens:
            summary.limitations.append("核心解释生成在达到模型输入 Token 预算后停止。")
            return False
        if _cancel_at_boundary(
            session,
            job,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
        ):
            return True
        _set_progress(
            session,
            job,
            "explain",
            f"Explaining core {target_kind} {item['id']}",
        )
        try:
            updated = generate_document_understanding(
                session,
                store,
                settings,
                job_id=job.id,
                project_id=project.id,
                input_id=input_id,
                target_kind=target_kind,
                target_id=int(item["id"]),
                payload=item["detail"],
                lease_owner=lease_owner,
                lease_attempt=lease_attempt,
            )
        except Exception as exc:
            if _cancel_at_boundary(
                session,
                job,
                lease_owner=lease_owner,
                lease_attempt=lease_attempt,
            ):
                return True
            summary.limitations.append(f"核心解释生成在模型服务失败后停止 ({type(exc).__name__}).")
            return False
        if _cancel_at_boundary(
            session,
            job,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
        ):
            return True
        item["detail"] = updated
        for key in ("title", "summary", "understanding_status"):
            if key in updated:
                item[key] = updated[key]
    return False


def process_job(
    session: Session,
    settings: Settings,
    job: AnalysisJob,
    *,
    lease_owner: str,
    lease_attempt: int,
) -> None:
    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    if job.job_kind == "generate_detail":
        _process_generation_job(
            session,
            settings,
            job,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
        )
        return
    if job.job_kind == "investigate":
        process_investigation_job(
            session,
            settings,
            job,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
        )
        return
    if job.job_kind != "analyze":
        raise ValueError(f"unsupported job kind: {job.job_kind}")
    project = session.get(Project, job.project_id)
    if project is None:
        raise ValueError("project no longer exists")
    progress = job.progress or {}
    branch_key = str(progress.get("branch_key", "main"))
    repositories = list(
        session.scalars(
            select(Repository).where(
                Repository.project_id == project.id,
                Repository.enabled.is_(True),
            )
        )
    )
    if not repositories:
        raise ValueError("project has no enabled repositories")

    _set_progress(session, job, "snapshot", "Capturing Git worktrees")
    tool_runs: list[dict[str, object]] = []
    snapshots: list[tuple[Repository, SnapshotResult]] = []
    git_version = _git_version()
    for repository in repositories:
        if _cancel_at_boundary(
            session,
            job,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
        ):
            return
        try:
            snapshot = capture_snapshot(Path(repository.local_path))
        except Exception as exc:
            tool_runs.append(
                _tool_result(
                    tool="git",
                    version=git_version,
                    input_hash="unavailable",
                    status="failed",
                    completed_scopes=[],
                    failed_scopes=[f"repository:{repository.name}:{type(exc).__name__}"],
                )
            )
            _record_tool_runs(session, job, tool_runs, commit=True)
            raise
        snapshots.append((repository, snapshot))
        tool_runs.append(
            _tool_result(
                tool="git",
                version=git_version,
                input_hash=snapshot.tree_oid,
                status="complete",
                completed_scopes=[f"repository:{repository.name}"],
                failed_scopes=[],
            )
        )
        if _cancel_at_boundary(
            session,
            job,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
        ):
            return
    databases = list(
        session.scalars(
            select(DatabaseConnection).where(
                DatabaseConnection.project_id == project.id,
                DatabaseConnection.enabled.is_(True),
            )
        )
    )
    _set_progress(session, job, "capture", "Capturing PostgreSQL metadata")
    database_results: list[tuple[DatabaseConnection, MetadataCapture | None, str | None]] = []
    for connection in databases:
        for capture_attempt in range(3):
            if _cancel_at_boundary(
                session,
                job,
                lease_owner=lease_owner,
                lease_attempt=lease_attempt,
            ):
                return
            try:
                captured = capture_postgresql_metadata(
                    connection, settings.allowed_database_networks
                )
                if captured.status == "changed_during_capture":
                    database_results.append((connection, None, "changed_during_capture"))
                else:
                    database_results.append((connection, captured, None))
                break
            except AppError as exc:
                if exc.code != "database_capture_failed" or capture_attempt == 2:
                    database_results.append((connection, None, exc.code))
                    break
                delay_seconds = 2**capture_attempt
                log_event(
                    "database_capture_retry",
                    job_id=job.id,
                    connection_id=connection.id,
                    attempt=capture_attempt + 1,
                    delay_seconds=delay_seconds,
                )
                if _cancel_at_boundary(
                    session,
                    job,
                    lease_owner=lease_owner,
                    lease_attempt=lease_attempt,
                ):
                    return
                time.sleep(delay_seconds)
    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    for connection, capture, failure in database_results:
        tool_runs.append(
            _tool_result(
                tool="postgresql-metadata",
                version=capture.database_version if capture is not None else "unavailable",
                input_hash=(
                    hashlib.sha256(capture.raw_bytes()).hexdigest()
                    if capture is not None
                    else "unavailable"
                ),
                status=(
                    "complete"
                    if capture is not None and failure is None and capture.status == "complete"
                    else "failed"
                ),
                completed_scopes=(
                    [f"connection:{connection.name}"]
                    if capture is not None and capture.status == "complete"
                    else []
                ),
                failed_scopes=(
                    []
                    if capture is not None and failure is None and capture.status == "complete"
                    else [f"connection:{connection.name}:{failure or capture.status}"]
                ),
            )
        )
    incomplete_databases = [
        f"{connection.name}:{failure or capture.status}"
        for connection, capture, failure in database_results
        if failure is not None or capture is None or capture.status != "complete"
    ]
    if incomplete_databases:
        _record_tool_runs(session, job, tool_runs, commit=True)
        raise ValueError(
            "database metadata capture was incomplete; current publication was preserved: "
            + ", ".join(incomplete_databases)
        )
    generate_core_understanding = bool(progress.get("generate_core_understanding", True))
    fingerprint, config = _input_fingerprint(
        project,
        branch_key,
        snapshots,
        database_results,
        _analysis_options(
            settings,
            generate_core_understanding=generate_core_understanding,
        ),
    )
    analysis_input = session.scalar(
        select(AnalysisInput).where(
            AnalysisInput.project_id == project.id,
            AnalysisInput.branch_key == branch_key,
            AnalysisInput.fingerprint == fingerprint,
        )
    )
    if analysis_input is None:
        analysis_input = AnalysisInput(
            project_id=project.id,
            branch_key=branch_key,
            fingerprint=fingerprint,
            state="preparing",
            config_snapshot=config,
        )
        session.add(analysis_input)
        session.flush()
    job.input_id = analysis_input.id
    job.target_fingerprint = fingerprint
    state = session.get(ProjectState, project.id)
    if state is None:
        state = ProjectState(project_id=project.id)
        session.add(state)
    state.target_input_id = analysis_input.id
    for repository, snapshot in snapshots:
        existing = session.scalar(
            select(RepositorySnapshot).where(
                RepositorySnapshot.input_id == analysis_input.id,
                RepositorySnapshot.repository_id == repository.id,
            )
        )
        if existing is None:
            session.add(
                RepositorySnapshot(
                    input_id=analysis_input.id,
                    repository_id=repository.id,
                    git_head_oid=snapshot.head_oid,
                    git_tree_oid=snapshot.tree_oid,
                    dirty=snapshot.dirty,
                    fingerprint=snapshot.tree_oid,
                    status="complete",
                )
            )
    session.commit()

    reusable = _reusable_current_publication(
        session,
        state=state,
        analysis_input=analysis_input,
    )
    database_capture_verified = all(
        capture is not None and failure is None and capture.status == "complete"
        for _, capture, failure in database_results
    )
    if reusable is not None and database_capture_verified:
        _publish_identical_input(
            session,
            job=job,
            base=reusable,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
        )
        return

    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    _set_progress(session, job, "analyze", "Extracting deterministic source facts")
    store = ArtifactStore(settings.artifact_root)
    summaries: list[AnalysisSummary] = []
    package_versions = _analysis_signature()["packages"]
    assert isinstance(package_versions, dict)
    for repository, snapshot in snapshots:
        if _cancel_at_boundary(
            session,
            job,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
        ):
            return
        repository_summary = analyze_repository(
            session,
            store,
            project_id=project.id,
            input_id=analysis_input.id,
            repository=repository,
            tree_oid=snapshot.tree_oid,
            snapshot_files=snapshot.files,
        )
        summaries.append(repository_summary)
        for tool in source_adapter_registry.builtin_registry().tools:
            failures = (
                [item for item in repository_summary.limitations if tool.limitation_marker in item]
                if tool.limitation_marker
                else []
            )
            tool_runs.append(
                _tool_result(
                    tool=tool.key,
                    version=_tool_version(tool.version_source, package_versions),
                    input_hash=snapshot.tree_oid,
                    status="partial" if failures else "complete",
                    completed_scopes=[f"repository:{repository.name}"],
                    failed_scopes=failures,
                )
            )
        if _cancel_at_boundary(
            session,
            job,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
        ):
            return
    for connection, captured, failure in database_results:
        if captured is not None:
            summaries.append(
                store_database_capture(
                    session,
                    store,
                    project_id=project.id,
                    input_id=analysis_input.id,
                    connection=connection,
                    capture=captured,
                )
            )
        else:
            summaries.append(
                AnalysisSummary(
                    limitations=[
                        f"Database connection {connection.name} was not captured ({failure})."
                    ]
                )
            )
    summary = _merge_summaries(summaries)
    analysis_input.config_snapshot = {
        **analysis_input.config_snapshot,
        "tool_runs": tool_runs,
    }
    _record_tool_runs(session, job, tool_runs)
    for limitation in bind_repository_database_facts(
        session,
        input_id=analysis_input.id,
        repositories=repositories,
        connections=databases,
        data_items=summary.data_items,
        flow_items=summary.flow_items,
    ):
        localized_limitation = localized_diagnostic(limitation)
        if localized_limitation not in summary.limitations:
            summary.limitations.append(localized_limitation)
    unsupported = unsupported_capabilities()
    for capability in unsupported:
        if capability["limitation"] not in summary.limitations:
            summary.limitations.append(capability["limitation"])
    changes = _prepare_changes(
        session,
        state=state,
        input_id=analysis_input.id,
        summary=summary,
    )
    session.commit()

    if generate_core_understanding:
        cancelled = _generate_core_understanding(
            session,
            settings=settings,
            store=store,
            job=job,
            project=project,
            input_id=analysis_input.id,
            summary=summary,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
        )
        if cancelled:
            return

    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return

    _set_progress(session, job, "prepare_read", "Preparing immutable page documents")
    overview_flows, overview_data = ranked_overview_items(summary.flow_items, summary.data_items)
    graph_index, graph_documents = build_graph_documents(
        project_id=project.id,
        project_name=project.name,
        flow_items=summary.flow_items,
        data_items=summary.data_items,
    )
    capabilities = [
        {"key": "git_snapshot", "title": "Git 快照", "summary": "complete"},
        *[
            {"key": item.key, "title": item.title, "summary": item.summary}
            for item in source_adapter_registry.builtin_registry().capabilities
        ],
        {
            "key": "postgresql_metadata",
            "title": "PostgreSQL 元数据",
            "summary": (
                "not_configured"
                if not databases
                else "complete"
                if database_results
                and all(capture is not None for _, capture, _ in database_results)
                else "partial"
            ),
        },
        *[
            {
                "key": capability["key"],
                "title": capability["title"],
                "summary": capability["status"],
            }
            for capability in unsupported
        ],
    ]
    stage_document(
        session,
        job_id=job.id,
        document_kind="overview",
        document_key="main",
        payload={
            "summary": f"{project.name} 当前源码与数据结构的分析快照",
            "analysis_status": "partial" if summary.limitations else "complete",
            "understanding_map": build_understanding_map(
                project_name=project.name,
                repository_names=[repository.name for repository, _snapshot in snapshots],
                flow_items=overview_flows,
                data_items=overview_data,
                total_flow_count=len(summary.flow_items),
                total_data_count=len(summary.data_items),
                capability_count=len(capabilities),
                limitation_count=len(summary.limitations),
            ),
            "capabilities": capabilities,
            "core_data_objects": [
                {key: value for key, value in item.items() if key != "detail"}
                for item in overview_data
            ],
            "main_flows": [
                {key: value for key, value in item.items() if key != "detail"}
                for item in overview_flows
            ],
            "limitations": summary.limitations,
            "tool_runs": tool_runs,
            "statistics": {
                "source_files": summary.files,
                "mapper_statements": summary.mapper_statements,
            },
            "repositories": [
                {"id": repository.id, "name": repository.name, "tree_oid": snapshot.tree_oid}
                for repository, snapshot in snapshots
            ],
        },
    )
    stage_document(
        session,
        job_id=job.id,
        document_kind="source_index",
        document_key="main",
        payload={"items": summary.source_items, "next_cursor": None},
    )
    stage_document(
        session,
        job_id=job.id,
        document_kind="graph_index",
        document_key="main",
        payload=graph_index,
    )
    for graph in graph_documents:
        stage_document(
            session,
            job_id=job.id,
            document_kind="graph",
            document_key=str(graph["id"]),
            payload=graph,
        )
    stage_document(
        session,
        job_id=job.id,
        document_kind="data_index",
        document_key="main",
        payload={
            "items": [
                {key: value for key, value in item.items() if key != "detail"}
                for item in summary.data_items
            ],
            "next_cursor": None,
            "limitation": None if summary.data_items else "Database facts unavailable",
        },
    )
    for item in summary.data_items:
        stage_document(
            session,
            job_id=job.id,
            document_kind="data_object",
            document_key=str(item["id"]),
            payload=item["detail"],
        )
    stage_document(
        session,
        job_id=job.id,
        document_kind="flow_index",
        document_key="main",
        payload={
            "items": [
                {key: value for key, value in item.items() if key != "detail"}
                for item in summary.flow_items
            ],
            "next_cursor": None,
            "limitation": None if summary.flow_items else "Route declarations unavailable",
        },
    )
    for item in summary.flow_items:
        stage_document(
            session,
            job_id=job.id,
            document_kind="flow",
            document_key=str(item["id"]),
            payload=item["detail"],
        )
    stage_document(
        session,
        job_id=job.id,
        document_kind="changes",
        document_key="main",
        payload=changes,
    )
    analysis_input.state = "ready"
    analysis_input.ready_at = _utcnow()
    session.commit()

    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    _set_progress(session, job, "publish", "Publishing page documents")
    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    _publish_with_observation(
        session,
        job_id=job.id,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    )


def _stage_graphs_for_legacy_publication(
    session: Session,
    *,
    job: AnalysisJob,
    publication: Publication,
    updated_kind: str,
    updated_id: int,
    updated_payload: dict[str, object],
) -> None:
    if session.get(ReadDocument, (publication.id, "graph_index", "main")) is not None:
        return
    project = session.get(Project, job.project_id)
    if project is None:
        raise ValueError("generation project no longer exists")

    def items(index_kind: str, detail_kind: str) -> list[dict[str, object]]:
        index = session.get(ReadDocument, (publication.id, index_kind, "main"))
        if index is None or not isinstance(index.payload.get("items"), list):
            raise ValueError("legacy publication index is unavailable for graph migration")
        result: list[dict[str, object]] = []
        for raw_item in index.payload["items"]:
            if not isinstance(raw_item, dict) or not isinstance(raw_item.get("id"), int):
                raise ValueError("legacy publication index is invalid for graph migration")
            item_id = int(raw_item["id"])
            if detail_kind == updated_kind and item_id == updated_id:
                detail = updated_payload
            else:
                document = session.get(
                    ReadDocument,
                    (publication.id, detail_kind, str(item_id)),
                )
                if document is None:
                    raise ValueError("legacy publication detail is unavailable for graph migration")
                detail = document.payload
            result.append({**raw_item, "detail": detail})
        return result

    graph_index, graphs = build_graph_documents(
        project_id=project.id,
        project_name=project.name,
        flow_items=items("flow_index", "flow"),
        data_items=items("data_index", "data_object"),
    )
    stage_document(
        session,
        job_id=job.id,
        document_kind="graph_index",
        document_key="main",
        payload=graph_index,
    )
    for graph in graphs:
        stage_document(
            session,
            job_id=job.id,
            document_kind="graph",
            document_key=str(graph["id"]),
            payload=graph,
        )


def _process_generation_job(
    session: Session,
    settings: Settings,
    job: AnalysisJob,
    *,
    lease_owner: str,
    lease_attempt: int,
) -> None:
    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    if job.input_id is None:
        raise ValueError("generation job has no analysis input")
    progress = job.progress or {}
    base_publication_id = int(progress["base_publication_id"])
    target_kind = str(progress["target_kind"])
    target_id = int(progress["target_id"])
    state = session.get(ProjectState, job.project_id)
    if state is None or state.current_publication_id != base_publication_id:
        raise ValueError("publication changed before detail generation started")
    publication = session.get(Publication, base_publication_id)
    if publication is None or publication.input_id != job.input_id:
        raise ValueError("generation publication does not match the analysis input")
    document = session.get(ReadDocument, (publication.id, target_kind, str(target_id)))
    if document is None:
        raise ValueError("generation target document no longer exists")
    _set_progress(session, job, "explain", f"Explaining {target_kind} {target_id}")
    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    refinement_id = progress.get("refinement_investigation_id")
    if refinement_id is not None:
        updated = apply_refinement_document(
            session,
            settings,
            investigation_id=int(refinement_id),
            job=job,
            payload=document.payload,
            target_kind=target_kind,
            target_id=target_id,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
        )
    else:
        updated = generate_document_understanding(
            session,
            ArtifactStore(settings.artifact_root),
            settings,
            job_id=job.id,
            project_id=job.project_id,
            input_id=job.input_id,
            target_kind=target_kind,
            target_id=target_id,
            payload=document.payload,
            lease_owner=lease_owner,
            lease_attempt=lease_attempt,
            expected_publication_id=base_publication_id,
        )
    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    index_kind = "flow_index" if target_kind == "flow" else "data_index"
    index_document = session.get(ReadDocument, (publication.id, index_kind, "main"))
    if index_document is None:
        raise ValueError("generation target index no longer exists")
    index_payload = dict(index_document.payload)
    synchronized_items: list[dict[str, object]] = []
    for raw_item in index_payload.get("items", []):
        if not isinstance(raw_item, dict) or not isinstance(raw_item.get("id"), int):
            raise ValueError("generation target index is invalid")
        item = dict(raw_item)
        item_id = int(item["id"])
        if item_id == target_id:
            detail_payload = updated
        else:
            detail_document = session.get(
                ReadDocument,
                (publication.id, target_kind, str(item_id)),
            )
            if detail_document is None:
                raise ValueError("generation index detail no longer exists")
            detail_payload = detail_document.payload
        for key in ("title", "summary", "understanding_status"):
            if key in detail_payload:
                item[key] = detail_payload[key]
        synchronized_items.append(item)
    index_payload["items"] = synchronized_items
    stage_document(
        session,
        job_id=job.id,
        document_kind=index_kind,
        document_key="main",
        payload=index_payload,
    )
    stage_document(
        session,
        job_id=job.id,
        document_kind=target_kind,
        document_key=str(target_id),
        payload=updated,
    )
    _stage_graphs_for_legacy_publication(
        session,
        job=job,
        publication=publication,
        updated_kind=target_kind,
        updated_id=target_id,
        updated_payload=updated,
    )
    session.commit()
    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    _set_progress(session, job, "publish", "Publishing generated explanation")
    if _cancel_at_boundary(
        session,
        job,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    ):
        return
    _publish_with_observation(
        session,
        job_id=job.id,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    )


def run_once(
    *,
    settings: Settings | None = None,
    session_factory=SessionLocal,
    worker_id: str | None = None,
) -> bool:
    settings = settings or get_settings()
    worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}"
    with session_factory() as session:
        _record_heartbeat(session, worker_id=worker_id, current_job_id=None)
        session.commit()
        job = claim_job(session, settings, worker_id)
        if job is None:
            return False
        lease_attempt = job.attempt
        log_event(
            "worker_job_claimed",
            worker_id=worker_id,
            job_id=job.id,
            project_id=job.project_id,
            job_kind=job.job_kind,
            attempt=job.attempt,
        )
        with LeaseKeeper(
            session_factory=session_factory,
            settings=settings,
            worker_id=worker_id,
            job_id=job.id,
            lease_attempt=lease_attempt,
        ):
            try:
                process_job(
                    session,
                    settings,
                    job,
                    lease_owner=worker_id,
                    lease_attempt=lease_attempt,
                )
                log_event(
                    "worker_job_completed",
                    worker_id=worker_id,
                    job_id=job.id,
                    project_id=job.project_id,
                    job_kind=job.job_kind,
                )
            except Exception as exc:
                session.rollback()
                existing_publication = session.scalar(
                    select(Publication).where(Publication.job_id == job.id)
                )
                if existing_publication is not None:
                    reconciled = session.scalar(
                        select(AnalysisJob)
                        .where(AnalysisJob.id == job.id)
                        .execution_options(populate_existing=True)
                    )
                    if reconciled is not None and reconciled.status != "succeeded":
                        reconciled.status = "succeeded"
                        reconciled.error = None
                        reconciled.finished_at = _utcnow()
                        reconciled.lease_owner = None
                        reconciled.lease_until = None
                    session.commit()
                    log_event(
                        "worker_job_reconciled",
                        worker_id=worker_id,
                        job_id=job.id,
                        project_id=job.project_id,
                        publication_id=existing_publication.id,
                    )
                    return True
                failed = session.scalar(
                    select(AnalysisJob)
                    .where(
                        AnalysisJob.id == job.id,
                        AnalysisJob.status == "running",
                        AnalysisJob.lease_owner == worker_id,
                        AnalysisJob.attempt == lease_attempt,
                        AnalysisJob.lease_until >= _utcnow(),
                    )
                    .execution_options(populate_existing=True)
                )
                if failed is not None:
                    failed.status = "failed"
                    failed.error = {
                        "code": "analysis_failed",
                        "message": _public_failure_message(exc),
                        "retryable": False,
                    }
                    failed.finished_at = _utcnow()
                    failed.lease_owner = None
                    failed.lease_until = None
                    investigation = session.scalar(
                        select(Investigation).where(Investigation.job_id == failed.id)
                    )
                    if investigation is not None and investigation.status in {
                        "queued",
                        "running",
                    }:
                        investigation.status = "failed"
                        investigation.stop_reason = {
                            "code": "investigation_failed",
                            "error_type": type(exc).__name__,
                        }
                        investigation.finished_at = _utcnow()
                    state = session.get(ProjectState, failed.project_id)
                    if state is not None and state.target_input_id == failed.input_id:
                        current = (
                            session.get(Publication, state.current_publication_id)
                            if state.current_publication_id is not None
                            else None
                        )
                        state.target_input_id = current.input_id if current is not None else None
                    session.commit()
                    log_event(
                        "worker_job_failed",
                        worker_id=worker_id,
                        job_id=job.id,
                        project_id=job.project_id,
                        job_kind=job.job_kind,
                        error_type=type(exc).__name__,
                    )
                else:
                    log_event(
                        "worker_result_discarded",
                        worker_id=worker_id,
                        job_id=job.id,
                        project_id=job.project_id,
                        job_kind=job.job_kind,
                        error_type=type(exc).__name__,
                    )
        return True


def run() -> None:
    configure_logging()
    settings = get_settings()
    if settings.auto_create_schema:
        initialize_database()
    while True:
        worked = run_once(settings=settings)
        if not worked:
            time.sleep(settings.worker_poll_seconds)


if __name__ == "__main__":
    run()
