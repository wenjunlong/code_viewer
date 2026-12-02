from __future__ import annotations

import os
import subprocess
from pathlib import Path

from sqlalchemy import select

from a_system.database import SessionLocal
from a_system.models import FactObject, FactRelation
from a_system.source_adapters import (
    AdapterResult,
    Capability,
    EvidenceRef,
    FactDraft,
    FlowDraft,
    FlowLinkDraft,
    FlowNodeDraft,
    RelationDraft,
    Tool,
    relation_key,
    stable_component,
)
from a_system.source_adapters.registry import AdapterRegistry


class FixtureLanguageAdapter:
    key = "fixture-language"
    suffixes = frozenset({".fixturelang"})
    suffix_languages = {".fixturelang": "fixture"}
    capabilities = (Capability("fixture_language", "Fixture language"),)
    tools = (Tool("fixture-parser", "application"),)

    def analyze(
        self,
        *,
        repository_name: str,
        files: tuple[tuple[str, bytes], ...],
    ) -> AdapterResult:
        path, _content = files[0]
        evidence = EvidenceRef(path=path, label="fixture entry")
        prefix = f"repo:{stable_component(repository_name)}:fixture"
        entry_key = f"{prefix}:entry"
        step_key = f"{prefix}:step"
        return AdapterResult(
            facts=[
                FactDraft(
                    stable_key=entry_key,
                    object_kind="fixture_entry",
                    name="entry",
                    qualified_name="fixture.entry",
                    attributes={"repository_name": repository_name, "source_path": path},
                    evidence=evidence,
                ),
                FactDraft(
                    stable_key=step_key,
                    object_kind="fixture_step",
                    name="step",
                    qualified_name="fixture.step",
                    attributes={"repository_name": repository_name, "source_path": path},
                    evidence=evidence,
                ),
            ],
            relations=[
                RelationDraft(
                    relation_key=relation_key("fixture_next", entry_key, step_key),
                    relation_kind="fixture_next",
                    from_key=entry_key,
                    to_key=step_key,
                    unresolved_target=None,
                    certainty="declared",
                    attributes={},
                    evidence=evidence,
                )
            ],
            flows=[
                FlowDraft(
                    entry_fact_key=entry_key,
                    title="Fixture entry flow",
                    summary="Flow supplied by a registered source adapter.",
                    entry_kind="fixture_entry",
                    nodes=[
                        FlowNodeDraft(
                            id=1,
                            kind="entry",
                            title="entry",
                            summary="Fixture entry",
                            order=0,
                            certainty="declared",
                            evidence=[evidence],
                        ),
                        FlowNodeDraft(
                            id=2,
                            kind="step",
                            title="step",
                            summary="Fixture step",
                            order=1,
                            certainty="declared",
                            evidence=[evidence],
                        ),
                    ],
                    links=[FlowLinkDraft(1, 2, "next", None, "declared")],
                    evidence=[evidence],
                )
            ],
        )


class DuplicateFixtureSuffixAdapter(FixtureLanguageAdapter):
    key = "duplicate-fixture-language"


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_registered_adapter_drives_the_complete_analysis_contract(client, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import a_system.analysis as analysis_module
    import a_system.source_adapters.registry as registry_module
    import a_system.worker as worker_module

    core_source = Path(analysis_module.__file__).read_text(encoding="utf-8")
    assert ".java" not in core_source
    assert ".py" not in core_source

    original = registry_module.builtin_registry()
    try:
        AdapterRegistry(
            (*original.adapters, FixtureLanguageAdapter(), DuplicateFixtureSuffixAdapter())
        )
    except ValueError as exc:
        assert "source suffix" in str(exc)
    else:
        raise AssertionError("registry accepted two adapters for the same suffix")
    registry = AdapterRegistry((*original.adapters, FixtureLanguageAdapter()))
    monkeypatch.setattr(registry_module, "builtin_registry", lambda: registry)

    repository_path = Path(os.environ["A_SYSTEM_ARTIFACT_ROOT"]).parent / "adapter-contract"
    repository_path.mkdir()
    (repository_path / "service.fixturelang").write_text(
        "entry -> step\n", encoding="utf-8"
    )
    _git(repository_path, "init", "-b", "main")
    _git(repository_path, "config", "user.name", "Adapter Contract")
    _git(repository_path, "config", "user.email", "adapter@example.invalid")
    _git(repository_path, "add", ".")
    _git(repository_path, "commit", "-m", "adapter fixture")

    created = client.post(
        "/api/v1/projects",
        json={"slug": "adapter-contract", "name": "Adapter Contract"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    repository = client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "adapter-contract", "local_path": str(repository_path)},
    )
    assert repository.status_code == 201, repository.text

    queued = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": "adapter-contract-v1"},
        json={"reason": "adapter contract", "generate_core_understanding": False},
    )
    assert queued.status_code == 202, queued.text
    assert worker_module.run_once(worker_id="adapter-contract-scenario") is True
    job = client.get(f"/api/v1/jobs/{queued.json()['id']}").json()
    assert job["status"] == "succeeded", job

    overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
    sequence = overview["publication_sequence"]
    assert "fixture_language" in {
        item["key"] for item in overview["data"]["capabilities"]
    }
    assert "fixture-parser" in {
        item["tool"] for item in overview["data"]["tool_runs"]
    }

    with SessionLocal() as session:
        facts = list(
            session.scalars(select(FactObject).where(FactObject.project_id == project_id))
        )
        fact_by_key = {item.stable_key: item for item in facts}
        entry_key = "repo:adapter-contract:fixture:entry"
        step_key = "repo:adapter-contract:fixture:step"
        assert {entry_key, step_key} <= fact_by_key.keys()
        relation = session.scalar(
            select(FactRelation).where(
                FactRelation.input_id == job["input_id"],
                FactRelation.relation_kind == "fixture_next",
            )
        )
        assert relation is not None
        assert relation.from_object_id == fact_by_key[entry_key].id
        assert relation.to_object_id == fact_by_key[step_key].id

    flows = client.get(
        f"/api/v1/projects/{project_id}/flows",
        headers={"X-Publication-Sequence": str(sequence)},
    ).json()["data"]["items"]
    flow_summary = next(item for item in flows if item["title"] == "Fixture entry flow")
    flow = client.get(
        f"/api/v1/projects/{project_id}/flows/{flow_summary['id']}",
        headers={"X-Publication-Sequence": str(sequence)},
    ).json()["data"]
    assert [node["title"] for node in flow["nodes"]] == ["entry", "step"]
    evidence_id = flow["nodes"][0]["evidence"][0]["id"]
    evidence = client.get(
        f"/api/v1/projects/{project_id}/evidence/{evidence_id}",
        headers={"X-Publication-Sequence": str(sequence)},
    )
    assert evidence.status_code == 200, evidence.text
    assert evidence.json()["content"] == "entry -> step\n"
