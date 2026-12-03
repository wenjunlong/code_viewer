#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="$ROOT/deploy/self-analysis/.env"
SECRET_FILE="$ROOT/deploy/self-analysis/model-api-key.secret"

fail() {
  echo "model provider verification failed: $*" >&2
  exit 1
}

[[ -f "$ENV_FILE" ]] || fail "missing deploy/self-analysis/.env"
set -a
# The deployment-owned file contains only KEY=VALUE configuration.
source "$ENV_FILE"
set +a

base_url="${A_SYSTEM_MODEL_BASE_URL:-}"
model_name="${A_SYSTEM_MODEL_NAME:-}"
[[ "$base_url" =~ ^https?://[^[:space:]]+$ ]] || fail "invalid model API base URL"
[[ -n "$model_name" ]] || fail "model name is empty"
[[ -s "$SECRET_FILE" ]] || fail "model API key file is missing or empty"
[[ "$(stat -c '%a' "$SECRET_FILE")" == "600" ]] || fail "model API key must be mode 0600"

api_key="$(tr -d '\r\n' < "$SECRET_FILE")"
[[ "$api_key" =~ ^[A-Za-z0-9._-]+$ ]] || fail "model API key contains unsupported characters"

request="$(python3 - "$model_name" <<'PY'
import json
import sys

model = sys.argv[1]
schema = {
    "type": "object",
    "properties": {"ok": {"type": "boolean", "const": True}},
    "required": ["ok"],
    "additionalProperties": False,
}
print(json.dumps({
    "model": model,
    "temperature": 0,
    "messages": [
        {"role": "system", "content": "Return JSON matching the supplied schema."},
        {"role": "user", "content": json.dumps({"schema": schema, "task": "confirm readiness"})},
    ],
    "response_format": {
        "type": "json_schema",
        "json_schema": {"name": "provider_readiness", "strict": True, "schema": schema},
    },
}, separators=(",", ":")))
PY
)"

raw_response="$({
  printf 'header = "Authorization: Bearer %s"\n' "$api_key"
} | curl --config - --silent --show-error \
  --noproxy '*' \
  --connect-timeout 15 --max-time 300 \
  --header 'Content-Type: application/json' \
  --data-binary "$request" \
  --write-out $'\n%{http_code}' \
  "${base_url%/}/chat/completions")" || fail "chat completion request failed"
unset api_key
http_status="${raw_response##*$'\n'}"
response="${raw_response%$'\n'*}"
if [[ ! "$http_status" =~ ^2[0-9][0-9]$ ]]; then
  provider_error="$(python3 -c '
import json
import sys

body = sys.stdin.read()
try:
    payload = json.loads(body)
except json.JSONDecodeError:
    print(body[:500].replace("\n", " "))
else:
    error = payload.get("error", payload) if isinstance(payload, dict) else payload
    if isinstance(error, dict):
        safe = {key: error[key] for key in ("code", "type", "message") if key in error}
        print(json.dumps(safe, ensure_ascii=False))
    else:
        print(str(error)[:500])
' <<<"$response")"
  fail "HTTP $http_status: $provider_error"
fi

python3 -c '
import json
import sys

raw = json.load(sys.stdin)
content = raw["choices"][0]["message"]["content"]
if not isinstance(content, str) or json.loads(content) != {"ok": True}:
    raise SystemExit("model provider verification failed: invalid structured content")
usage = raw.get("usage") or {}
prompt = usage.get("prompt_tokens")
completion = usage.get("completion_tokens")
if not isinstance(prompt, int) or isinstance(prompt, bool) or prompt < 1:
    raise SystemExit("model provider verification failed: invalid prompt token usage")
if not isinstance(completion, int) or isinstance(completion, bool) or completion < 0:
    raise SystemExit("model provider verification failed: invalid completion token usage")
print(f"model provider verified: prompt_tokens={prompt} completion_tokens={completion}")
' <<<"$response"
