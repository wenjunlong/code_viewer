from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .graph_validation import validate_graph_document
from .job_fencing import JobFenceLost, require_job_fence
from .models import (
    AnalysisInput,
    AnalysisJob,
    Evidence,
    FactObject,
    InputFact,
    Investigation,
    Project,
    ProjectState,
    Publication,
    ReadDocument,
    StagedDocument,
)
from .schemas import (
    ChangesDocument,
    DataObjectDocument,
    FlowDocument,
    GraphDocument,
    GraphIndex,
    IndexDocument,
    OverviewDocument,
    SourceIndexDocument,
)
from .source_adapters import require_zh_user_text

REQUIRED_MAIN_DOCUMENTS = {
    ("overview", "main"),
    ("data_index", "main"),
    ("flow_index", "main"),
    ("graph_index", "main"),
    ("changes", "main"),
}
MAIN_DOCUMENT_KINDS = {kind for kind, _key in REQUIRED_MAIN_DOCUMENTS}

DOCUMENT_SCHEMAS = {
    "overview": OverviewDocument,
    "source_index": SourceIndexDocument,
    "data_index": IndexDocument,
    "data_object": DataObjectDocument,
    "flow_index": IndexDocument,
    "flow": FlowDocument,
    "graph_index": GraphIndex,
    "graph": GraphDocument,
    "changes": ChangesDocument,
}


def _checksum(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _evidence_references(value: Any) -> list[tuple[str, int]]:
    references: list[tuple[str, int]] = []
    if isinstance(value, dict):
        evidence_ids = value.get("evidence_ids")
        if isinstance(evidence_ids, list):
            references.extend(
                ("current", evidence_id)
                for evidence_id in evidence_ids
                if isinstance(evidence_id, int)
            )
        evidence = value.get("evidence")
        if isinstance(evidence, list):
            for item in evidence:
                if isinstance(item, dict) and isinstance(item.get("id"), int):
                    references.append(("current", item["id"]))
        for key, item in value.items():
            if key == "old_evidence_id" and isinstance(item, int):
                references.append(("base", item))
            elif key == "new_evidence_id" and isinstance(item, int):
                references.append(("current", item))
            else:
                references.extend(_evidence_references(item))
    elif isinstance(value, list):
        for item in value:
            references.extend(_evidence_references(item))
    return references


def _validate_staged_evidence(
    session: Session,
    *,
    job: AnalysisJob,
    staged_rows: list[StagedDocument],
    base_input_id: int | None,
) -> None:
    references = [
        reference for row in staged_rows for reference in _evidence_references(row.payload)
    ]
    if not references:
        return
    evidence_ids = {evidence_id for _, evidence_id in references}
    evidence_by_id = {
        evidence.id: evidence
        for evidence in session.scalars(select(Evidence).where(Evidence.id.in_(evidence_ids)))
    }
    if set(evidence_by_id) != evidence_ids:
        raise ValueError("staged documents reference missing evidence")
    for role, evidence_id in references:
        expected_input_id = job.input_id if role == "current" else base_input_id
        evidence = evidence_by_id[evidence_id]
        if expected_input_id is None or evidence.input_id != expected_input_id:
            raise ValueError("staged documents reference evidence from another analysis input")
        evidence_input = session.get(AnalysisInput, evidence.input_id)
        if evidence_input is None or evidence_input.project_id != job.project_id:
            raise ValueError("staged documents reference evidence from another project")


def _validate_staged_objects(
    session: Session,
    *,
    job: AnalysisJob,
    staged_rows: list[StagedDocument],
) -> None:
    current_ids: set[int] = set()
    project_ids: set[int] = set()
    for row in staged_rows:
        if row.document_kind in {"source_index", "data_index", "flow_index"}:
            items = row.payload.get("items")
            if isinstance(items, list):
                current_ids.update(
                    item["id"]
                    for item in items
                    if isinstance(item, dict) and isinstance(item.get("id"), int)
                )
        elif row.document_kind in {"data_object", "flow"} and row.document_key.isdigit():
            current_ids.add(int(row.document_key))
        elif row.document_kind == "graph":
            nodes = row.payload.get("nodes")
            if isinstance(nodes, list):
                current_ids.update(
                    int(item["reference_id"])
                    for item in nodes
                    if isinstance(item, dict)
                    and item.get("reference_kind") in {"flow", "data_object"}
                    and isinstance(item.get("reference_id"), int)
                )
        if row.document_kind == "data_object":
            columns = row.payload.get("columns")
            if isinstance(columns, list):
                current_ids.update(
                    item["id"]
                    for item in columns
                    if isinstance(item, dict) and isinstance(item.get("id"), int)
                )
        if row.document_kind == "changes":
            changes = row.payload.get("items")
            if isinstance(changes, list):
                project_ids.update(
                    item["target_id"]
                    for item in changes
                    if isinstance(item, dict) and isinstance(item.get("target_id"), int)
                )

    all_ids = current_ids | project_ids
    objects = {
        item.id: item
        for item in session.scalars(select(FactObject).where(FactObject.id.in_(all_ids)))
    }
    if set(objects) != all_ids or any(
        item.project_id != job.project_id for item in objects.values()
    ):
        raise ValueError("staged documents reference objects from another project")
    mapped_ids = set(
        session.scalars(
            select(InputFact.object_id).where(
                InputFact.input_id == job.input_id,
                InputFact.object_id.in_(current_ids),
            )
        )
    )
    if mapped_ids != current_ids:
        raise ValueError("staged documents reference objects from another analysis input")


def _validate_document_set(
    *,
    job: AnalysisJob,
    staged_rows: list[StagedDocument],
    documents: dict[tuple[str, str], tuple[dict[str, Any], str]],
) -> None:
    staged_keys = {(row.document_kind, row.document_key) for row in staged_rows}
    analysis_mode = (job.progress or {}).get("analysis_mode", "full")
    if job.job_kind == "analyze" and analysis_mode != "identical_input_reuse":
        missing_staged = REQUIRED_MAIN_DOCUMENTS - staged_keys
        if missing_staged:
            raise ValueError(
                f"analysis staging is missing required documents: {sorted(missing_staged)!r}"
            )

    missing = REQUIRED_MAIN_DOCUMENTS - set(documents)
    if missing:
        raise ValueError(f"publication is missing required documents: {sorted(missing)!r}")

    for (kind, key), (payload, _checksum_value) in documents.items():
        schema = DOCUMENT_SCHEMAS.get(kind)
        if schema is None:
            raise ValueError(f"publication contains unsupported document kind: {kind}")
        if (kind in MAIN_DOCUMENT_KINDS or kind.endswith("_index")) and key != "main":
            raise ValueError(f"publication {kind} document must use the main key")
        if kind in {"data_object", "flow"} and not key.isdigit():
            raise ValueError(f"publication {kind} document has an invalid key")
        try:
            validated = schema.model_validate(payload)
        except ValidationError as exc:
            raise ValueError(f"publication {kind} document does not match its schema") from exc
        if kind in {"data_object", "flow"} and validated.id != int(key):
            raise ValueError(f"publication {kind} document key does not match its id")
        if kind == "graph" and validated.id != key:
            raise ValueError("publication graph document key does not match its id")

    for index_kind, detail_kind in (("data_index", "data_object"), ("flow_index", "flow")):
        payload = documents[(index_kind, "main")][0]
        items = payload.get("items")
        if not isinstance(items, list):
            raise ValueError(f"publication {index_kind} document has no item list")
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), int):
                raise ValueError(f"publication {index_kind} contains an invalid item")
            detail_key = (detail_kind, str(item["id"]))
            if detail_key not in documents:
                raise ValueError(
                    f"publication {index_kind} item {item['id']} has no {detail_kind} document"
                )

    overview = documents[("overview", "main")][0]
    for capability in overview["capabilities"]:
        require_zh_user_text(str(capability["title"]), "overview capability title")
    for limitation in overview["limitations"]:
        require_zh_user_text(str(limitation), "overview limitation")
    layers = overview["understanding_map"]["layers"]
    if [layer["key"] for layer in layers] != ["system", "flows", "data", "evidence"]:
        raise ValueError("overview understanding map has an invalid layer order")
    if [layer["order"] for layer in layers] != [1, 2, 3, 4]:
        raise ValueError("overview understanding map has invalid order values")
    flow_ids = {int(item["id"]) for item in documents[("flow_index", "main")][0]["items"]}
    data_ids = {int(item["id"]) for item in documents[("data_index", "main")][0]["items"]}
    for layer in layers:
        expected_kind = {"flows": "flow", "data": "data_object"}.get(layer["key"])
        if layer["target_kind"] != expected_kind:
            raise ValueError("overview understanding map target kind does not match its layer")
        allowed_ids = flow_ids if expected_kind == "flow" else data_ids if expected_kind else set()
        if not set(layer["target_ids"]).issubset(allowed_ids):
            raise ValueError("overview understanding map references a target outside its input")
        if allowed_ids and not layer["target_ids"]:
            raise ValueError("overview understanding map omitted available representative targets")

    graph_index = documents[("graph_index", "main")][0]
    indexed_graphs = {str(item["id"]): item for item in graph_index["items"]}
    if len(indexed_graphs) != len(graph_index["items"]):
        raise ValueError("publication graph index contains duplicate ids")
    graph_documents = {
        key: payload
        for (kind, key), (payload, _checksum_value) in documents.items()
        if kind == "graph"
    }
    if set(indexed_graphs) != set(graph_documents):
        raise ValueError("publication graph index and graph documents do not match")
    for key, graph_payload in graph_documents.items():
        graph = validate_graph_document(
            graph_payload,
            project_id=job.project_id,
            flow_ids=flow_ids,
            data_ids=data_ids,
        )
        indexed = indexed_graphs[key]
        expected_index_values = {
            "graph_kind": graph.graph_kind,
            "title": graph.title,
            "subject_kind": graph.subject_kind,
            "subject_id": graph.subject_id,
            "node_count": len(graph.nodes),
            "edge_count": len(graph.edges),
            "complete": graph.coverage.complete,
        }
        if any(indexed[field] != value for field, value in expected_index_values.items()):
            raise ValueError("publication graph index metadata does not match its graph")


def stage_document(
    session: Session,
    *,
    job_id: int,
    document_kind: str,
    document_key: str,
    payload: dict[str, Any],
) -> None:
    current = session.get(StagedDocument, (job_id, document_kind, document_key))
    if current is None:
        current = StagedDocument(
            job_id=job_id,
            document_kind=document_kind,
            document_key=document_key,
            payload=payload,
            checksum=_checksum(payload),
        )
        session.add(current)
    else:
        current.payload = payload
        current.checksum = _checksum(payload)


def prune_publication_history(session: Session, *, project: Project) -> int:
    publications = list(
        session.scalars(
            select(Publication)
            .where(Publication.project_id == project.id)
            .order_by(Publication.sequence.desc())
        )
    )
    state = session.get(ProjectState, project.id)
    current_id = state.current_publication_id if state is not None else None
    keep_ids = {current_id} if current_id is not None else set()
    history = [publication for publication in publications if publication.id != current_id]
    keep_ids.update(publication.id for publication in history[: project.retention_count])
    keep_ids.update(publication.id for publication in publications if publication.pinned)
    keep_ids.update(
        value
        for row in session.execute(
            select(Investigation.publication_id, Investigation.base_publication_id).where(
                Investigation.project_id == project.id
            )
        )
        for value in row
        if value is not None
    )
    obsolete = [publication for publication in publications if publication.id not in keep_ids]
    if not obsolete:
        return 0

    obsolete_ids = {publication.id for publication in obsolete}
    for publication in publications:
        if publication.base_publication_id in obsolete_ids:
            publication.base_publication_id = None
    session.flush()
    session.execute(delete(Publication).where(Publication.id.in_(obsolete_ids)))
    return len(obsolete_ids)


def publish(
    session: Session,
    *,
    job_id: int,
    lease_owner: str | None = None,
    lease_attempt: int | None = None,
) -> Publication:
    existing = session.scalar(select(Publication).where(Publication.job_id == job_id))
    if existing is not None:
        return existing
    if lease_owner is None or lease_attempt is None:
        raise ValueError("a current job lease is required to publish")
    job = require_job_fence(
        session,
        job_id=job_id,
        lease_owner=lease_owner,
        lease_attempt=lease_attempt,
    )
    if job.cancel_requested:
        job.status = "cancelled"
        job.finished_at = func.now()
        job.lease_owner = None
        job.lease_until = None
        session.commit()
        raise JobFenceLost("job was cancelled before publication")
    if job is None or job.input_id is None:
        raise ValueError("job has no complete analysis input")
    analysis_input = session.get(AnalysisInput, job.input_id)
    if analysis_input is None or analysis_input.project_id != job.project_id:
        raise ValueError("job input does not belong to the publication project")
    if job.job_kind == "analyze":
        newer_job = session.scalar(
            select(AnalysisJob.id).where(
                AnalysisJob.project_id == job.project_id,
                AnalysisJob.job_kind == "analyze",
                AnalysisJob.id > job.id,
                AnalysisJob.status.not_in(("failed", "cancelled")),
            )
        )
        if newer_job is not None:
            raise ValueError("analysis job was superseded by a newer target")
    state = session.scalar(
        select(ProjectState).where(ProjectState.project_id == job.project_id).with_for_update()
    )
    if state is None:
        state = ProjectState(project_id=job.project_id)
        session.add(state)
        session.flush()
    if state.target_input_id not in {None, job.input_id}:
        raise ValueError("job input is no longer the project target")
    if job.job_kind == "generate_detail":
        base_publication_id = (job.progress or {}).get("base_publication_id")
        if base_publication_id != state.current_publication_id:
            raise ValueError("generation base publication is no longer current")

    base: Publication | None = None
    if state.current_publication_id is not None:
        base = session.get(Publication, state.current_publication_id)
        if base is None or base.project_id != job.project_id:
            raise ValueError("current publication does not belong to the project")

    staged_rows = list(
        session.scalars(select(StagedDocument).where(StagedDocument.job_id == job.id))
    )
    _validate_staged_evidence(
        session,
        job=job,
        staged_rows=staged_rows,
        base_input_id=base.input_id if base is not None else None,
    )
    _validate_staged_objects(session, job=job, staged_rows=staged_rows)

    sequence = (
        session.scalar(
            select(func.max(Publication.sequence)).where(Publication.project_id == job.project_id)
        )
        or 0
    ) + 1
    analysis_mode = (job.progress or {}).get("analysis_mode", "full")
    publication = Publication(
        project_id=job.project_id,
        sequence=sequence,
        input_id=job.input_id,
        job_id=job.id,
        base_publication_id=state.current_publication_id,
        summary={
            "job_kind": job.job_kind,
            "analysis_mode": analysis_mode,
        },
    )
    session.add(publication)
    session.flush()

    documents: dict[tuple[str, str], tuple[dict[str, Any], str]] = {}
    if state.current_publication_id is not None:
        base_rows = session.scalars(
            select(ReadDocument).where(ReadDocument.publication_id == state.current_publication_id)
        )
        for row in base_rows:
            documents[(row.document_kind, row.document_key)] = (row.payload, row.checksum)
    staged_kinds = {row.document_kind for row in staged_rows}
    if job.job_kind == "analyze" and "data_index" in staged_kinds:
        documents = {key: value for key, value in documents.items() if key[0] != "data_object"}
    if job.job_kind == "analyze" and "flow_index" in staged_kinds:
        documents = {key: value for key, value in documents.items() if key[0] != "flow"}
    if job.job_kind == "analyze" and "graph_index" in staged_kinds:
        documents = {key: value for key, value in documents.items() if key[0] != "graph"}
    for row in staged_rows:
        documents[(row.document_kind, row.document_key)] = (row.payload, row.checksum)
    _validate_document_set(job=job, staged_rows=staged_rows, documents=documents)
    for (kind, key), (payload, checksum) in documents.items():
        session.add(
            ReadDocument(
                publication_id=publication.id,
                project_id=job.project_id,
                document_kind=kind,
                document_key=key,
                payload=payload,
                checksum=checksum,
            )
        )

    if base is not None:
        base.status = "superseded"
    state.current_publication_id = publication.id
    state.target_input_id = job.input_id
    analysis_input.state = "published"
    job.status = "succeeded"
    job.progress = {
        "stage": "complete",
        "completed_units": 1,
        "total_units": 1,
        "message": "Published",
        "analysis_mode": analysis_mode,
    }
    job.lease_owner = None
    job.lease_until = None
    job.finished_at = func.now()
    session.execute(delete(StagedDocument).where(StagedDocument.job_id == job.id))
    project = session.get(Project, job.project_id)
    if project is None:
        raise ValueError("publication project no longer exists")
    prune_publication_history(session, project=project)
    session.commit()
    return publication
