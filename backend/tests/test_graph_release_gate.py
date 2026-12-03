from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest


def _gate_module() -> ModuleType:
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    sys.path.insert(0, str(scripts))
    try:
        return importlib.import_module("repository_gate_decision")
    finally:
        sys.path.remove(str(scripts))


def _write_json(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


def _g02_files(tmp_path: Path, graph_specs: set[str]) -> dict[str, Path]:
    mock_specs = [
        {
            "title": title,
            "tests": [
                {"projectName": project, "results": [{"status": "passed"}]}
                for project in ("desktop", "mobile")
            ],
        }
        for title in sorted(graph_specs)
    ]
    mock_specs.append(
        {
            "title": "其他阅读旅程",
            "tests": [
                {"projectName": project, "results": [{"status": "passed"}]}
                for project in ("desktop", "mobile")
            ],
        }
    )
    files = {
        "package-lock.json": _write_json(
            tmp_path / "package-lock.json",
            {"name": "graph-gate", "lockfileVersion": 3, "packages": {}},
        ),
        "dist-index.html": tmp_path / "dist-index.html",
        "mock-results.json": _write_json(
            tmp_path / "mock-results.json", {"suites": [{"specs": mock_specs}]}
        ),
        "real-api-results.json": _write_json(
            tmp_path / "real-api-results.json",
            {
                "suites": [
                    {
                        "specs": [
                            {
                                "title": "真实 API smoke",
                                "tests": [
                                    {
                                        "projectName": "real-api",
                                        "results": [{"status": "passed"}],
                                    }
                                ],
                            }
                        ]
                    }
                ]
            },
        ),
        "fastapi.log": tmp_path / "fastapi.log",
        "worker.log": tmp_path / "worker.log",
    }
    files["dist-index.html"].write_text("<html><script></script></html>", encoding="utf-8")
    files["fastapi.log"].write_text("ok\n", encoding="utf-8")
    files["worker.log"].write_text("ok\n", encoding="utf-8")
    return files


def test_g02_requires_every_graph_journey_on_desktop_and_mobile(tmp_path: Path) -> None:
    gate = _gate_module()
    files = _g02_files(tmp_path, gate.REQUIRED_GRAPH_SPECS)

    gate._validate_gate_files("G02", files, None)

    report = json.loads(files["mock-results.json"].read_text(encoding="utf-8"))
    report["suites"][0]["specs"][0]["tests"] = [
        {"projectName": "desktop", "results": [{"status": "passed"}]}
    ]
    report["suites"][0]["specs"][-1]["tests"].append(
        {"projectName": "mobile", "results": [{"status": "passed"}]}
    )
    _write_json(files["mock-results.json"], report)
    with pytest.raises(gate.DecisionError, match="missing required desktop/mobile graph journeys"):
        gate._validate_gate_files("G02", files, None)
