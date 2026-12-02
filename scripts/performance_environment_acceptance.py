from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COLLECTOR = ROOT / "scripts" / "performance_environment.py"
SOURCE = "a" * 64
BUILD = "b" * 64

DOCKER = r'''#!/bin/sh
if [ "$1" = "info" ]; then
  printf '{"NCPU":10,"MemTotal":%s}\n' "${FAKE_MEMORY:-17179869184}"
  exit 0
fi
if [ "$1" = "compose" ]; then
  for service do :; done
  printf '%s-id\n' "$service"
  exit 0
fi
if [ "$1" = "inspect" ]; then
  id="$2"
  image="sha256:dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd"
  case "$id" in
    web-id|worker-id) image="sha256:${FAKE_APP_IMAGE:-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb}" ;;
  esac
  printf '[{"Id":"%s","Image":"%s","State":{"Running":true}}]\n' "$id" "$image"
  exit 0
fi
exit 2
'''

DISKUTIL = r'''#!/bin/sh
cat <<'EOF'
   Device / Media Name:       Contract SSD
   Solid State:               Yes
EOF
'''
FINDMNT = "#!/bin/sh\nprintf '/dev/fake\\n'\n"
LSBLK = "#!/bin/sh\nprintf '0 Contract SSD\\n'\n"


def _run(workspace: Path, output: Path, environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    compose = workspace / "compose.yaml"
    compose.write_text("services: {}\n", encoding="utf-8")
    return subprocess.run(
        [
            sys.executable,
            str(COLLECTOR),
            "--output",
            str(output),
            "--source-revision",
            SOURCE,
            "--build-digest",
            BUILD,
            "--compose-file",
            str(compose),
        ],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="a_system_performance_environment_") as value:
        workspace = Path(value)
        tools = workspace / "tools"
        tools.mkdir()
        docker = tools / "docker"
        diskutil = tools / "diskutil"
        findmnt = tools / "findmnt"
        lsblk = tools / "lsblk"
        docker.write_text(DOCKER, encoding="utf-8")
        diskutil.write_text(DISKUTIL, encoding="utf-8")
        findmnt.write_text(FINDMNT, encoding="utf-8")
        lsblk.write_text(LSBLK, encoding="utf-8")
        docker.chmod(0o700)
        diskutil.chmod(0o700)
        findmnt.chmod(0o700)
        lsblk.chmod(0o700)
        environment = os.environ | {"PATH": f"{tools}:{os.environ['PATH']}"}

        passed_path = workspace / "environment.json"
        passed = _run(workspace, passed_path, environment)
        if passed.returncode != 0:
            raise AssertionError(passed.stderr or passed.stdout)
        evidence = json.loads(passed_path.read_text(encoding="utf-8"))
        if evidence["host"]["cpu_count"] != 10 or evidence["host"]["memory_bytes"] != 16 * 1024**3:
            raise AssertionError("collector did not use Docker daemon capacity")
        if evidence["topology"]["services"]["web"]["image_id"] != f"sha256:{BUILD}":
            raise AssertionError("collector did not bind the candidate Web image")

        low_memory_path = workspace / "low-memory.json"
        low_memory = _run(
            workspace,
            low_memory_path,
            environment | {"FAKE_MEMORY": str(16 * 1024**3 - 1)},
        )
        if low_memory.returncode != 1 or low_memory_path.exists():
            raise AssertionError("collector accepted a Docker daemon below 16 GiB")

        wrong_image_path = workspace / "wrong-image.json"
        wrong_image = _run(
            workspace,
            wrong_image_path,
            environment | {"FAKE_APP_IMAGE": "e" * 64},
        )
        if wrong_image.returncode != 1 or wrong_image_path.exists():
            raise AssertionError("collector accepted a different candidate image")

    print(
        json.dumps(
            {
                "candidate_image_bound": True,
                "environment_scenarios": 3,
                "low_memory_rejected": True,
                "status": "passed",
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
