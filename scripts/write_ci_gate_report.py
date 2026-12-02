from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from release_status_init import GATES
from repository_gate_decision import SUPPORTED_GATES, validate


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description="Write a successful repository gate decision")
    parser.add_argument("--gate", choices=sorted(SUPPORTED_GATES), required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, action="append", required=True)
    parser.add_argument("--executed-command")
    args = parser.parse_args()
    if re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", args.source_revision) is None:
        parser.error(
            "--source-revision must be a full Git SHA-1 or normalized source-tree SHA-256"
        )
    if args.output.exists():
        parser.error("--output already exists")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    output_root = args.output.parent.resolve()
    evidence = []
    for path in args.evidence:
        if path.is_symlink():
            parser.error("--evidence must not be symbolic")
        resolved = path.resolve(strict=True)
        if not resolved.is_file():
            parser.error("--evidence must identify a regular non-symbolic file")
        try:
            relative = resolved.relative_to(output_root)
        except ValueError:
            parser.error("--evidence must be inside the output report directory")
        evidence.append({"path": relative.as_posix(), "sha256": _sha256(resolved)})
    report = {
        "schema_version": 1,
        "kind": "repository-gate-decision",
        "gate_id": args.gate,
        "status": "passed",
        "source_revision": args.source_revision,
        "policy_command": GATES[args.gate][1],
        "executed_command": args.executed_command or GATES[args.gate][1],
        "executed_at": datetime.now(UTC).isoformat(),
        "evidence": evidence,
    }
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    try:
        validate(
            args.output,
            gate_id=args.gate,
            source_revision=args.source_revision,
            build_digest=None,
        )
    except ValueError as exc:
        args.output.unlink(missing_ok=True)
        parser.error(str(exc))
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
