# V1 acceptance fixture

This fixture stays compact while exercising the risky boundaries of V1:

- Spring route to service to MyBatis mapper;
- static and dynamic SQL;
- duplicate-request protection shared by code and a database unique constraint;
- an asynchronous callback where `ACCEPTED` is not final completion;
- two schemas containing an `orders` table, so name-only matching is unsafe.
- overload and same-name cases, two interface implementations, and an unresolved dependency;
- conditional beans, scheduled/event/callback/long-running entry points and retry/rollback shapes;
- UTF-8 paths, prompt-injection text, annotation SQL and unresolved dynamic identifiers;
- composite keys, partial/expression/include indexes, generated/array/comment metadata and an
  out-of-scope foreign-key target.
- an all-CRLF Java source, a generated-source tree, and an escaped SQL string boundary sample.
- a catalog-only PostgreSQL role in `postgres/00-create-role.sql`; it has schema usage for metadata
  discovery but no table, sequence, or function privileges and cannot read business rows.

`versions.yaml` orders V0 through V8 and points to the exact patch or SQL material for each
single change. Files under `expected/` use stable keys and carry source-tree, database-schema and
tool-configuration SHA-256 values. `scripts/verify_fixture.py` recomputes those hashes and rejects
missing version material or boundary samples; golden files are never rewritten by the verifier.

The Java acceptance test copies `java-spring-mybatis` to a temporary directory and creates a Git
commit there. The Python scenario does the same with `python-fastapi-sqlalchemy`, covering the
supported FastAPI route to service to SQLAlchemy/PostgreSQL path and an explicitly unresolved
dynamic ORM/table access. The mixed-source scenario copies `mixed-web-shell` and verifies that
JavaScript, TypeScript, HTML, Shell, Go, configuration, and SQL facts and relations share the same registered-adapter,
evidence, persistence, and publication pipeline without executing fixture code. Source fixtures
are not modified during tests.
