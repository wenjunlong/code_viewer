from __future__ import annotations

import base64
import binascii
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy.orm import Session

from ..config import Settings, get_settings
from ..database import get_session
from ..errors import AppError, not_found
from ..models import Artifact, Evidence, ProjectState, Publication, ReadDocument
from ..schemas import PROBLEM_RESPONSE, EvidenceOut, PublishedEnvelope
from ..source_adapters import registry as source_adapter_registry

router = APIRouter(prefix="/projects/{project_id}", tags=["Reading"])
DbSession = Annotated[Session, Depends(get_session)]


def _publication(session: Session, project_id: int, expected_sequence: int | None) -> Publication:
    state = session.get(ProjectState, project_id)
    if state is None or state.current_publication_id is None:
        raise AppError(404, "not_published", "Project has no published analysis")
    publication = session.get(Publication, state.current_publication_id)
    if publication is None or publication.project_id != project_id:
        raise AppError(500, "publication_state_invalid", "Publication state is invalid")
    if expected_sequence is not None and publication.sequence != expected_sequence:
        raise AppError(
            409,
            "publication_changed",
            "The project publication has changed",
            f"Requested {expected_sequence}, current is {publication.sequence}",
        )
    return publication


def _document(
    session: Session, publication: Publication, kind: str, key: str = "main"
) -> dict[str, Any]:
    item = session.get(ReadDocument, (publication.id, kind, key))
    if item is None:
        raise not_found(f"{kind} document")
    return item.payload


def _envelope(publication: Publication, data: dict[str, Any]) -> PublishedEnvelope:
    return PublishedEnvelope(
        project_id=publication.project_id,
        publication_id=publication.id,
        publication_sequence=publication.sequence,
        input_id=publication.input_id,
        data=data,
    )


def _decode_cursor(cursor: str | None) -> int:
    if cursor is None:
        return 0
    try:
        value = base64.urlsafe_b64decode(cursor.encode("ascii") + b"===").decode("ascii")
        offset = int(value)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise AppError(400, "invalid_cursor", "Cursor is invalid") from exc
    if offset < 0:
        raise AppError(400, "invalid_cursor", "Cursor is invalid")
    return offset


def _encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(str(offset).encode("ascii")).decode("ascii").rstrip("=")


def _slice_index(payload: dict[str, Any], cursor: str | None, limit: int) -> dict[str, Any]:
    items = payload.get("items", [])
    if not isinstance(items, list):
        raise AppError(500, "read_document_invalid", "Read document is invalid")
    offset = _decode_cursor(cursor)
    selected = items[offset : offset + limit]
    next_offset = offset + len(selected)
    return {
        **{key: value for key, value in payload.items() if key != "items"},
        "items": selected,
        "next_cursor": _encode_cursor(next_offset) if next_offset < len(items) else None,
    }


@router.get("/overview", response_model=PublishedEnvelope, responses={409: PROBLEM_RESPONSE})
def get_overview(
    project_id: int,
    session: DbSession,
    sequence: Annotated[int | None, Header(alias="X-Publication-Sequence")] = None,
) -> PublishedEnvelope:
    publication = _publication(session, project_id, sequence)
    return _envelope(publication, _document(session, publication, "overview"))


@router.get("/data-objects", response_model=PublishedEnvelope)
def list_data_objects(
    project_id: int,
    session: DbSession,
    sequence: Annotated[int | None, Header(alias="X-Publication-Sequence")] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    query: Annotated[str | None, Query(max_length=200)] = None,
) -> PublishedEnvelope:
    publication = _publication(session, project_id, sequence)
    payload = _document(session, publication, "data_index")
    if query:
        needle = query.casefold()
        items = payload.get("items", [])
        payload = {
            **payload,
            "items": [
                item
                for item in items
                if needle in str(item.get("qualified_name", item.get("name", ""))).casefold()
            ],
        }
    return _envelope(publication, _slice_index(payload, cursor, limit))


@router.get("/data-objects/{object_id}", response_model=PublishedEnvelope)
def get_data_object(
    project_id: int,
    object_id: int,
    session: DbSession,
    sequence: Annotated[int | None, Header(alias="X-Publication-Sequence")] = None,
) -> PublishedEnvelope:
    publication = _publication(session, project_id, sequence)
    return _envelope(publication, _document(session, publication, "data_object", str(object_id)))


@router.get("/flows", response_model=PublishedEnvelope)
def list_flows(
    project_id: int,
    session: DbSession,
    sequence: Annotated[int | None, Header(alias="X-Publication-Sequence")] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> PublishedEnvelope:
    publication = _publication(session, project_id, sequence)
    payload = _slice_index(_document(session, publication, "flow_index"), cursor, limit)
    return _envelope(publication, payload)


@router.get("/flows/{flow_id}", response_model=PublishedEnvelope)
def get_flow(
    project_id: int,
    flow_id: int,
    session: DbSession,
    sequence: Annotated[int | None, Header(alias="X-Publication-Sequence")] = None,
) -> PublishedEnvelope:
    publication = _publication(session, project_id, sequence)
    return _envelope(publication, _document(session, publication, "flow", str(flow_id)))


@router.get("/graphs", response_model=PublishedEnvelope, responses={409: PROBLEM_RESPONSE})
def list_graphs(
    project_id: int,
    session: DbSession,
    sequence: Annotated[int | None, Header(alias="X-Publication-Sequence")] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    graph_kind: Literal[
        "system_context", "control_flow", "data_lineage", "database_er"
    ]
    | None = None,
) -> PublishedEnvelope:
    publication = _publication(session, project_id, sequence)
    payload = _document(session, publication, "graph_index")
    if graph_kind is not None:
        payload = {
            **payload,
            "items": [
                item for item in payload.get("items", []) if item.get("graph_kind") == graph_kind
            ],
        }
    return _envelope(publication, _slice_index(payload, cursor, limit))


@router.get(
    "/graphs/{graph_kind}/{subject_id}",
    response_model=PublishedEnvelope,
    responses={409: PROBLEM_RESPONSE},
)
def get_graph(
    project_id: int,
    graph_kind: Literal[
        "system_context", "control_flow", "data_lineage", "database_er"
    ],
    subject_id: int,
    session: DbSession,
    sequence: Annotated[int | None, Header(alias="X-Publication-Sequence")] = None,
) -> PublishedEnvelope:
    publication = _publication(session, project_id, sequence)
    return _envelope(
        publication,
        _document(session, publication, "graph", f"{graph_kind}:{subject_id}"),
    )


@router.get("/changes", response_model=PublishedEnvelope)
def get_changes(
    project_id: int,
    session: DbSession,
    sequence: Annotated[int | None, Header(alias="X-Publication-Sequence")] = None,
) -> PublishedEnvelope:
    publication = _publication(session, project_id, sequence)
    return _envelope(publication, _document(session, publication, "changes"))


@router.get(
    "/evidence/{evidence_id}",
    response_model=EvidenceOut,
    responses={409: PROBLEM_RESPONSE},
)
def get_evidence(
    project_id: int,
    evidence_id: int,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_settings)],
    sequence: Annotated[int, Header(alias="X-Publication-Sequence")],
) -> EvidenceOut:
    publication = _publication(session, project_id, sequence)
    evidence = session.get(Evidence, evidence_id)
    if evidence is None or evidence.input_id != publication.input_id:
        raise not_found("evidence")
    content = ""
    truncated = False
    language = None
    if evidence.artifact_id is not None:
        artifact = session.get(Artifact, evidence.artifact_id)
        if artifact is None or artifact.project_id != project_id:
            raise not_found("artifact")
        root = settings.artifact_root.resolve()
        path = (root / artifact.storage_key).resolve()
        if not path.is_relative_to(root):
            raise AppError(500, "artifact_path_invalid", "Artifact path is invalid")
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise AppError(
                500,
                "artifact_unavailable",
                "Evidence artifact is unavailable",
            ) from exc
        locator = evidence.locator or {}
        start = locator.get("start_byte")
        end = locator.get("end_byte")
        if isinstance(start, int) and isinstance(end, int) and 0 <= start <= end <= len(raw):
            raw = raw[start:end]
        source_path = str(locator.get("path") or "")
        language = source_adapter_registry.builtin_registry().language_for_path(source_path)
        truncated = len(raw) > settings.evidence_max_bytes
        content = raw[: settings.evidence_max_bytes].decode("utf-8", errors="replace")
    return EvidenceOut(
        id=evidence.id,
        kind=evidence.evidence_kind,
        locator=evidence.locator,
        language=language,
        content=content,
        truncated=truncated,
    )
