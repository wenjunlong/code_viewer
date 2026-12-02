from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy.engine import URL, make_url

FORMAT_VERSION = 1
DUMP_NAME = "database.dump"
ARTIFACT_NAME = "artifacts.tar"
MANIFEST_NAME = "manifest.json"
MANIFEST_HASH_NAME = "manifest.sha256"


class BackupError(RuntimeError):
    pass


def _absolute(value: str, label: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        raise BackupError(f"{label} must be an absolute path")
    return path


def _database_connection(path: Path) -> tuple[str, dict[str, str]]:
    if not path.is_file():
        raise BackupError("database URL file does not exist")
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) != 1 or not lines[0].strip():
        raise BackupError("database URL file must contain exactly one non-empty line")
    try:
        url = make_url(lines[0].strip())
    except Exception as exc:
        raise BackupError(
            "database URL file does not contain a valid SQLAlchemy URL"
        ) from exc
    if not url.drivername.startswith("postgresql") or not url.database:
        raise BackupError("database URL must select a PostgreSQL database")
    if {key.casefold() for key in url.query} & {"password", "user", "username"}:
        raise BackupError("database URL must keep authentication out of query parameters")
    environment: dict[str, str] = {}
    if url.username is not None:
        environment["PGUSER"] = url.username
    if url.password is not None:
        environment["PGPASSWORD"] = url.password
    safe_url = URL.create(
        "postgresql",
        host=url.host,
        port=url.port,
        database=url.database,
        query=url.query,
    )
    return safe_url.render_as_string(hide_password=False), environment


def _tool(name: str) -> str:
    resolved = shutil.which(name)
    if resolved is None:
        raise BackupError(f"required tool is not installed: {name}")
    return resolved


def _run(
    command: list[str],
    *,
    capture: bool = False,
    environment: dict[str, str] | None = None,
) -> str:
    process_environment = os.environ.copy()
    if environment is not None:
        process_environment.pop("PGUSER", None)
        process_environment.pop("PGPASSWORD", None)
        process_environment.update(environment)
    result = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        timeout=3600,
        env=process_environment,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "command failed"
        raise BackupError(detail)
    return result.stdout.strip() if capture else ""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _payload(path: Path) -> dict[str, Any]:
    return {"sha256": _sha256(path), "size_bytes": path.stat().st_size}


def _write_manifest(directory: Path) -> None:
    pg_dump = _tool("pg_dump")
    pg_restore = _tool("pg_restore")
    tar = _tool("tar")
    manifest = {
        "format_version": FORMAT_VERSION,
        "created_at": datetime.now(UTC).isoformat(),
        "database": {
            "file": DUMP_NAME,
            "format": "postgresql-custom",
            **_payload(directory / DUMP_NAME),
        },
        "artifacts": {
            "file": ARTIFACT_NAME,
            "format": "pax-tar",
            **_payload(directory / ARTIFACT_NAME),
        },
        "tools": {
            "pg_dump": _run([pg_dump, "--version"], capture=True),
            "pg_restore": _run([pg_restore, "--version"], capture=True),
            "tar": _run([tar, "--version"], capture=True).splitlines()[0],
        },
    }
    manifest_path = directory / MANIFEST_NAME
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (directory / MANIFEST_HASH_NAME).write_text(
        f"{_sha256(manifest_path)}  {MANIFEST_NAME}\n", encoding="ascii"
    )


def _load_and_verify(directory: Path) -> dict[str, Any]:
    required = {DUMP_NAME, ARTIFACT_NAME, MANIFEST_NAME, MANIFEST_HASH_NAME}
    if not directory.is_dir():
        raise BackupError("backup directory does not exist")
    missing = sorted(
        name
        for name in required
        if (directory / name).is_symlink() or not (directory / name).is_file()
    )
    if missing:
        raise BackupError(
            f"backup is incomplete or contains non-regular files: {', '.join(missing)}"
        )
    try:
        hash_parts = (directory / MANIFEST_HASH_NAME).read_text(
            encoding="ascii"
        ).split()
    except (OSError, UnicodeError) as exc:
        raise BackupError("manifest hash file is invalid") from exc
    if len(hash_parts) != 2 or hash_parts[1] != MANIFEST_NAME:
        raise BackupError("manifest hash file is invalid")
    if not hmac.compare_digest(hash_parts[0], _sha256(directory / MANIFEST_NAME)):
        raise BackupError("manifest hash does not match")
    try:
        manifest = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeError) as exc:
        raise BackupError("manifest JSON is invalid") from exc
    if not isinstance(manifest, dict) or set(manifest) != {
        "format_version",
        "created_at",
        "database",
        "artifacts",
        "tools",
    }:
        raise BackupError("manifest structure is invalid")
    if manifest.get("format_version") != FORMAT_VERSION:
        raise BackupError("backup format version is unsupported")
    try:
        created_at = datetime.fromisoformat(manifest["created_at"])
    except (TypeError, ValueError) as exc:
        raise BackupError("manifest creation time is invalid") from exc
    if created_at.tzinfo is None:
        raise BackupError("manifest creation time must include a timezone")
    tools = manifest.get("tools")
    if not isinstance(tools, dict) or set(tools) != {"pg_dump", "pg_restore", "tar"}:
        raise BackupError("manifest tool metadata is invalid")
    if any(not isinstance(value, str) or not value.strip() for value in tools.values()):
        raise BackupError("manifest tool metadata is invalid")
    for section, expected_name in (
        ("database", DUMP_NAME),
        ("artifacts", ARTIFACT_NAME),
    ):
        item = manifest.get(section)
        if (
            not isinstance(item, dict)
            or set(item) != {"file", "format", "sha256", "size_bytes"}
            or item.get("file") != expected_name
            or item.get("format")
            != ("postgresql-custom" if section == "database" else "pax-tar")
            or not isinstance(item.get("sha256"), str)
            or len(item["sha256"]) != 64
            or any(character not in "0123456789abcdef" for character in item["sha256"])
            or type(item.get("size_bytes")) is not int
            or item["size_bytes"] < 0
        ):
            raise BackupError(f"manifest {section} entry is invalid")
        path = directory / expected_name
        if item.get("size_bytes") != path.stat().st_size or not hmac.compare_digest(
            str(item.get("sha256", "")), _sha256(path)
        ):
            raise BackupError(f"{section} payload hash does not match")
    return manifest


def _validate_archive(path: Path) -> None:
    try:
        with tarfile.open(path, mode="r:") as archive:
            for member in archive.getmembers():
                name = PurePosixPath(member.name)
                if name.is_absolute() or ".." in name.parts:
                    raise BackupError(
                        f"artifact archive contains an unsafe path: {member.name}"
                    )
                if member.issym() or member.islnk():
                    raise BackupError(
                        "artifact archive must not contain symbolic or hard links"
                    )
                if not member.isdir() and not member.isfile():
                    raise BackupError(
                        "artifact archive may contain only directories and regular files"
                    )
    except tarfile.TarError as exc:
        raise BackupError("artifact archive is invalid") from exc


def _directory_identity(path: Path) -> tuple[int, int]:
    value = path.stat(follow_symlinks=False)
    return value.st_dev, value.st_ino


def _remove_claimed_directory(path: Path, identity: tuple[int, int]) -> None:
    if not path.exists():
        return
    if path.is_symlink() or _directory_identity(path) != identity:
        raise BackupError("target identity changed; refusing to remove it")
    shutil.rmtree(path)


def _publish_directory(source: Path, target: Path) -> tuple[int, int]:
    try:
        target.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise BackupError("target appeared during publication; refusing to overwrite") from exc
    identity = _directory_identity(target)
    try:
        for child in sorted(source.iterdir(), key=lambda item: item.name):
            os.rename(child, target / child.name)
    except Exception:
        _remove_claimed_directory(target, identity)
        raise
    return identity


def backup(args: argparse.Namespace) -> dict[str, Any]:
    output = _absolute(args.output, "output")
    database_url_file = _absolute(args.database_url_file, "database URL file")
    artifact_root = _absolute(args.artifact_root, "artifact root")
    if not args.maintenance_confirmed:
        raise BackupError(
            "--maintenance-confirmed is required after stopping Web and Worker writes"
        )
    if output.exists():
        raise BackupError("output already exists; refusing to overwrite")
    if not output.parent.is_dir():
        raise BackupError("output parent directory does not exist")
    if not artifact_root.is_dir():
        raise BackupError("artifact root does not exist")
    database_url, database_environment = _database_connection(database_url_file)
    pg_dump = _tool("pg_dump")
    tar = _tool("tar")
    temporary = Path(tempfile.mkdtemp(prefix=f".{output.name}.tmp-", dir=output.parent))
    published_identity: tuple[int, int] | None = None
    try:
        _run(
            [
                pg_dump,
                "--format=custom",
                "--no-owner",
                "--no-privileges",
                f"--file={temporary / DUMP_NAME}",
                f"--dbname={database_url}",
            ],
            environment=database_environment,
        )
        _run(
            [
                tar,
                "--format=pax",
                "-C",
                str(artifact_root),
                "-cf",
                str(temporary / ARTIFACT_NAME),
                ".",
            ]
        )
        _write_manifest(temporary)
        published_identity = _publish_directory(temporary, output)
    except Exception:
        if published_identity is not None:
            _remove_claimed_directory(output, published_identity)
        raise
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return {"operation": "backup", "output": str(output), "verified": True}


def _database_is_empty(
    psql: str, database_url: str, database_environment: dict[str, str]
) -> bool:
    query = """
SELECT count(*)
FROM (
    SELECT 'schema:' || namespace.oid::text AS identity
    FROM pg_namespace AS namespace
    WHERE namespace.nspname <> 'public'
      AND namespace.nspname <> 'information_schema'
      AND namespace.nspname NOT LIKE 'pg_%'
    UNION ALL
    SELECT 'class:' || object.oid::text
    FROM pg_class AS object
    JOIN pg_namespace AS namespace ON namespace.oid = object.relnamespace
    WHERE namespace.nspname = 'public'
      AND object.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
    UNION ALL
    SELECT 'routine:' || routine.oid::text
    FROM pg_proc AS routine
    JOIN pg_namespace AS namespace ON namespace.oid = routine.pronamespace
    WHERE namespace.nspname = 'public'
    UNION ALL
    SELECT 'type:' || type.oid::text
    FROM pg_type AS type
    JOIN pg_namespace AS namespace ON namespace.oid = type.typnamespace
    WHERE namespace.nspname = 'public'
      AND type.typtype IN ('d', 'e', 'r', 'm')
) AS user_object
"""
    return (
        _run(
            [
                psql,
                "--no-psqlrc",
                "--tuples-only",
                "--no-align",
                f"--dbname={database_url}",
                "-c",
                query,
            ],
            capture=True,
            environment=database_environment,
        )
        == "0"
    )


def restore(args: argparse.Namespace) -> dict[str, Any]:
    source = _absolute(args.backup, "backup")
    database_url_file = _absolute(args.database_url_file, "database URL file")
    artifact_target = _absolute(args.artifact_target, "artifact target")
    if artifact_target.exists():
        raise BackupError("artifact target already exists; refusing to overwrite")
    if not artifact_target.parent.is_dir():
        raise BackupError("artifact target parent directory does not exist")
    database_url, database_environment = _database_connection(database_url_file)
    manifest = _load_and_verify(source)
    _validate_archive(source / ARTIFACT_NAME)
    psql = _tool("psql")
    pg_restore = _tool("pg_restore")
    tar = _tool("tar")
    if not _database_is_empty(psql, database_url, database_environment):
        raise BackupError("target database is not empty; refusing to overwrite")

    temporary = Path(
        tempfile.mkdtemp(
            prefix=f".{artifact_target.name}.restore-", dir=artifact_target.parent
        )
    )
    published_identity: tuple[int, int] | None = None
    try:
        _run([tar, "-C", str(temporary), "-xf", str(source / ARTIFACT_NAME)])
        published_identity = _publish_directory(temporary, artifact_target)
        try:
            _run(
                [
                    pg_restore,
                    "--exit-on-error",
                    "--single-transaction",
                    "--no-owner",
                    "--no-privileges",
                    f"--dbname={database_url}",
                    str(source / DUMP_NAME),
                ],
                environment=database_environment,
            )
        except Exception:
            if published_identity is not None:
                _remove_claimed_directory(artifact_target, published_identity)
            raise
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return {
        "operation": "restore",
        "backup": str(source),
        "artifact_target": str(artifact_target),
        "created_at": manifest["created_at"],
        "verified": True,
    }


def verify(args: argparse.Namespace) -> dict[str, Any]:
    source = _absolute(args.backup, "backup")
    manifest = _load_and_verify(source)
    _validate_archive(source / ARTIFACT_NAME)
    return {
        "operation": "verify",
        "backup": str(source),
        "created_at": manifest["created_at"],
        "verified": True,
    }


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="Back up and restore A System PostgreSQL and artifacts"
    )
    commands = result.add_subparsers(dest="command", required=True)
    backup_parser = commands.add_parser("backup", help="create a new backup directory")
    backup_parser.add_argument("--database-url-file", required=True)
    backup_parser.add_argument("--artifact-root", required=True)
    backup_parser.add_argument("--output", required=True)
    backup_parser.add_argument("--maintenance-confirmed", action="store_true")
    backup_parser.set_defaults(handler=backup)
    restore_parser = commands.add_parser("restore", help="restore into empty targets")
    restore_parser.add_argument("--database-url-file", required=True)
    restore_parser.add_argument("--artifact-target", required=True)
    restore_parser.add_argument("--backup", required=True)
    restore_parser.set_defaults(handler=restore)
    verify_parser = commands.add_parser(
        "verify", help="verify manifest, hashes and archive paths"
    )
    verify_parser.add_argument("--backup", required=True)
    verify_parser.set_defaults(handler=verify)
    return result


def main() -> int:
    arguments = parser().parse_args()
    try:
        outcome = arguments.handler(arguments)
    except BackupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(outcome, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
