# Internal self-analysis deployment

This topology runs A System against a read-only mount of its own repository. It is intended for
an internal, single-admin evaluation environment. The LAN endpoint is directly accessible without
a site username or password. The application uses development authentication and must not be
presented as the production OIDC topology or exposed to an untrusted network.

Create these ignored files before startup:

- `postgres-password.secret`: a random PostgreSQL password.
- `database-url.secret`: `postgresql+psycopg://a_system:<encoded-password>@postgres/a_system`.
- `database-credentials.env`: optional `A_SYSTEM_SECRET_<REF>` credentials used by metadata-only
  database connections configured in the application.

After PostgreSQL is running, `./deploy/self-analysis/configure-database-reader.sh` creates or
rotates the metadata-only `a_system_catalog_reader` and writes `database-credentials.env`. It
grants CONNECT and schema USAGE only, not table SELECT.
Pass `--rotate` to replace the credential after suspected disclosure; recreate Web and Worker so
their environment receives the new value.

Then run from the repository root:

```bash
docker compose -f deploy/compose.self-analysis.yaml up -d --build --wait
```

Run `./deploy/self-analysis/verify-deployment.sh` on the deployment host after startup. It verifies
service state, migration revision, secret file modes, metadata-only database privileges, direct
gateway reachability, Worker reachability, and that the current publication contains flows and data
objects. It also reads the graph index and one control-flow, data-lineage, and database-ER graph from
the same publication, then rejects duplicate IDs, dangling edges, inconsistent coverage, or an empty
graph without an explicit limitation. The check is read-only.

If Docker Hub is unavailable, set `A_SYSTEM_MAVEN_IMAGE` in the ignored `.env` file to a trusted
mirror reference carrying the same pinned Maven image digest.
Optional `A_SYSTEM_BUILD_HTTP_PROXY`, `A_SYSTEM_BUILD_HTTPS_PROXY`, and
`A_SYSTEM_BUILD_NO_PROXY` values are passed only to image build steps.
`A_SYSTEM_DEBIAN_MIRROR` can select a trusted Debian package mirror; the default remains
`deb.debian.org`, and APT still verifies repository signatures.
`A_SYSTEM_PIP_INDEX_URL` can select a Python package mirror; dependency versions remain fixed by
`backend/requirements.lock`.
Set `A_SYSTEM_SELF_DATABASE_NETWORKS` to the exact Docker network CIDR when the system will inspect
its own PostgreSQL catalog. The default permits loopback only.

The UI listens directly on port 8000 by default. The Web service is also bound to
`127.0.0.1:18000` for host-local automation. The repository root is mounted read-only at
`/repositories/code_view` for analysis.

Model-generated explanations and ReAct investigations require an OpenAI-compatible model endpoint.
Without one, deterministic source and database visualization remains available, while explanation
status stays `missing` and investigation creation is rejected explicitly.

To enable a model, create the ignored owner-readable `model-api-key.secret`, set
`A_SYSTEM_MODEL_BASE_URL` and `A_SYSTEM_MODEL_NAME`, and apply the opt-in overlay:

```bash
docker compose \
  -f deploy/compose.self-analysis.yaml \
  -f deploy/compose.self-analysis.model.yaml \
  up -d --wait web worker
```

The overlay keeps the provider secret out of environment variables and raises the self-analysis
task ceiling to 100 so one publication can cover all currently discovered flows and data objects.
Validate provider behavior before requesting a full model-backed analysis because every target can
consume a separate model call.

Run `./deploy/self-analysis/verify-model-provider.sh` before applying the overlay. It sends one
minimal JSON Schema request and rejects providers that omit structured content or valid token usage.
The Authorization header is supplied through curl standard input so the key is not exposed in the
process argument list.

The snapshot implementation marks only the repository currently being captured as a Git safe
directory. This supports different host/container numeric user IDs without trusting a wildcard;
the repository also remains read-only and under the application's allowed repository root.
