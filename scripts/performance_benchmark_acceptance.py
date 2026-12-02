#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "scripts/performance_benchmark.py"
EXPECTED = {
    "java_lines": 100_000,
    "source_files": 1_000,
    "code_symbols": 30_000,
    "tool_relations": 150_000,
    "tables": 300,
    "columns": 5_000,
    "constraints_indexes": 1_500,
    "major_flows": 20,
    "core_objects": 50,
}
SOURCE_REVISION = "1" * 64
BUILD_DIGEST = "2" * 64


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "backend") + os.pathsep + environment.get(
        "PYTHONPATH", ""
    )
    return subprocess.run(
        [sys.executable, str(GENERATOR), *args],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="a_system_performance_benchmark_") as raw:
        workspace = Path(raw)
        first = workspace / "first"
        second = workspace / "second"
        generated = _run(
            "generate",
            str(first),
            "--source-revision",
            SOURCE_REVISION,
            "--build-digest",
            BUILD_DIGEST,
        )
        if generated.returncode != 0:
            raise AssertionError(f"benchmark generation failed: {generated.stderr}")
        verified = _run("verify", str(first))
        if verified.returncode != 0:
            raise AssertionError(f"benchmark verification failed: {verified.stderr}")
        manifest = json.loads(verified.stdout)
        if manifest.get("benchmark") != EXPECTED:
            raise AssertionError("benchmark counts do not match the fixed P5 scale")
        if manifest.get("source_revision") != SOURCE_REVISION or manifest.get(
            "build_digest"
        ) != BUILD_DIGEST:
            raise AssertionError("benchmark manifest is not bound to the candidate")
        regenerated = _run(
            "generate",
            str(second),
            "--source-revision",
            SOURCE_REVISION,
            "--build-digest",
            BUILD_DIGEST,
        )
        if regenerated.returncode != 0:
            raise AssertionError(f"second benchmark generation failed: {regenerated.stderr}")
        second_manifest = json.loads(regenerated.stdout)
        if second_manifest != manifest:
            raise AssertionError("benchmark generation is not deterministic")
        target = first / "java/src/main/java/benchmark/generated/Benchmark0000.java"
        target.write_text(target.read_text(encoding="utf-8") + "// tampered\n", encoding="utf-8")
        tampered = _run("verify", str(first))
        if tampered.returncode == 0:
            raise AssertionError("benchmark verifier accepted a modified payload")
    print(
        "performance_benchmark_ok java_lines=100000 source_files=1000 "
        "symbols=30000 relations=150000 tables=300 columns=5000 "
        "constraints_indexes=1500 flows=20 core_objects=50 deterministic=true tamper_rejected=true"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
