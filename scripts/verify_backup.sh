#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-$(command -v python3 || command -v python)}"

"$PYTHON_BIN" -m py_compile "$REPO_ROOT/scripts/backup_restore.py"
"$PYTHON_BIN" "$REPO_ROOT/scripts/backup_restore.py" --help >/dev/null

CHECK_ROOT="$(mktemp -d /tmp/a-system-backup-static.XXXXXX)"
trap 'rm -rf -- "$CHECK_ROOT"' EXIT
mkdir -p "$CHECK_ROOT/artifacts" "$CHECK_ROOT/existing-output" "$CHECK_ROOT/existing-target"
printf '%s\n' 'postgresql://invalid.example/a_system' > "$CHECK_ROOT/database-url"

"$PYTHON_BIN" - "$CHECK_ROOT" "$REPO_ROOT" <<'PY'
import argparse
import json
import subprocess
import sys
import tarfile
from pathlib import Path

check_root = Path(sys.argv[1])
sys.path.insert(0, str(Path(sys.argv[2]) / "scripts"))
import backup_restore as backup_module  # noqa: E402
from backup_restore import (  # noqa: E402
    BackupError,
    _database_connection,
    _load_and_verify,
    _validate_archive,
    _write_manifest,
)

url_file = check_root / "sqlalchemy-url"
url_file.write_text(
    "postgresql+psycopg://operator:p%40ss@db.example:5432/a_system?sslmode=require\n",
    encoding="utf-8",
)
safe_dsn, environment = _database_connection(url_file)
assert safe_dsn == "postgresql://db.example:5432/a_system?sslmode=require"
assert environment == {"PGUSER": "operator", "PGPASSWORD": "p@ss"}

bundle = check_root / "synthetic-bundle"
content = check_root / "synthetic-artifacts"
bundle.mkdir()
content.mkdir()
(content / "evidence.txt").write_text("evidence\n", encoding="utf-8")
(bundle / "database.dump").write_bytes(b"custom-dump-placeholder")
subprocess.run(
    ["tar", "--format=pax", "-C", str(content), "-cf", str(bundle / "artifacts.tar"), "."],
    check=True,
)
_write_manifest(bundle)
_load_and_verify(bundle)
_validate_archive(bundle / "artifacts.tar")
(bundle / "database.dump").write_bytes(b"corrupted")
try:
    _load_and_verify(bundle)
except BackupError:
    pass
else:
    raise AssertionError("corrupted backup payload was accepted")

(bundle / "database.dump").write_bytes(b"custom-dump-placeholder")
_write_manifest(bundle)
manifest_path = bundle / "manifest.json"
malformed = json.loads(manifest_path.read_text(encoding="utf-8"))
del malformed["created_at"]
manifest_path.write_text(json.dumps(malformed, sort_keys=True) + "\n", encoding="utf-8")
(bundle / "manifest.sha256").write_text(
    f"{backup_module._sha256(manifest_path)}  manifest.json\n", encoding="ascii"
)
try:
    _load_and_verify(bundle)
except BackupError:
    pass
else:
    raise AssertionError("hash-consistent malformed manifest was accepted")

linked_bundle = check_root / "linked-bundle"
linked_bundle.mkdir()
for name in ("artifacts.tar", "manifest.json", "manifest.sha256"):
    (linked_bundle / name).write_bytes((bundle / name).read_bytes())
(linked_bundle / "database.dump").symlink_to(bundle / "database.dump")
try:
    _load_and_verify(linked_bundle)
except BackupError:
    pass
else:
    raise AssertionError("bundle accepted a symbolic-link payload")

_write_manifest(bundle)
restore_url = check_root / "restore-url"
restore_url.write_text("postgresql://db.example/a_system\n", encoding="utf-8")
restore_args = argparse.Namespace(
    backup=str(bundle),
    database_url_file=str(restore_url),
    artifact_target=str(check_root / "fault-target"),
)
real_run = backup_module._run
real_publish = backup_module._publish_directory
restore_calls = []
backup_module._database_connection = lambda _path: ("postgresql://db.example/a_system", {})
backup_module._database_is_empty = lambda *_args: True
backup_module._tool = lambda name: name

def fake_run(command, **kwargs):
    if command[0] == "tar":
        subprocess.run(command, check=True)
        return ""
    restore_calls.append(command[0])
    raise BackupError("injected database restore failure")

backup_module._run = fake_run
backup_module._publish_directory = lambda *_args: (_ for _ in ()).throw(OSError("injected publish failure"))
try:
    backup_module.restore(restore_args)
except OSError:
    pass
else:
    raise AssertionError("injected artifact publish failure was ignored")
assert "pg_restore" not in restore_calls
assert not Path(restore_args.artifact_target).exists()

backup_module._publish_directory = real_publish
try:
    backup_module.restore(restore_args)
except BackupError:
    pass
else:
    raise AssertionError("injected database restore failure was ignored")
assert "pg_restore" in restore_calls
assert not Path(restore_args.artifact_target).exists()

concurrent_target = check_root / "concurrent-target"
concurrent_args = argparse.Namespace(
    backup=str(bundle),
    database_url_file=str(restore_url),
    artifact_target=str(concurrent_target),
)

def concurrent_run(command, **kwargs):
    if command[0] == "tar":
        subprocess.run(command, check=True)
        concurrent_target.mkdir()
        (concurrent_target / "owner.txt").write_text("external owner\n", encoding="utf-8")
        return ""
    restore_calls.append(command[0])
    raise AssertionError("database restore ran after a concurrent target appeared")

backup_module._run = concurrent_run
try:
    backup_module.restore(concurrent_args)
except BackupError:
    pass
else:
    raise AssertionError("restore overwrote a concurrently created target")
assert (concurrent_target / "owner.txt").read_text(encoding="utf-8") == "external owner\n"
backup_module._run = real_run

unsafe_archive = check_root / "unsafe.tar"
with tarfile.open(unsafe_archive, "w") as archive:
    fifo = tarfile.TarInfo("unsafe-fifo")
    fifo.type = tarfile.FIFOTYPE
    archive.addfile(fifo)
try:
    _validate_archive(unsafe_archive)
except BackupError:
    pass
else:
    raise AssertionError("artifact archive accepted a special filesystem entry")
PY

if "$PYTHON_BIN" "$REPO_ROOT/scripts/backup_restore.py" backup \
  --database-url-file "$CHECK_ROOT/database-url" \
  --artifact-root "$CHECK_ROOT/artifacts" \
  --output "$CHECK_ROOT/new-output" >/dev/null 2>&1; then
  echo "backup accepted a request without maintenance confirmation" >&2
  exit 1
fi
if "$PYTHON_BIN" "$REPO_ROOT/scripts/backup_restore.py" backup \
  --database-url-file "$CHECK_ROOT/database-url" \
  --artifact-root "$CHECK_ROOT/artifacts" \
  --output "$CHECK_ROOT/existing-output" \
  --maintenance-confirmed >/dev/null 2>&1; then
  echo "backup accepted an existing output target" >&2
  exit 1
fi
if "$PYTHON_BIN" "$REPO_ROOT/scripts/backup_restore.py" restore \
  --database-url-file "$CHECK_ROOT/database-url" \
  --artifact-target "$CHECK_ROOT/existing-target" \
  --backup "$CHECK_ROOT/missing-backup" >/dev/null 2>&1; then
  echo "restore accepted an existing artifact target" >&2
  exit 1
fi

echo "backup_static_ok manifest_hash=true credentials_in_argv=false maintenance_required=true overwrite_refused=true concurrent_target_preserved=true"
if [[ -z "${A_SYSTEM_BACKUP_TEST_ADMIN_URL:-}" || -z "${A_SYSTEM_BACKUP_TEST_SERVER_URL:-}" ]]; then
  echo "SKIP: PostgreSQL backup/restore scenario requires A_SYSTEM_BACKUP_TEST_ADMIN_URL and A_SYSTEM_BACKUP_TEST_SERVER_URL." >&2
  exit 3
fi
exec "$REPO_ROOT/scripts/backup_restore_acceptance.sh"
