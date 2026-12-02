from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from release_manifest_producer import PROVENANCE_FIELDS, _subject_dependencies
from release_status_init import GATES, ROOT, _source_revision

HASH = re.compile(r"^[0-9a-f]{64}$")
INVOCATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_new(path: Path, content: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb", closefd=False) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        os.close(descriptor)


def _candidate(path: Path, workspace: Path) -> dict[str, object]:
    resolved = path.resolve(strict=True)
    try:
        relative = resolved.relative_to(workspace)
    except ValueError as exc:
        raise ValueError("release manifest must be inside the workspace") from exc
    current = workspace
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("release manifest path must not contain symbolic links")
    if not resolved.is_file() or not resolved.is_relative_to(workspace):
        raise ValueError("release manifest must be a regular file inside the workspace")
    try:
        manifest = json.loads(resolved.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("release manifest is not valid JSON") from exc
    candidate = manifest.get("candidate") if isinstance(manifest, dict) else None
    if not isinstance(candidate, dict) or set(candidate) != set(PROVENANCE_FIELDS):
        raise ValueError("release manifest has no complete frozen candidate")
    source_revision = candidate.get("source_revision")
    if not isinstance(source_revision, str) or len(source_revision) != 64 or HASH.fullmatch(source_revision) is None:
        raise ValueError("local execution requires a 64-character source revision")
    return candidate


def _assert_source_revision(expected: str) -> None:
    if _source_revision(ROOT) != expected:
        raise ValueError("source tree changed before or during local release execution")


def _relative(workspace: Path, value: str) -> tuple[str, Path]:
    relative = PurePosixPath(value)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("subject paths must be relative to the workspace")
    unresolved = workspace.joinpath(*relative.parts)
    current = workspace
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            raise ValueError("subject path must not contain symbolic links")
    path = unresolved.resolve(strict=True)
    if not path.is_file() or not path.is_relative_to(workspace):
        raise ValueError("subject must be a regular file inside the workspace")
    return relative.as_posix(), path


def _versions() -> dict[str, str]:
    versions = {"python": platform.python_version(), "platform": platform.platform()}
    for tool in ("docker", "node", "npm"):
        try:
            result = subprocess.run(
                [tool, "--version"], capture_output=True, text=True, check=False, timeout=10
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0 and (result.stdout or result.stderr).strip():
            versions[tool] = (result.stdout or result.stderr).strip().splitlines()[0]
    return versions


def run(args: argparse.Namespace) -> dict[str, object]:
    workspace = args.workspace.resolve(strict=True)
    output = args.output.resolve()
    if output.exists() or not output.parent.resolve().is_relative_to(workspace):
        raise ValueError("output must be new and inside the workspace")
    candidate = _candidate(args.release_manifest, workspace)
    source_revision = str(candidate["source_revision"])
    _assert_source_revision(source_revision)
    if INVOCATION_ID.fullmatch(args.invocation_id) is None:
        raise ValueError("invocation ID is invalid")
    subjects: dict[str, str] = {}
    for item in args.subject:
        gate_id, separator, path = item.partition("=")
        if not separator or gate_id not in GATES or gate_id in subjects:
            raise ValueError("subjects must be unique GATE=relative/path entries")
        subjects[gate_id] = path
    selected = args.gate or list(GATES)
    if len(selected) != len(set(selected)) or set(selected) != set(subjects):
        raise ValueError("every selected gate requires exactly one subject")

    output.parent.mkdir(parents=True, exist_ok=True)
    for gate_id in selected:
        for suffix in ("stdout.log", "stderr.log"):
            log = output.parent / f"{gate_id}.{suffix}"
            if log.exists() or log.is_symlink():
                raise ValueError("local release log already exists; refusing overwrite")
    started = datetime.now(UTC)
    entries: list[dict[str, object]] = []
    failed = False
    for gate_id in selected:
        _assert_source_revision(source_revision)
        command = GATES[gate_id][1]
        gate_started = datetime.now(UTC)
        result = subprocess.run(
            command,
            cwd=ROOT,
            env=os.environ.copy(),
            shell=True,
            executable="/bin/sh",
            capture_output=True,
            check=False,
        )
        stdout = output.parent / f"{gate_id}.stdout.log"
        stderr = output.parent / f"{gate_id}.stderr.log"
        _write_new(stdout, result.stdout)
        _write_new(stderr, result.stderr)
        _assert_source_revision(source_revision)
        entry: dict[str, object] = {
            "gate_id": gate_id,
            "command": command,
            "exit_code": result.returncode,
            "started_at": gate_started.isoformat(),
            "finished_at": datetime.now(UTC).isoformat(),
            "stdout": {
                "path": stdout.relative_to(workspace).as_posix(),
                "sha256": _sha256(stdout),
            },
            "stderr": {
                "path": stderr.relative_to(workspace).as_posix(),
                "sha256": _sha256(stderr),
            },
        }
        if result.returncode == 0:
            subject_relative, subject = _relative(workspace, subjects[gate_id])
            entry["subject"] = {"path": subject_relative, "sha256": _sha256(subject)}
            entry["dependencies"] = [
                {"path": relative, "sha256": digest}
                for relative, _path, digest in _subject_dependencies(
                    gate_id, subject, workspace
                )
            ]
        else:
            entry["subject"] = None
            entry["dependencies"] = []
            failed = True
        entries.append(entry)
        if failed:
            break
    _assert_source_revision(source_revision)
    manifest = {
        "schema_version": 1,
        "kind": "local-release-run",
        "invocation_id": args.invocation_id,
        "candidate": candidate,
        "environment": f"local-automated {platform.platform()}",
        "tool_versions": _versions(),
        "started_at": started.isoformat(),
        "finished_at": datetime.now(UTC).isoformat(),
        "gates": entries,
    }
    _write_new(
        output,
        (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    )
    if failed:
        raise ValueError(f"local release gate {entries[-1]['gate_id']} failed")
    return {"status": "passed", "gates": len(entries), "manifest": str(output)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Execute fixed release gates and record local evidence")
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--release-manifest", type=Path, required=True)
    parser.add_argument("--invocation-id", required=True)
    parser.add_argument("--gate", action="append", choices=sorted(GATES))
    parser.add_argument("--subject", action="append", default=[])
    args = parser.parse_args()
    try:
        result = run(args)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
