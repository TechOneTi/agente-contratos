#!/usr/bin/env bash
set -euo pipefail
umask 077
RAIZ="$(cd "$(dirname "$0")/.." && pwd)"
PY="$RAIZ/backend/.venv/bin/python"

if [ ! -x "$PY" ]; then
  echo "Ambiente Python não encontrado em backend/.venv. Veja o README (instalação)." >&2
  exit 1
fi

MOCK="${ORACLE_MOCK:-}"
if [ -z "$MOCK" ] && [ -f "$RAIZ/.env" ]; then
  MOCK="$(grep -E '^ORACLE_MOCK=' "$RAIZ/.env" | tail -1 | cut -d= -f2- | tr -d '"'"'"' ' | tr 'A-Z' 'a-z' || true)"
fi

trap 'trap - INT TERM EXIT; echo; echo "Encerrando..."; kill 0 2>/dev/null' INT TERM EXIT

if [ "$MOCK" = "true" ]; then
  echo ">> Oracle SIMULADO em http://127.0.0.1:8001"
  (cd "$RAIZ/backend" && "$PY" -m uvicorn mock_oracle.app:app --host 127.0.0.1 --port 8001 --log-level warning) &
fi

echo ">> Backend em http://127.0.0.1:8000"
(cd "$RAIZ/backend" && "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir app --timeout-graceful-shutdown 3) &

echo ">> Frontend em http://localhost:5173"
(cd "$RAIZ/frontend" && npm run dev -- --host localhost --port 5173 --strictPort) &

wait -n
