from __future__ import annotations

from datetime import UTC, datetime


def _problem(response, status: int, code: str) -> None:  # type: ignore[no-untyped-def]
    assert response.status_code == status, response.text
    assert response.json()["code"] == code


def _published_flow(slug: str, sequence: int, claim_text: str) -> tuple[int, int, int]:
    from a_system.database import SessionLocal
    from a_system.models import (
        AnalysisInput,
        AnalysisJob,
        FactObject,
        Project,
        ProjectState,
        Publication,
        ReadDocument,
    )

    with SessionLocal.begin() as session:
        project = Project(slug=slug, name=slug, default_view="flow")
        session.add(project)
        session.flush()
        state = ProjectState(project_id=project.id)
        analysis_input = AnalysisInput(
            project_id=project.id,
            branch_key="main",
            fingerprint=(slug.encode().hex() + "0" * 64)[:64],
            state="ready",
            config_snapshot={},
            ready_at=datetime.now(UTC),
        )
        target = FactObject(
            project_id=project.id,
            object_kind="java_method",
            stable_key=f"repo:{slug}:flow:submit",
        )
        session.add_all([state, analysis_input, target])
        session.flush()
        job = AnalysisJob(
            project_id=project.id,
            input_id=analysis_input.id,
            job_kind="analyze",
            status="succeeded",
            progress={},
            created_by="scenario-author",
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
        )
        session.add(job)
        session.flush()
        publication = Publication(
            project_id=project.id,
            sequence=sequence,
            input_id=analysis_input.id,
            job_id=job.id,
            status="published",
            summary={},
        )
        session.add(publication)
        session.flush()
        state.current_publication_id = publication.id
        session.add(
            ReadDocument(
                publication_id=publication.id,
                project_id=project.id,
                document_kind="flow",
                document_key=str(target.id),
                payload={
                    "id": target.id,
                    "title": "Submit refund",
                    "summary": "Submit a refund request",
                    "entry_kind": "http",
                    "understanding_status": "valid",
                    "purpose": "Submit a refund request",
                    "completion_meaning": "The request is accepted, not settled.",
                    "nodes": [
                        {"id": 101, "kind": "operation", "label": "Not evidence"}
                    ],
                    "links": [],
                    "evidence": [
                        {"id": 101, "kind": "source", "label": "RefundController.java:42"}
                    ],
                    "explanation": {
                        "title": "Submit refund",
                        "summary": "Submit a refund request",
                        "completion_meaning": "The request is accepted, not settled.",
                        "claims": [
                            {
                                "kind": "issue",
                                "text": claim_text,
                                "support_level": "supported",
                                "evidence_ids": [101],
                            },
                            {
                                "kind": "responsibility",
                                "text": "Operators must distinguish acceptance from settlement.",
                                "support_level": "supported",
                                "evidence_ids": [101],
                            },
                            {
                                "kind": "condition",
                                "text": "Settlement status is checked asynchronously.",
                                "support_level": "supported",
                                "evidence_ids": [101],
                            },
                            {
                                "kind": "issue",
                                "text": "This invalid claim references absent evidence.",
                                "support_level": "supported",
                                "evidence_ids": [999],
                            },
                        ],
                        "limitations": [],
                    },
                },
                checksum="a" * 64,
            )
        )
        session.flush()
        return project.id, target.id, publication.id


def _replace_publication(project_id: int, target_id: int, sequence: int) -> tuple[int, int]:
    from a_system.database import SessionLocal
    from a_system.models import (
        AnalysisInput,
        AnalysisJob,
        FactObject,
        ProjectState,
        Publication,
        ReadDocument,
    )

    with SessionLocal.begin() as session:
        previous_target = session.get(FactObject, target_id)
        assert previous_target is not None
        stable_key = previous_target.stable_key
        previous_target.stable_key = f"{stable_key}:retired:{previous_target.id}"
        current_target = FactObject(
            project_id=project_id,
            object_kind=previous_target.object_kind,
            stable_key=stable_key,
        )
        session.add(current_target)
        session.flush()
        analysis_input = AnalysisInput(
            project_id=project_id,
            branch_key="main",
            fingerprint=(f"replacement-{project_id}-{sequence}".encode().hex() + "0" * 64)[:64],
            state="ready",
            config_snapshot={},
            ready_at=datetime.now(UTC),
        )
        session.add(analysis_input)
        session.flush()
        job = AnalysisJob(
            project_id=project_id,
            input_id=analysis_input.id,
            job_kind="analyze",
            status="succeeded",
            progress={},
            created_by="scenario-author",
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
        )
        session.add(job)
        session.flush()
        publication = Publication(
            project_id=project_id,
            sequence=sequence,
            input_id=analysis_input.id,
            job_id=job.id,
            status="published",
            summary={},
        )
        session.add(publication)
        session.flush()
        state = session.get(ProjectState, project_id)
        assert state is not None
        state.current_publication_id = publication.id
        session.add(
            ReadDocument(
                publication_id=publication.id,
                project_id=project_id,
                document_kind="flow",
                document_key=str(current_target.id),
                payload={
                    "id": current_target.id,
                    "title": "Submit refund",
                    "summary": "Updated explanation",
                    "entry_kind": "http",
                    "understanding_status": "valid",
                    "purpose": "Updated explanation",
                    "completion_meaning": "The request is accepted, not settled.",
                    "nodes": [],
                    "links": [],
                    "evidence": [],
                    "explanation": {
                        "title": "Submit refund",
                        "summary": "Updated explanation",
                        "completion_meaning": "The request is accepted, not settled.",
                        "claims": [
                            {
                                "kind": "issue",
                                "text": "The revised publication contains a different observation.",
                                "support_level": "inferred",
                                "evidence_ids": [],
                            }
                        ],
                        "limitations": [],
                    },
                },
                checksum="b" * 64,
            )
        )
        session.flush()
        return publication.id, current_target.id


def test_published_insight_feedback_survives_updates_and_tracks_resolution(  # type: ignore[no-untyped-def]
    client, tmp_path, monkeypatch
) -> None:
    from sqlalchemy import func, select

    from a_system.database import SessionLocal
    from a_system.models import InsightIssueEvent, Publication

    project_id, target_id, first_publication_id = _published_flow(
        "insight-feedback-scenario",
        1,
        "Accepted status may be confused with completed settlement.",
    )
    reader = {"X-Dev-Role": "reader"}
    created = client.post(
        f"/api/v1/projects/{project_id}/insight-issues",
        headers=reader,
        json={
            "publication_sequence": 1,
            "target_kind": "flow",
            "target_id": target_id,
            "claim_index": 0,
            "note": "This wording led to an incorrect operational assumption.",
        },
    )
    assert created.status_code == 201, created.text
    issue = created.json()
    issue_id = issue["id"]
    assert created.headers["etag"] == '"1"'
    assert issue["source_snapshot"]["claim"]["text"].startswith("Accepted status")
    assert issue["source_snapshot"]["evidence"] == [
        {"id": 101, "kind": "source", "label": "RefundController.java:42"}
    ]
    assert [event["event_kind"] for event in issue["events"]] == ["reported"]
    assert issue["current_target_id"] == target_id
    assert issue["events_next_cursor"] is None

    duplicate = client.post(
        f"/api/v1/projects/{project_id}/insight-issues",
        headers=reader,
        json={
            "publication_sequence": 1,
            "target_kind": "flow",
            "target_id": target_id,
            "claim_index": 0,
        },
    )
    _problem(duplicate, 409, "insight_issue_exists")
    invalid_claim = client.post(
        f"/api/v1/projects/{project_id}/insight-issues",
        headers=reader,
        json={
            "publication_sequence": 1,
            "target_kind": "flow",
            "target_id": target_id,
            "claim_index": 9,
        },
    )
    _problem(invalid_claim, 422, "claim_not_found")

    from a_system import oidc
    from a_system.config import Settings, get_settings
    from a_system.main import app

    client_secret_file = tmp_path / "feedback-oidc-client-secret"
    session_secret_file = tmp_path / "feedback-session-secret"
    client_secret_file.write_text("provider-secret", encoding="utf-8")
    session_secret_file.write_text(
        "feedback-session-signing-secret-with-32-bytes", encoding="utf-8"
    )
    monkeypatch.setenv("A_SYSTEM_OIDC_ISSUER", "https://identity.example.test")
    monkeypatch.setenv("A_SYSTEM_OIDC_CLIENT_ID", "a-system-feedback")
    monkeypatch.setenv(
        "A_SYSTEM_OIDC_REDIRECT_URI", "https://a-system.example.test/auth/callback"
    )
    monkeypatch.setenv("A_SYSTEM_OIDC_CLIENT_SECRET_FILE", str(client_secret_file))
    monkeypatch.setenv("A_SYSTEM_SESSION_SECRET_FILE", str(session_secret_file))
    oidc.get_oidc_config.cache_clear()
    app.dependency_overrides[get_settings] = lambda: Settings(
        auth_mode="oidc", environment="testing"
    )
    session_token = oidc.encode_session(
        subject="feedback-reader", name="Feedback Reader", role="reader"
    )
    second_claim = {
        "publication_sequence": 1,
        "target_kind": "flow",
        "target_id": target_id,
        "claim_index": 1,
    }
    try:
        missing_csrf = client.post(
            f"/api/v1/projects/{project_id}/insight-issues",
            cookies={"a_session": session_token, "a_csrf": "valid-feedback-csrf"},
            json=second_claim,
        )
        _problem(missing_csrf, 403, "csrf_failed")
        wrong_csrf = client.post(
            f"/api/v1/projects/{project_id}/insight-issues",
            headers={"X-CSRF-Token": "wrong"},
            cookies={"a_session": session_token, "a_csrf": "valid-feedback-csrf"},
            json=second_claim,
        )
        _problem(wrong_csrf, 403, "csrf_failed")
        valid_csrf = client.post(
            f"/api/v1/projects/{project_id}/insight-issues",
            headers={"X-CSRF-Token": "valid-feedback-csrf"},
            cookies={"a_session": session_token, "a_csrf": "valid-feedback-csrf"},
            json=second_claim,
        )
        assert valid_csrf.status_code == 201, valid_csrf.text
        second_issue_id = valid_csrf.json()["id"]
        assert valid_csrf.json()["created_by"] == "feedback-reader"
    finally:
        app.dependency_overrides.pop(get_settings, None)
        oidc.get_oidc_config.cache_clear()

    third = client.post(
        f"/api/v1/projects/{project_id}/insight-issues",
        headers=reader,
        json={
            "publication_sequence": 1,
            "target_kind": "flow",
            "target_id": target_id,
            "claim_index": 2,
        },
    )
    assert third.status_code == 201, third.text
    third_issue_id = third.json()["id"]
    missing_evidence = client.post(
        f"/api/v1/projects/{project_id}/insight-issues",
        headers=reader,
        json={
            "publication_sequence": 1,
            "target_kind": "flow",
            "target_id": target_id,
            "claim_index": 3,
        },
    )
    _problem(missing_evidence, 500, "published_claim_invalid")

    first_page = client.get(
        f"/api/v1/projects/{project_id}/insight-issues",
        params={"limit": 2},
        headers=reader,
    )
    assert first_page.status_code == 200, first_page.text
    assert [item["id"] for item in first_page.json()] == [
        third_issue_id,
        second_issue_id,
    ]
    second_page = client.get(
        f"/api/v1/projects/{project_id}/insight-issues",
        params={"limit": 2, "cursor": second_issue_id},
        headers=reader,
    )
    assert [item["id"] for item in second_page.json()] == [issue_id]

    commented = client.post(
        f"/api/v1/projects/{project_id}/insight-issues/{issue_id}/comments",
        headers=reader,
        json={"note": "Reproduced against the current business runbook."},
    )
    assert commented.status_code == 201, commented.text
    assert commented.headers["etag"] == '"2"'
    assert [event["event_kind"] for event in commented.json()["events"]] == [
        "reported",
        "commented",
    ]

    second_publication_id, current_target_id = _replace_publication(
        project_id, target_id, 2
    )
    assert current_target_id != target_id
    tracked = client.get(
        f"/api/v1/projects/{project_id}/insight-issues",
        params={
            "target_kind": "flow",
            "target_id": current_target_id,
            "status": "open",
        },
        headers=reader,
    )
    assert tracked.status_code == 200, tracked.text
    assert [item["id"] for item in tracked.json()] == [
        third_issue_id,
        second_issue_id,
        issue_id,
    ]
    assert all(item["source_publication_sequence"] == 1 for item in tracked.json())
    assert all(item["current_target_id"] == current_target_id for item in tracked.json())

    with SessionLocal.begin() as session:
        first = session.get(Publication, first_publication_id)
        assert first is not None
        session.delete(first)
    after_cleanup = client.get(
        f"/api/v1/projects/{project_id}/insight-issues/{issue_id}", headers=reader
    )
    assert after_cleanup.status_code == 200, after_cleanup.text
    assert after_cleanup.json()["source_snapshot"]["claim"]["text"].startswith("Accepted")
    assert after_cleanup.json()["current_target_id"] == current_target_id

    reader_resolve = client.patch(
        f"/api/v1/projects/{project_id}/insight-issues/{issue_id}",
        headers={**reader, "If-Match": '"2"'},
        json={"status": "resolved", "note": "Not authorized."},
    )
    _problem(reader_resolve, 403, "permission_denied")
    stale = client.patch(
        f"/api/v1/projects/{project_id}/insight-issues/{issue_id}",
        headers={"If-Match": '"1"'},
        json={"status": "resolved", "note": "The wording and supporting evidence were corrected."},
    )
    _problem(stale, 412, "revision_changed")
    resolved = client.patch(
        f"/api/v1/projects/{project_id}/insight-issues/{issue_id}",
        headers={"If-Match": '"2"'},
        json={"status": "resolved", "note": "The wording and supporting evidence were corrected."},
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.headers["etag"] == '"3"'
    assert resolved.json()["status"] == "resolved"
    reopened = client.patch(
        f"/api/v1/projects/{project_id}/insight-issues/{issue_id}",
        headers={"If-Match": '"3"'},
        json={"status": "open", "note": "A later run shows the ambiguity remains."},
    )
    assert reopened.status_code == 200, reopened.text
    assert reopened.headers["etag"] == '"4"'
    assert [event["event_kind"] for event in reopened.json()["events"]] == [
        "reported",
        "commented",
        "resolved",
        "reopened",
    ]
    recent_events = client.get(
        f"/api/v1/projects/{project_id}/insight-issues/{issue_id}",
        params={"event_limit": 2},
        headers=reader,
    ).json()
    assert [event["event_kind"] for event in recent_events["events"]] == [
        "resolved",
        "reopened",
    ]
    assert isinstance(recent_events["events_next_cursor"], int)
    older_events = client.get(
        f"/api/v1/projects/{project_id}/insight-issues/{issue_id}",
        params={
            "event_limit": 2,
            "event_cursor": recent_events["events_next_cursor"],
        },
        headers=reader,
    ).json()
    assert [event["event_kind"] for event in older_events["events"]] == [
        "reported",
        "commented",
    ]
    assert older_events["events_next_cursor"] is None
    assert client.delete(
        f"/api/v1/projects/{project_id}/insight-issues/{issue_id}"
    ).status_code == 405
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count()).select_from(InsightIssueEvent).where(
                InsightIssueEvent.issue_id == issue_id
            )
        ) == 4
        assert session.get(Publication, second_publication_id) is not None
