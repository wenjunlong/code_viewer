# Deployment secrets

Create these untracked files before starting Compose:

- `postgres_password.txt`: one strong PostgreSQL password.
- `database_url.txt`: `postgresql+psycopg://a_system:<url-encoded-password>@postgres/a_system`.
- `oidc_client_secret.txt`: the OIDC client secret.
- `session_secret.txt`: at least 32 random bytes used to sign local sessions.
- `model_api_key.txt`: API key for the configured OpenAI-compatible model endpoint.
- `database_credentials.env`: one line per business database credential reference. For a
  configured `credential_ref` named `REFUND_PROD`, add
  `A_SYSTEM_SECRET_REFUND_PROD={"username":"a_reader","password":"..."}`.

Set `A_SYSTEM_ALLOWED_DATABASE_NETWORKS` before Compose startup to a JSON array of the exact
CIDRs the metadata reader may contact, for example `["10.20.30.0/24"]`. The application pins
the connection to an address from this allow-list after DNS resolution.

The files are mounted as Docker secrets and must not be committed.
