#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
COMPOSE_FILE="$ROOT/deploy/compose.self-analysis.yaml"
PASSWORD_FILE="$ROOT/deploy/self-analysis/catalog-reader-password.secret"
CREDENTIAL_FILE="$ROOT/deploy/self-analysis/database-credentials.env"

rotate=false
case "${1:-}" in
  "") ;;
  --rotate) rotate=true ;;
  *)
    echo "usage: $0 [--rotate]" >&2
    exit 2
    ;;
esac

if [[ "$rotate" == true || ! -s "$PASSWORD_FILE" ]]; then
  openssl rand -hex 24 > "$PASSWORD_FILE"
fi
chmod 600 "$PASSWORD_FILE"
reader_password="$(tr -d '\r\n' < "$PASSWORD_FILE")"
if [[ ! "$reader_password" =~ ^[0-9a-f]{48}$ ]]; then
  echo "catalog reader password must be 48 lowercase hexadecimal characters" >&2
  exit 2
fi

psql_command=(
  docker compose -f "$COMPOSE_FILE" exec -T postgres
  psql -U a_system -d a_system -v ON_ERROR_STOP=1
)

if [[ "$("${psql_command[@]}" -Atc \
  "SELECT 1 FROM pg_roles WHERE rolname = 'a_system_catalog_reader'")" == "1" ]]; then
  "${psql_command[@]}" -c \
    "ALTER ROLE a_system_catalog_reader PASSWORD '$reader_password'" >/dev/null
else
  "${psql_command[@]}" -c \
    "CREATE ROLE a_system_catalog_reader LOGIN PASSWORD '$reader_password'" >/dev/null
fi

"${psql_command[@]}" -c \
  "GRANT CONNECT ON DATABASE a_system TO a_system_catalog_reader; \
   GRANT USAGE ON SCHEMA meta, core TO a_system_catalog_reader" >/dev/null

printf 'A_SYSTEM_SECRET_SELF_DB={"username":"a_system_catalog_reader","password":"%s"}\n' \
  "$reader_password" > "$CREDENTIAL_FILE"
chmod 600 "$CREDENTIAL_FILE"
echo "catalog reader configured"
