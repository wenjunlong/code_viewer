from __future__ import annotations

import os
import signal
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path


class SnapshotError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class SnapshotResult:
    head_oid: str | None
    tree_oid: str
    dirty: bool
    files: tuple[tuple[str, bytes], ...]


def _safe_process_environment(extra: dict[str, str] | None = None) -> dict[str, str]:
    allowed = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SYSTEMROOT")
    result = {key: os.environ[key] for key in allowed if key in os.environ}
    result.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"})
    if extra:
        result.update(extra)
    return result


def _git(repository: Path, *arguments: str, env: dict[str, str] | None = None) -> bytes:
    command = [
        "git",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        f"safe.directory={repository}",
        "-C",
        str(repository),
        *arguments,
    ]
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        env=env or _safe_process_environment(),
    )
    try:
        stdout, stderr = process.communicate(timeout=120)
    except subprocess.TimeoutExpired as exc:
        os.killpg(process.pid, signal.SIGKILL)
        _stdout, stderr = process.communicate()
        message = stderr.decode("utf-8", errors="replace").strip()
        raise SnapshotError(message or f"git command failed: {arguments[0]}") from exc
    if process.returncode != 0:
        message = stderr.decode("utf-8", errors="replace").strip()
        raise SnapshotError(message or f"git command failed: {arguments[0]}")
    return stdout


def _write_worktree(repository: Path, *, environment: dict[str, str], index: Path) -> str:
    index.unlink(missing_ok=True)
    env = environment | {"GIT_INDEX_FILE": str(index)}
    _git(repository, "read-tree", "HEAD", env=env)
    _git(repository, "add", "-A", "--", ".", env=env)
    return _git(repository, "write-tree", env=env).decode().strip()


def _archive_files(archive: bytes) -> tuple[tuple[str, bytes], ...]:
    files: list[tuple[str, bytes]] = []
    with tarfile.open(fileobj=BytesIO(archive), mode="r:") as stream:
        for member in stream.getmembers():
            if not member.isfile():
                continue
            extracted = stream.extractfile(member)
            if extracted is not None:
                files.append((member.name, extracted.read()))
    return tuple(files)


def capture_snapshot(repository: Path, *, attempts: int = 3) -> SnapshotResult:
    repository = repository.resolve(strict=True)
    top = Path(_git(repository, "rev-parse", "--show-toplevel").decode().strip()).resolve()
    if top != repository:
        raise SnapshotError("configured repository path must be the Git worktree root")
    try:
        head_oid = _git(repository, "rev-parse", "HEAD").decode().strip()
        head_tree = _git(repository, "rev-parse", "HEAD^{tree}").decode().strip()
    except SnapshotError as exc:
        raise SnapshotError("repository must have at least one commit") from exc

    objects_value = _git(repository, "rev-parse", "--git-path", "objects").decode().strip()
    original_objects = Path(objects_value)
    if not original_objects.is_absolute():
        original_objects = (repository / original_objects).resolve()
    with tempfile.TemporaryDirectory(prefix="a-system-git-snapshot-") as temporary:
        temporary_root = Path(temporary)
        object_directory = temporary_root / "objects"
        object_directory.mkdir()
        environment = _safe_process_environment(
            {
                "GIT_OBJECT_DIRECTORY": str(object_directory),
                "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(original_objects),
            }
        )
        for _ in range(attempts):
            first = _write_worktree(
                repository,
                environment=environment,
                index=temporary_root / "first.index",
            )
            second = _write_worktree(
                repository,
                environment=environment,
                index=temporary_root / "second.index",
            )
            if first == second:
                archive = _git(
                    repository,
                    "archive",
                    "--format=tar",
                    first,
                    env=environment,
                )
                return SnapshotResult(
                    head_oid=head_oid,
                    tree_oid=first,
                    dirty=first != head_tree,
                    files=_archive_files(archive),
                )
    raise SnapshotError("worktree kept changing while the snapshot was being captured")


def read_tree_files(repository: Path, tree_oid: str) -> list[tuple[str, bytes]]:
    archive = _git(repository, "archive", "--format=tar", tree_oid)
    return list(_archive_files(archive))
