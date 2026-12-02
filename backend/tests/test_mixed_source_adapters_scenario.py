from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from sqlalchemy import select

from a_system.database import SessionLocal
from a_system.models import FactObject, FactRelation, FactVersion, InputFact


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_mixed_web_and_shell_repository_uses_registered_adapters(client) -> None:  # type: ignore[no-untyped-def]
    import a_system.analysis as analysis_module
    import a_system.api.reading as reading_module
    import a_system.source_adapters.registry as registry_module
    import a_system.worker as worker_module

    registry = registry_module.builtin_registry()
    assert len(registry.adapters) == 8
    assert len(registry.suffixes) == 25
    assert sum(len(adapter.suffixes) for adapter in registry.adapters) == 25
    assert set(registry.suffix_languages) == set(registry.suffixes)

    core_source = "\n".join(
        Path(module.__file__).read_text(encoding="utf-8")
        for module in (analysis_module, reading_module)
    )
    for suffix in (
        ".java",
        ".py",
        ".js",
        ".ts",
        ".html",
        ".sh",
        ".go",
        ".json",
        ".yaml",
        ".toml",
        ".ini",
        ".properties",
        ".sql",
    ):
        assert f'"{suffix}"' not in core_source
        assert f"'{suffix}'" not in core_source

    fixture = Path(__file__).parents[2] / "fixtures/mixed-web-shell"
    repository_path = Path(os.environ["A_SYSTEM_ARTIFACT_ROOT"]).parent / "mixed-web-shell"
    shutil.copytree(fixture, repository_path)
    _git(repository_path, "init", "-b", "main")
    _git(repository_path, "config", "user.name", "Mixed Adapter Contract")
    _git(repository_path, "config", "user.email", "mixed-adapter@example.invalid")
    _git(repository_path, "add", ".")
    _git(repository_path, "commit", "-m", "mixed adapter fixture")

    created = client.post(
        "/api/v1/projects",
        json={"slug": "mixed-web-shell", "name": "Mixed Web and Shell"},
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    repository = client.post(
        f"/api/v1/projects/{project_id}/repositories",
        json={"name": "mixed-web-shell", "local_path": str(repository_path)},
    )
    assert repository.status_code == 201, repository.text

    queued = client.post(
        f"/api/v1/projects/{project_id}/analyses",
        headers={"Idempotency-Key": "mixed-adapter-v1"},
        json={"reason": "mixed adapter scenario", "generate_core_understanding": False},
    )
    assert queued.status_code == 202, queued.text
    assert worker_module.run_once(worker_id="mixed-adapter-scenario") is True
    job = client.get(f"/api/v1/jobs/{queued.json()['id']}").json()
    assert job["status"] == "succeeded", job

    overview = client.get(f"/api/v1/projects/{project_id}/overview").json()
    capabilities = {item["key"] for item in overview["data"]["capabilities"]}
    assert {
        "javascript_typescript_syntax",
        "ecmascript_modules",
        "html_structure",
        "html_references",
        "shell_syntax",
        "shell_data_flow",
        "go_syntax",
        "configuration_structure",
        "configuration_references",
        "postgresql_sql",
    } <= capabilities
    tools = {item["tool"]: item for item in overview["data"]["tool_runs"]}
    assert {
        "tree-sitter-javascript",
        "tree-sitter-typescript",
        "tree-sitter-html",
        "tree-sitter-bash",
        "tree-sitter-go",
        "configuration-parser",
        "pyyaml",
    } <= tools.keys()
    assert all(
        tools[key]["status"] == "complete"
        for key in tools
        if key.startswith("tree-sitter")
    )

    with SessionLocal() as session:
        facts = list(
            session.scalars(select(FactObject).where(FactObject.project_id == project_id))
        )
        kinds = {item.object_kind for item in facts}
        assert {
            "javascript_module",
            "javascript_function",
            "typescript_module",
            "typescript_interface",
            "typescript_type",
            "typescript_enum",
            "typescript_class",
            "typescript_method",
            "html_document",
            "html_form",
            "html_script",
            "html_link",
            "shell_function",
            "shell_command",
            "shell_variable",
            "go_package",
            "go_import",
            "go_function",
            "go_method",
            "go_struct",
            "go_interface",
            "config_document",
            "config_section",
            "config_key",
            "sql_file",
            "sql_template",
        } <= kinds

        relation_kinds = set(
            session.scalars(
                select(FactRelation.relation_kind).where(
                    FactRelation.input_id == job["input_id"]
                )
            )
        )
        assert {
            "ecmascript_import",
            "ecmascript_export",
            "ecmascript_call",
            "html_form_action",
            "html_script_reference",
            "html_stylesheet_reference",
            "shell_function_call",
            "shell_source",
            "shell_variable_read",
            "shell_variable_write",
            "shell_file_write",
            "go_import",
            "go_call",
            "config_reference",
            "sql_table_reference",
        } <= relation_kinds

        config_attributes = list(
            session.scalars(
                select(FactVersion.attributes)
                .join(InputFact, InputFact.fact_version_id == FactVersion.id)
                .join(FactObject, FactObject.id == InputFact.object_id)
                .where(
                    InputFact.input_id == job["input_id"],
                    FactObject.object_kind.in_(
                        {"config_document", "config_section", "config_key"}
                    ),
                )
            )
        )
        assert "DATABASE_PASSWORD" not in repr(config_attributes)
        assert "mixed-fixture" not in repr(config_attributes)

        config_relations = list(
            session.scalars(
                select(FactRelation).where(
                    FactRelation.input_id == job["input_id"],
                    FactRelation.relation_kind == "config_reference",
                )
            )
        )
        serialized_config_relations = repr(
            [(item.unresolved_target, item.attributes) for item in config_relations]
        )
        assert "DATABASE_PASSWORD" not in serialized_config_relations
        assert "mixed-fixture" not in serialized_config_relations
        assert "/api/users" not in serialized_config_relations

        sql_rows = list(
            session.execute(
                select(FactObject.id, FactVersion)
                .join(InputFact, InputFact.fact_version_id == FactVersion.id)
                .join(FactObject, FactObject.id == InputFact.object_id)
                .where(
                    InputFact.input_id == job["input_id"],
                    FactObject.object_kind == "sql_template",
                )
            )
        )
        sql_versions = [version for _object_id, version in sql_rows]
        standalone_sql = next(
            item
            for item in sql_versions
            if item.attributes["source_path"] == "database/report.sql"
        )
        assert set(standalone_sql.attributes["access_kinds"]) == {"read", "update"}
        assert {"refund_id", "request_no", "status"} <= set(
            standalone_sql.attributes["column_references"]
        )
        empty_sql = next(
            item
            for item in sql_versions
            if item.attributes["source_path"] == "database/empty.sql"
        )
        assert empty_sql.attributes["sql_parse_status"] == "unparsed"
        assert empty_sql.attributes["table_references"] == []

        embedded_by_kind = {
            kind: [
                (object_id, version)
                for object_id, version in sql_rows
                if version.attributes["statement_kind"] == kind
            ]
            for kind in {
                "ecmascript_database_api",
                "go_database_sql",
                "psql_command",
            }
        }
        assert {
            "ecmascript_database_api",
            "go_database_sql",
            "psql_command",
        } <= {kind for kind, rows in embedded_by_kind.items() if rows}
        for rows in embedded_by_kind.values():
            assert any(not version.attributes["dynamic"] for _object_id, version in rows)
            assert any(version.attributes["dynamic"] for _object_id, version in rows)

        dynamic_sql = [item for item in sql_versions if item.attributes.get("dynamic")]
        assert len(dynamic_sql) >= 3
        assert all(item.attributes["raw_text"] is None for item in dynamic_sql)
        assert all(item.attributes["table_references"] == [] for item in dynamic_sql)

        sql_relations = list(
            session.scalars(
                select(FactRelation).where(
                    FactRelation.input_id == job["input_id"],
                    FactRelation.relation_kind == "sql_table_reference",
                )
            )
        )
        relations_by_source: dict[int, set[str]] = {}
        for relation in sql_relations:
            relations_by_source.setdefault(relation.from_object_id, set()).add(
                relation.unresolved_target or ""
            )
        expected_targets = {
            "ecmascript_database_api": {"audit_log"},
            "go_database_sql": {"users", "local_open"},
            "psql_command": {"business.refund"},
        }
        for kind, targets in expected_targets.items():
            source_ids = {object_id for object_id, _version in embedded_by_kind[kind]}
            actual = set().union(
                *(relations_by_source.get(object_id, set()) for object_id in source_ids)
            )
            assert targets <= actual
        dynamic_ids = {
            object_id
            for rows in embedded_by_kind.values()
            for object_id, version in rows
            if version.attributes["dynamic"]
        }
        assert all(object_id not in relations_by_source for object_id in dynamic_ids)
        assert "fake_table" not in {
            relation.unresolved_target for relation in sql_relations
        }

        html_form = next(item for item in facts if item.object_kind == "html_form")
        form_version = session.scalar(
            select(FactVersion)
            .join(InputFact, InputFact.fact_version_id == FactVersion.id)
            .where(
                InputFact.input_id == job["input_id"],
                InputFact.object_id == html_form.id,
            )
        )
        assert form_version is not None
        assert form_version.primary_evidence_id is not None
        evidence_id = form_version.primary_evidence_id

    sequence = overview["publication_sequence"]
    evidence = client.get(
        f"/api/v1/projects/{project_id}/evidence/{evidence_id}",
        headers={"X-Publication-Sequence": str(sequence)},
    )
    assert evidence.status_code == 200, evidence.text
    assert evidence.json()["language"] == "html"
    assert '<form id="user-form" action="/api/users">' in evidence.json()["content"]
