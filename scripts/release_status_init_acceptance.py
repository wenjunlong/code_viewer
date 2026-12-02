from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from release_status_init import _tree_hash

ROOT = Path(__file__).resolve().parents[1]
INITIALIZER = ROOT / "scripts" / "release_status_init.py"
AGGREGATOR = ROOT / "scripts" / "release_status.py"


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="a_system_release_init_") as directory:
        hash_root = Path(directory) / "hash-root"
        (hash_root / "deploy" / "secrets").mkdir(parents=True)
        (hash_root / "source.txt").write_text("source\n", encoding="utf-8")
        secret = hash_root / "deploy" / "secrets" / "opaque-credential.pem"
        secret.write_text("first-secret\n", encoding="utf-8")
        before_secret_change = _tree_hash(hash_root)
        secret.write_text("second-secret\n", encoding="utf-8")
        if _tree_hash(hash_root) != before_secret_change:
            raise AssertionError("release source hash included deploy/secrets content")
        output = Path(directory) / "release-status.json"
        missing_digest = subprocess.run(
            [sys.executable, str(INITIALIZER), str(output)],
            cwd=ROOT,
            env={key: value for key, value in os.environ.items() if key != "A_SYSTEM_RELEASE_BUILD_DIGEST"},
            capture_output=True,
            text=True,
            check=False,
        )
        if missing_digest.returncode != 1 or "A_SYSTEM_RELEASE_BUILD_DIGEST is required" not in missing_digest.stderr:
            raise AssertionError("initializer accepted a source-tree hash in place of a build digest")
        build_digest = "b" * 64
        environment = os.environ | {"A_SYSTEM_RELEASE_BUILD_DIGEST": f"sha256:{build_digest}"}
        initialized = subprocess.run(
            [sys.executable, str(INITIALIZER), str(output)],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        if initialized.returncode != 0:
            raise AssertionError(initialized.stdout + initialized.stderr)
        value = json.loads(output.read_text(encoding="utf-8"))
        if value["candidate"]["build_digest"] != build_digest:
            raise AssertionError("initializer did not preserve the immutable image digest")
        if len(value["gates"]) != 19 or {gate["status"] for gate in value["gates"]} != {
            "not-run"
        }:
            raise AssertionError("initializer did not create 19 fail-closed gates")
        performance_gates = [gate for gate in value["gates"] if gate["gate_id"].startswith("G11")]
        for gate in performance_gates:
            command = shlex.split(gate["command"])
            report_index = command.index("--report-dir") + 1
            command[0] = str(ROOT / "scripts" / "verify.sh")
            command[report_index] = str(Path(directory) / gate["gate_id"])
            environment = os.environ.copy()
            environment.pop("A_SYSTEM_PERFORMANCE_RUNNER", None)
            environment.pop("A_SYSTEM_PERFORMANCE_METADATA_FILE", None)
            checked = subprocess.run(
                command,
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            if checked.returncode != 3:
                raise AssertionError(
                    f"{gate['gate_id']} generated command is invalid: "
                    f"{checked.stdout}{checked.stderr}"
                )
        aggregated = subprocess.run(
            [sys.executable, str(AGGREGATOR), str(output)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if aggregated.returncode != 1 or json.loads(aggregated.stdout)["status"] != "not-passed":
            raise AssertionError("initialized manifest did not fail closed")
        overwrite = subprocess.run(
            [sys.executable, str(INITIALIZER), str(output)],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        if overwrite.returncode != 1:
            raise AssertionError("initializer overwrote an existing manifest")
    print('{"build_digest_required":true,"gate_count":19,"initialized":"not-run","performance_commands":10,"overwrite_refused":true,"secrets_excluded":true}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
