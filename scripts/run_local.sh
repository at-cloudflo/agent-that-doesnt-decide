#!/usr/bin/env bash
# Start the demo on a laptop without Docker: trusted API + console on :8080, agent runner on :8090.
#   ./scripts/run_local.sh            then open http://localhost:8080/console
# Optional .env in the repo root: GOOGLE_API_KEY=...  ADK_MODEL=...
# The model key is only passed to the agent runner.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
if [ -f .env ]; then set -a; . ./.env; set +a; fi
export PYTHONPATH="src:."
mkdir -p var
if [ -z "${NEXA_VAULT_KEY:-}" ]; then
  [ -s var/vault.key ] || "$PY" -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" > var/vault.key
  NEXA_VAULT_KEY="$(cat var/vault.key)"; export NEXA_VAULT_KEY
fi
API_PORT="${API_PORT:-8080}"; RUNNER_PORT="${RUNNER_PORT:-8090}"
trap 'kill 0' EXIT INT TERM
env -u GOOGLE_API_KEY -u GEMINI_API_KEY -u GOOGLE_GENAI_USE_VERTEXAI \
  NEXA_CONSOLE_ENABLED=1 NEXA_CONSOLE_AUTH=none NEXA_CONSOLE_WRITE=1 NEXA_AGENT_RUNNER_URL="http://127.0.0.1:${RUNNER_PORT}" \
  "$PY" -m uvicorn --factory nexasupply.api:get_app --host 127.0.0.1 --port "$API_PORT" &
env -u NEXA_VAULT_KEY -u NEXA_INTEGRITY_KEY TRUSTED_API_URL="http://127.0.0.1:${API_PORT}" \
  "$PY" -m uvicorn --factory agent.runner_service:get_app --host 127.0.0.1 --port "$RUNNER_PORT" &
echo "Console: http://localhost:${API_PORT}/console   (Ctrl+C to stop; delete ./var to reset)"
wait
