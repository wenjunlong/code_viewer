from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

AUDIT_PREFIX = re.compile(
    r"A_SYSTEM_SQL_AUDIT\|user=(?P<user>[^|]*)\|db=(?P<database>[^|]*)\|"
    r"app=(?P<application>[^|]*)\|pid=(?P<pid>[^|]*)\|\s*(?P<message>.*)"
)
STATEMENT = re.compile(r"^(?:LOG|ERROR):\s+(?:statement|execute [^:]+):\s*(?P<sql>.*)$")
STRING_LITERAL = re.compile(r"'(?:''|[^'])*'", re.DOTALL)
BUSINESS_RELATION = re.compile(
    r'(?:\b(?:from|join|table)\s+(?:only\s+)?'
    r'(?:"business"|business)\s*\.\s*(?:"[^"]+"|[a-z_][a-z0-9_$]*)'
    r'|\bcopy\s+(?:"business"|business)\s*\.\s*'
    r'(?:"[^"]+"|[a-z_][a-z0-9_$]*)\s+to\b)',
    re.IGNORECASE,
)
COMPOSE_PREFIX = re.compile(r"^[^|]+\|\s?")


def _records(lines: list[str]) -> list[tuple[dict[str, str], str]]:
    records: list[tuple[dict[str, str], str]] = []
    current: dict[str, str] | None = None
    sql_lines: list[str] = []

    def flush() -> None:
        nonlocal current, sql_lines
        if current is not None:
            records.append((current, "\n".join(sql_lines)))
        current = None
        sql_lines = []

    for raw_line in lines:
        match = AUDIT_PREFIX.search(raw_line)
        if match is not None:
            flush()
            statement = STATEMENT.match(match.group("message").strip())
            if statement is not None:
                current = {
                    "user": match.group("user"),
                    "database": match.group("database"),
                    "application": match.group("application"),
                    "pid": match.group("pid"),
                }
                sql_lines = [statement.group("sql")]
            continue
        if current is not None and "postgres-acceptance" in raw_line:
            sql_lines.append(COMPOSE_PREFIX.sub("", raw_line, count=1))
    flush()
    return records


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--postgres-version", required=True)
    parser.add_argument("--user", default="a_system_catalog_reader")
    parser.add_argument("--application", default="a-system-metadata-capture")
    args = parser.parse_args()

    records = [
        sql
        for identity, sql in _records(args.log.read_text(encoding="utf-8").splitlines())
        if identity["user"] == args.user and identity["application"] == args.application
    ]
    violations = []
    for sql in records:
        without_literals = STRING_LITERAL.sub("''", sql)
        if BUSINESS_RELATION.search(without_literals):
            violations.append(" ".join(sql.split())[:1000])
    status = "passed" if records and not violations else "failed"
    report = {
        "application_name": args.application,
        "business_select_count": len(violations),
        "postgres_version": args.postgres_version,
        "role": args.user,
        "statement_count": len(records),
        "status": status,
        "violations": violations,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))
    return 0 if status == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
