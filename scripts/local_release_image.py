from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from argparse import Namespace
from datetime import UTC, datetime
from pathlib import Path

from release_image_artifact import create
from release_status_init import ROOT, _source_revision

HASH = re.compile(r"^[0-9a-f]{64}$")
INVOCATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_step(
    *,
    name: str,
    logical_command: list[str],
    actual_command: list[str],
    directory: Path,
    docker: str,
    source_revision: str,
) -> dict[str, object]:
    if _source_revision(ROOT) != source_revision:
        raise ValueError(f"source tree changed before docker {name}")
    result = subprocess.run(actual_command, capture_output=True, check=False)
    stdout = directory / f"{name}.stdout.log"
    stderr = directory / f"{name}.stderr.log"
    with stdout.open("xb") as handle:
        handle.write(result.stdout)
    with stderr.open("xb") as handle:
        handle.write(result.stderr)
    step = {
        "name": name,
        "command": logical_command,
        "exit_code": result.returncode,
        "stdout": {"path": stdout.name, "sha256": _sha256(stdout)},
        "stderr": {"path": stderr.name, "sha256": _sha256(stderr)},
    }
    if result.returncode != 0:
        raise ValueError(f"docker {name} failed with exit code {result.returncode}")
    if actual_command[0] != docker:
        raise ValueError("docker command identity changed")
    if _source_revision(ROOT) != source_revision:
        raise ValueError(f"source tree changed during docker {name}")
    return step


def build(args: argparse.Namespace) -> dict[str, object]:
    context = args.context.resolve(strict=True)
    dockerfile = args.dockerfile.resolve(strict=True)
    if context != ROOT.resolve() or dockerfile != (ROOT / "backend" / "Dockerfile").resolve():
        raise ValueError("build context and Dockerfile must be the repository release inputs")
    if len(args.source_revision) != 64 or HASH.fullmatch(args.source_revision) is None:
        raise ValueError("local image production requires a 64-character source revision")
    if INVOCATION_ID.fullmatch(args.invocation_id) is None:
        raise ValueError("local image invocation ID is invalid")
    if _source_revision(ROOT) != args.source_revision:
        raise ValueError("declared source revision differs from the repository source tree")
    outputs = [args.archive.resolve(), args.manifest.resolve(), args.descriptor.resolve()]
    if len({path.parent for path in outputs}) != 1 or any(path.exists() for path in outputs):
        raise ValueError("archive, manifest, and descriptor must be new files in one directory")
    directory = outputs[0].parent
    directory.mkdir(parents=True, exist_ok=True)
    archive, manifest, descriptor = outputs
    logs = [directory / f"{name}.{stream}.log" for name in ("build", "inspect", "save") for stream in ("stdout", "stderr")]
    if any(path.exists() or path.is_symlink() for path in logs):
        raise ValueError("local image build logs must not already exist or be symbolic")
    docker = os.environ.get("DOCKER_BIN", "docker")
    version = subprocess.run(
        [docker, "--version"], capture_output=True, text=True, check=False
    )
    if version.returncode != 0 or not (version.stdout or version.stderr).strip():
        raise ValueError("docker version could not be determined")
    tag = (
        f"a-system-local:{args.source_revision[:12]}-"
        f"{hashlib.sha256(args.invocation_id.encode()).hexdigest()[:12]}"
    )
    started_at = datetime.now(UTC).isoformat()
    build_logical = [
        "docker",
        "build",
        "--file",
        str(dockerfile),
        "--target",
        "final",
        "--tag",
        tag,
        str(context),
    ]
    steps = [
        _run_step(
            name="build",
            logical_command=build_logical,
            actual_command=[docker, *build_logical[1:]],
            directory=directory,
            docker=docker,
            source_revision=args.source_revision,
        )
    ]
    inspect_logical = ["docker", "image", "inspect", "--format", "{{.Id}}", tag]
    inspect_step = _run_step(
        name="inspect",
        logical_command=inspect_logical,
        actual_command=[docker, *inspect_logical[1:]],
        directory=directory,
        docker=docker,
        source_revision=args.source_revision,
    )
    steps.append(inspect_step)
    image_id = (directory / "inspect.stdout.log").read_text(encoding="utf-8").strip()
    if not image_id.startswith("sha256:") or HASH.fullmatch(image_id.removeprefix("sha256:")) is None:
        raise ValueError("docker inspect returned an invalid image ID")
    save_logical = [
        "docker",
        "image",
        "save",
        "--output",
        archive.name,
        image_id,
    ]
    if archive.exists() or archive.is_symlink():
        raise ValueError("image archive appeared before docker save; refusing overwrite")
    steps.append(
        _run_step(
            name="save",
            logical_command=save_logical,
            actual_command=[docker, "image", "save", "--output", str(archive), image_id],
            directory=directory,
            docker=docker,
            source_revision=args.source_revision,
        )
    )
    if not archive.is_file() or archive.is_symlink() or archive.stat().st_size <= 0:
        raise ValueError("docker save did not create a regular non-empty archive")
    if _source_revision(ROOT) != args.source_revision:
        raise ValueError("source tree changed before local image evidence was finalized")
    value = {
        "schema_version": 1,
        "kind": "local-image-build",
        "source_revision": args.source_revision,
        "invocation_id": args.invocation_id,
        "environment": f"local-automated {platform.platform()}",
        "tool_versions": {"docker": (version.stdout or version.stderr).strip().splitlines()[0]},
        "started_at": started_at,
        "finished_at": datetime.now(UTC).isoformat(),
        "steps": steps,
        "image_id": image_id,
        "archive": {
            "path": archive.name,
            "sha256": _sha256(archive),
            "size_bytes": archive.stat().st_size,
        },
    }
    with manifest.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(value, indent=2, sort_keys=True) + "\n")
    artifact = create(
        Namespace(
            archive=archive,
            descriptor=descriptor,
            source_revision=args.source_revision,
            build_digest=image_id.removeprefix("sha256:"),
            producer_run_id=None,
            invocation_id=args.invocation_id,
            build_manifest=manifest,
        )
    )
    return {"status": "built", "manifest": str(manifest), "descriptor": artifact}


def main() -> int:
    parser = argparse.ArgumentParser(description="Build and save a local release image with evidence")
    parser.add_argument("--context", type=Path, required=True)
    parser.add_argument("--dockerfile", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--descriptor", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--invocation-id", required=True)
    args = parser.parse_args()
    try:
        result = build(args)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
