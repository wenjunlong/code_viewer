from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

HASH = re.compile(r"^[0-9a-f]{64}$")
REVISION = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
PRODUCER_WORKFLOW = ".github/workflows/acceptance.yml"
ARTIFACT_NAME = "release-candidate-image"
COMMON_FIELDS = {
    "schema_version",
    "kind",
    "source_revision",
    "build_digest",
    "image_id",
    "archive_path",
    "archive_sha256",
    "archive_size_bytes",
    "artifact_name",
}
WORKFLOW_FIELDS = COMMON_FIELDS | {"producer_workflow", "producer_run_id"}
LOCAL_FIELDS = COMMON_FIELDS | {
    "producer_kind",
    "invocation_id",
    "build_manifest",
    "build_manifest_sha256",
}
INVOCATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
BUILD_MANIFEST_FIELDS = {
    "schema_version",
    "kind",
    "source_revision",
    "invocation_id",
    "environment",
    "tool_versions",
    "started_at",
    "finished_at",
    "steps",
    "image_id",
    "archive",
}
STEP_FIELDS = {"name", "command", "exit_code", "stdout", "stderr"}
FILE_FIELDS = {"path", "sha256"}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file(parent: Path, value: object, label: str) -> tuple[str, Path, str]:
    if not isinstance(value, dict) or set(value) != FILE_FIELDS:
        raise ValueError(f"local image build {label} declaration is invalid")
    relative = PurePosixPath(str(value.get("path", "")))
    digest = value.get("sha256")
    if (
        relative.is_absolute()
        or not relative.parts
        or any(part in {"", ".", ".."} for part in relative.parts)
        or not isinstance(digest, str)
        or HASH.fullmatch(digest) is None
    ):
        raise ValueError(f"local image build {label} identity is invalid")
    parent = parent.resolve(strict=True)
    unresolved = parent.joinpath(*relative.parts)
    current = parent
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            raise ValueError(f"local image build {label} path must not contain symbolic links")
    try:
        path = unresolved.resolve(strict=True)
        path.relative_to(parent)
    except (OSError, ValueError) as exc:
        raise ValueError(f"local image build {label} path escapes its directory") from exc
    if not path.is_file() or _sha256(path) != digest:
        raise ValueError(f"local image build {label} hash does not match")
    return relative.as_posix(), path, digest


def _validate_local_build(
    *,
    descriptor_parent: Path,
    manifest_relative: str,
    manifest_hash: str,
    source_revision: str,
    invocation_id: str,
    build_digest: str,
    archive: Path,
) -> None:
    relative, manifest, _digest = _file(
        descriptor_parent,
        {"path": manifest_relative, "sha256": manifest_hash},
        "manifest",
    )
    try:
        value = json.loads(manifest.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError("local image build manifest is invalid JSON") from exc
    if not isinstance(value, dict) or set(value) != BUILD_MANIFEST_FIELDS:
        raise ValueError("local image build manifest has missing or unknown fields")
    image_id = f"sha256:{build_digest}"
    if (
        value.get("schema_version") != 1
        or value.get("kind") != "local-image-build"
        or value.get("source_revision") != source_revision
        or value.get("invocation_id") != invocation_id
        or value.get("image_id") != image_id
        or not isinstance(value.get("environment"), str)
        or not value["environment"].strip()
        or not isinstance(value.get("tool_versions"), dict)
        or not isinstance(value["tool_versions"].get("docker"), str)
        or not value["tool_versions"]["docker"].strip()
    ):
        raise ValueError("local image build manifest identity is invalid")
    try:
        started_at = datetime.fromisoformat(str(value.get("started_at", "")))
        finished_at = datetime.fromisoformat(str(value.get("finished_at", "")))
    except ValueError as exc:
        raise ValueError("local image build timestamps are invalid") from exc
    if (
        started_at.tzinfo is None
        or finished_at.tzinfo is None
        or started_at > finished_at
        or finished_at > datetime.now(UTC) + timedelta(minutes=5)
    ):
        raise ValueError("local image build timestamp order is invalid")
    steps = value.get("steps")
    if not isinstance(steps, list) or len(steps) != 3:
        raise ValueError("local image build must contain build, inspect, and save steps")
    tag = f"a-system-local:{source_revision[:12]}-{hashlib.sha256(invocation_id.encode()).hexdigest()[:12]}"
    archive_relative = archive.relative_to(manifest.parent).as_posix()
    build_command = steps[0].get("command") if isinstance(steps[0], dict) else None
    if (
        not isinstance(build_command, list)
        or len(build_command) != 9
        or build_command[:3] != ["docker", "build", "--file"]
        or build_command[3] != str(REPOSITORY_ROOT / "backend" / "Dockerfile")
        or build_command[4:6] != ["--target", "final"]
        or build_command[6:8] != ["--tag", tag]
        or build_command[8] != str(REPOSITORY_ROOT)
    ):
        raise ValueError("local image build command is invalid")
    expected_commands = (
        ("build", build_command),
        ("inspect", ["docker", "image", "inspect", "--format", "{{.Id}}", tag]),
        ("save", ["docker", "image", "save", "--output", archive_relative, image_id]),
    )
    for step, (name, command) in zip(steps, expected_commands, strict=True):
        if (
            not isinstance(step, dict)
            or set(step) != STEP_FIELDS
            or step.get("name") != name
            or step.get("command") != command
            or step.get("exit_code") != 0
        ):
            raise ValueError(f"local image build {name} step is invalid")
        _file(manifest.parent, step.get("stdout"), f"{name} stdout")
        _file(manifest.parent, step.get("stderr"), f"{name} stderr")
    archive_value = value.get("archive")
    if (
        not isinstance(archive_value, dict)
        or set(archive_value) != {"path", "sha256", "size_bytes"}
        or archive_value.get("path") != archive_relative
        or archive_value.get("sha256") != _sha256(archive)
        or archive_value.get("size_bytes") != archive.stat().st_size
    ):
        raise ValueError("local image build archive does not match")
    if relative == archive_relative:
        raise ValueError("local image build manifest cannot be the image archive")


def create(args: argparse.Namespace) -> dict[str, object]:
    archive = args.archive.resolve(strict=True)
    if not archive.is_file() or archive.is_symlink():
        raise ValueError("archive must be a regular non-symbolic file")
    if args.descriptor.exists():
        raise ValueError("descriptor already exists")
    if REVISION.fullmatch(args.source_revision) is None or HASH.fullmatch(args.build_digest) is None:
        raise ValueError("candidate revision or build digest is invalid")
    workflow = args.producer_run_id is not None
    local = args.invocation_id is not None
    if workflow == local:
        raise ValueError("exactly one producer run ID or local invocation ID is required")
    if workflow and args.producer_run_id <= 0:
        raise ValueError("producer run ID must be positive")
    if local and (
        len(args.source_revision) != 64
        or INVOCATION_ID.fullmatch(args.invocation_id) is None
        or args.build_manifest is None
    ):
        raise ValueError(
            "local production requires a 64-character source, invocation ID, and build manifest"
        )
    if workflow and args.build_manifest is not None:
        raise ValueError("workflow production must not include a local build manifest")
    try:
        relative = archive.relative_to(args.descriptor.parent.resolve())
    except ValueError as exc:
        raise ValueError("archive must be in the descriptor directory") from exc
    value: dict[str, object] = {
        "schema_version": 1,
        "kind": "release-image-artifact",
        "source_revision": args.source_revision,
        "build_digest": args.build_digest,
        "image_id": f"sha256:{args.build_digest}",
        "archive_path": relative.as_posix(),
        "archive_sha256": _sha256(archive),
        "archive_size_bytes": archive.stat().st_size,
        "artifact_name": ARTIFACT_NAME,
    }
    if workflow:
        value.update(
            {"producer_workflow": PRODUCER_WORKFLOW, "producer_run_id": args.producer_run_id}
        )
    else:
        manifest = args.build_manifest.resolve(strict=True)
        try:
            manifest_relative = manifest.relative_to(args.descriptor.parent.resolve()).as_posix()
        except ValueError as exc:
            raise ValueError("local build manifest must be in the descriptor directory") from exc
        manifest_hash = _sha256(manifest)
        _validate_local_build(
            descriptor_parent=args.descriptor.parent.resolve(),
            manifest_relative=manifest_relative,
            manifest_hash=manifest_hash,
            source_revision=args.source_revision,
            invocation_id=args.invocation_id,
            build_digest=args.build_digest,
            archive=archive,
        )
        value.update(
            {
                "producer_kind": "local-automated",
                "invocation_id": args.invocation_id,
                "build_manifest": manifest_relative,
                "build_manifest_sha256": manifest_hash,
            }
        )
    args.descriptor.parent.mkdir(parents=True, exist_ok=True)
    with args.descriptor.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(value, indent=2, sort_keys=True) + "\n")
    return value


def verify(args: argparse.Namespace) -> dict[str, object]:
    if REVISION.fullmatch(args.source_revision) is None or HASH.fullmatch(
        args.build_digest
    ) is None:
        raise ValueError("candidate revision or build digest is invalid")
    descriptor = args.descriptor.resolve(strict=True)
    value = json.loads(descriptor.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or set(value) not in (WORKFLOW_FIELDS, LOCAL_FIELDS):
        raise ValueError("release image descriptor has missing or unknown fields")
    if (
        value.get("schema_version") != 1
        or value.get("kind") != "release-image-artifact"
        or value.get("source_revision") != args.source_revision
        or value.get("build_digest") != args.build_digest
        or value.get("image_id") != f"sha256:{args.build_digest}"
        or value.get("artifact_name") != ARTIFACT_NAME
        or not isinstance(value.get("archive_size_bytes"), int)
        or value["archive_size_bytes"] <= 0
        or not isinstance(value.get("archive_sha256"), str)
        or HASH.fullmatch(value["archive_sha256"]) is None
    ):
        raise ValueError("release image descriptor identity is invalid")
    if set(value) == WORKFLOW_FIELDS:
        if (
            value.get("producer_workflow") != PRODUCER_WORKFLOW
            or not isinstance(value.get("producer_run_id"), int)
            or isinstance(value.get("producer_run_id"), bool)
            or value["producer_run_id"] <= 0
        ):
            raise ValueError("release image workflow producer identity is invalid")
    elif (
        len(args.source_revision) != 64
        or value.get("producer_kind") != "local-automated"
        or not isinstance(value.get("invocation_id"), str)
        or INVOCATION_ID.fullmatch(value["invocation_id"]) is None
        or not isinstance(value.get("build_manifest"), str)
        or not isinstance(value.get("build_manifest_sha256"), str)
        or HASH.fullmatch(value["build_manifest_sha256"]) is None
    ):
        raise ValueError("release image local producer identity is invalid")
    relative = PurePosixPath(str(value.get("archive_path", "")))
    if relative.is_absolute() or not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("release image archive path is invalid")
    archive = descriptor.parent.joinpath(*relative.parts)
    if not archive.is_file() or archive.is_symlink():
        raise ValueError("release image archive is missing or symbolic")
    if archive.stat().st_size != value["archive_size_bytes"] or _sha256(archive) != value["archive_sha256"]:
        raise ValueError("release image archive size or SHA-256 does not match")
    if set(value) == LOCAL_FIELDS:
        _validate_local_build(
            descriptor_parent=descriptor.parent,
            manifest_relative=value["build_manifest"],
            manifest_hash=value["build_manifest_sha256"],
            source_revision=args.source_revision,
            invocation_id=value["invocation_id"],
            build_digest=args.build_digest,
            archive=archive,
        )
    if args.load:
        docker = os.environ.get("DOCKER_BIN", "docker")
        subprocess.run([docker, "load", "--input", str(archive)], check=True)
        inspected = subprocess.run(
            [docker, "image", "inspect", "--format", "{{.Id}}", value["image_id"]],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        if inspected != value["image_id"]:
            raise ValueError("loaded image ID differs from the release candidate")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description="Create or verify a deployable release image artifact")
    subparsers = parser.add_subparsers(dest="operation", required=True)
    for name in ("create", "verify"):
        command = subparsers.add_parser(name)
        command.add_argument("--descriptor", type=Path, required=True)
        command.add_argument("--source-revision", required=True)
        command.add_argument("--build-digest", required=True)
        if name == "create":
            command.add_argument("--archive", type=Path, required=True)
            producer = command.add_mutually_exclusive_group(required=True)
            producer.add_argument("--producer-run-id", type=int)
            producer.add_argument("--invocation-id")
            command.add_argument("--build-manifest", type=Path)
        else:
            command.add_argument("--load", action="store_true")
    args = parser.parse_args()
    try:
        value = create(args) if args.operation == "create" else verify(args)
    except (OSError, ValueError, json.JSONDecodeError, subprocess.CalledProcessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(value, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
