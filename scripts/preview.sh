#!/usr/bin/env bash
# Preview entry point: bring up Postgres if this machine ships the helper, apply migrations,
# then serve the API and the desk on the port the preview asks for.
set -euo pipefail

PORT="${PORT:-3000}"
CLI=".venv/bin/entagon"
if [ ! -x "$CLI" ]; then
  CLI="entagon"
fi

if command -v mlai-service >/dev/null 2>&1; then
  mlai-service start postgres >/dev/null 2>&1 || true
fi

"$CLI" init >/dev/null 2>&1 || true

export ENTAGON_API_URL="http://127.0.0.1:${PORT}"
exec "$CLI" serve --host 0.0.0.0 --port "$PORT"
