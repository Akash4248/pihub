#!/usr/bin/env bash
# Run the full PIHUB backend natively (no docker-compose for the Python services).
# Starts Qdrant + Mongo in Docker (lightweight, required by the services),
# then launches all FastAPI services as background processes with logs.
#
# Usage:
#   ./run_backend.sh            # start everything
#   ./run_backend.sh stop       # stop everything
#   ./run_backend.sh logs       # tail all service logs
#   ./run_backend.sh status     # show running services
#
# Prereqs: backend/.venv, backend/.env, docker (for qdrant/mongo).
# For media enrichment also run cobalt + searxng (see bottom of script).

set -euo pipefail
cd "$(dirname "$0")"
ROOT="${PWD}"

LOG_DIR="${LOG_DIR:-$ROOT/.local_run/logs}"
PID_DIR="${PID_DIR:-$ROOT/.local_run/pids}"
PIHUB_DATA_ROOT="${PIHUB_DATA_ROOT:-$ROOT/.local_run}"
TEXTBOOKS_ROOT="${TEXTBOOKS_ROOT:-$ROOT/../../TEXTBOOKS}"
mkdir -p "$LOG_DIR" "$PID_DIR"

# ── Resolve Python ────────────────────────────────────────────────────────────
# Auto-create the venv if it doesn't exist, then install requirements.
VENV="${ROOT}/.venv"
if [[ ! -f "${VENV}/bin/python" ]]; then
  echo ">> .venv not found. Creating virtual environment at ${VENV} ..."
  python3 -m venv "${VENV}"
  echo ">> Installing requirements from all services..."
  "${VENV}/bin/pip" install --upgrade pip -q
  while IFS= read -r req; do
    echo "   Installing $req"
    "${VENV}/bin/pip" install -r "$req" -q
  done < <(find "${ROOT}" -maxdepth 2 -name "requirements.txt" ! -path "*/.venv/*" | sort)
  echo ">> venv ready."
fi

PY=""
for candidate in "${PYTHON_BIN:-}" "${VENV}/bin/python" "$(command -v python3 || true)" /usr/bin/python3; do
  if [[ -n "$candidate" && -x "$candidate" ]] && "$candidate" -c 'import uvicorn' >/dev/null 2>&1; then
    PY="$candidate"
    break
  fi
done
if [[ -z "$PY" ]]; then
  echo "[ERROR] No Python interpreter with uvicorn found."
  echo "        Install the backend requirements into ${VENV} or set PYTHON_BIN."
  exit 1
fi
if [[ "$PY" != "${VENV}/bin/python" ]]; then
  echo ">> ${VENV} is missing uvicorn; using ${PY}"
fi
# Local substitutes for the Docker volume mounts so native runs don't need root.
mkdir -p "$PIHUB_DATA_ROOT"/{uploads,work,media,packs,textbooks,models/gemma4_audio,models/sentence-transformers/embedding,models/sentence-transformers/retrieval,content,curriculum,artifacts,pihub_packs,pihub_cache,pihub_storage,pihub_logs}
mkdir -p "$PIHUB_DATA_ROOT/packs/pdf_manifests"

# service name -> "dir : module:app : port"
# Each service is run from its own directory so `from app...` resolves
# (matches the Docker images where PYTHONPATH=/app and /app/app is the package).
SERVICES=(
  "gateway:gateway:app.main:app:8000"
  "content-pipeline:content-pipeline:app.main:app:8001"
  "inference-service:inference-service:app.main:app:8010"
  "pihub:pihub:api.main:app:8020"
  "pack-service:pack-service:app.main:app:8030"
  "voice-service:voice-service:app:app:8050"
)

DOCKER_STORES=(qdrant mongo)

# Start Qdrant + Mongo in Docker (non-blocking; fails soft if docker/pull is slow).
# Pass `nostores` to skip entirely (e.g. when stores run elsewhere).
start_stores() {
  if ! command -v docker >/dev/null 2>&1; then
    echo ">> docker not found; skipping stores (set QDRANT_URL/MONGO_URL in .env)"
    return 0
  fi
  echo ">> starting docker stores (qdrant, mongo) in background"
  docker rm -f pihub-qdrant pihub-mongo >/dev/null 2>&1 || true
  docker run -d --name pihub-qdrant -p 6333:6333 qdrant/qdrant:v1.13.4 >/dev/null 2>&1 &
  docker run -d --name pihub-mongo  -p 27017:27017 mongo:7.0 >/dev/null 2>&1 &
  echo "   (stores launching in background; services will retry connection)"
}

stop_stores() {
  echo ">> stopping docker stores"
  docker rm -f pihub-qdrant pihub-mongo >/dev/null 2>&1 || true
}

port_in_use() {
  command -v ss >/dev/null 2>&1 && ss -ltn "sport = :$1" 2>/dev/null | grep -q LISTEN
}

start_service() {
  local name="$1" dir="$2" mod="$3" appobj="$4" port="$5"
  if port_in_use "$port"; then
    echo "   [SKIP] $name is already listening on :$port"
    return 0
  fi
  echo ">> starting $name on :$port"
  cd "$dir"
  local upload_path="${UPLOAD_DIR:-$PIHUB_DATA_ROOT/uploads}"
  [[ "$upload_path" == /shared* ]] && upload_path="$PIHUB_DATA_ROOT/uploads"
  local work_path="${WORK_DIR:-$PIHUB_DATA_ROOT/work}"
  [[ "$work_path" == /shared* ]] && work_path="$PIHUB_DATA_ROOT/work"
  local media_path="${MEDIA_STORAGE_PATH:-$PIHUB_DATA_ROOT/media}"
  [[ "$media_path" == /shared* ]] && media_path="$PIHUB_DATA_ROOT/media"
  local pack_path="${PACK_STORAGE_PATH:-$PIHUB_DATA_ROOT/packs}"
  [[ "$pack_path" == /shared* ]] && pack_path="$PIHUB_DATA_ROOT/packs"
  local content_path="${CONTENT_DIR:-$PIHUB_DATA_ROOT/content}"
  [[ "$content_path" == /shared* ]] && content_path="$PIHUB_DATA_ROOT/content"
  local artifacts_path="${ARTIFACTS_DIR:-$PIHUB_DATA_ROOT/artifacts}"
  [[ "$artifacts_path" == /shared* ]] && artifacts_path="$PIHUB_DATA_ROOT/artifacts"

  PYTHONUNBUFFERED=1 \
  PYTHONPATH="$ROOT:${PWD}:${PWD}/.." \
  UPLOAD_DIR="$upload_path" \
  WORK_DIR="$work_path" \
  MEDIA_STORAGE_PATH="$media_path" \
  PACK_STORAGE_PATH="$pack_path" \
  CONTENT_DIR="$content_path" \
  ARTIFACTS_DIR="$artifacts_path" \
  CURRICULUM_GRAPH_PATH="${CURRICULUM_GRAPH_PATH:-$PIHUB_DATA_ROOT/work/curriculum_graph.json}" \
  CURRICULUM_RELATION_GRAPH_PATH="${CURRICULUM_RELATION_GRAPH_PATH:-$PIHUB_DATA_ROOT/work/curriculum_relation_graph.json}" \
  CURRICULUM_BUILD_DIR="${CURRICULUM_BUILD_DIR:-$PIHUB_DATA_ROOT/curriculum}" \
  CURRICULUM_MANIFEST_PATH="${CURRICULUM_MANIFEST_PATH:-$PIHUB_DATA_ROOT/curriculum/curriculum_manifest.json}" \
  PACKS_DIR="${PACKS_DIR:-$PIHUB_DATA_ROOT/pihub_packs}" \
  TEXTBOOKS_ROOT="${TEXTBOOKS_ROOT}" \
  PDF_LIBRARY_PATH="${PDF_LIBRARY_PATH:-$TEXTBOOKS_ROOT}" \
  PDF_MANIFEST_PATH="${PDF_MANIFEST_PATH:-$PIHUB_DATA_ROOT/packs/pdf_manifests/pdf_manifest.json}" \
  PIHUB_DB_PATH="${PIHUB_DB_PATH:-$PIHUB_DATA_ROOT/pihub.sqlite3}" \
  CACHE_DIR="${CACHE_DIR:-$PIHUB_DATA_ROOT/pihub_cache}" \
  STORAGE_DIR="${STORAGE_DIR:-$PIHUB_DATA_ROOT/pihub_storage}" \
  LOGS_DIR="${LOGS_DIR:-$PIHUB_DATA_ROOT/pihub_logs}" \
  GEMMA_MODEL_CACHE_DIR="${GEMMA_MODEL_CACHE_DIR:-$PIHUB_DATA_ROOT/models/gemma4_audio}" \
  EMBEDDING_CACHE_DIR="${EMBEDDING_CACHE_DIR:-$PIHUB_DATA_ROOT/models/sentence-transformers/embedding}" \
  LOCAL_RETRIEVAL_CACHE_DIR="${LOCAL_RETRIEVAL_CACHE_DIR:-$PIHUB_DATA_ROOT/models/sentence-transformers/retrieval}" \
  EMBEDDING_FALLBACK="${EMBEDDING_FALLBACK:-hash}" \
  CONTENT_GENERATION_BACKEND="${CONTENT_GENERATION_BACKEND:-llama}" \
  LLAMA_MODEL_PATH="${LLAMA_MODEL_PATH:-$ROOT/inference-service/models/model.gguf}" \
  CONTENT_PIPELINE_URL="${CONTENT_PIPELINE_URL:-http://localhost:8001}" \
  INFERENCE_SERVICE_URL="${INFERENCE_SERVICE_URL:-http://localhost:8010}" \
  PIHUB_URL="${PIHUB_URL:-http://localhost:8020}" \
  PACK_SERVICE_URL="${PACK_SERVICE_URL:-http://localhost:8030}" \
  VOICE_SERVICE_URL="${VOICE_SERVICE_URL:-http://localhost:8050}" \
  VOICE_SERVICE_ENABLED="${VOICE_SERVICE_ENABLED:-true}" \
  SIMULATIONS_DIR="${SIMULATIONS_DIR:-$ROOT/../phet_downloads}" \
  QDRANT_URL="${QDRANT_URL:-http://localhost:6333}" \
  MONGO_URL="${MONGO_URL:-mongodb://localhost:27017}" \
  ALLOW_ANONYMOUS_DEV="${ALLOW_ANONYMOUS_DEV:-true}" \
  INTERNAL_SERVICE_KEY="${INTERNAL_SERVICE_KEY:-c8387e80d8d42210e6fc10ef781f5f12c63e5f5321a8ec69ad4009c52faa6ca7}" \
  ENVIRONMENT="${ENVIRONMENT:-development}" \
    nohup "$PY" -m uvicorn "${mod}:${appobj}" --host 0.0.0.0 --port "$port" \
    >"$LOG_DIR/$name.log" 2>&1 &
  pid=$!
  echo $pid >"$PID_DIR/$name.pid"
  cd "$ROOT"
}

stop_service() {
  local name="$1" port="${2:-}"
  if [[ -f "$PID_DIR/$name.pid" ]]; then
    local pid; pid="$(cat "$PID_DIR/$name.pid")"
    echo ">> stopping $name (pid $pid)"
    kill "$pid" 2>/dev/null || true
    rm -f "$PID_DIR/$name.pid"
  fi
  if [[ -n "$port" ]] && port_in_use "$port"; then
    echo ">> freeing port :$port"
    fuser -k -n tcp "$port" 2>/dev/null || true
  fi
}

cmd="${1:-start}"
NO_STORES=0
case "$cmd" in
  start|nostores)
    [[ "$cmd" == "nostores" ]] && NO_STORES=1
    if [[ "$NO_STORES" -eq 0 ]]; then start_stores; else echo ">> skipping docker stores"; fi
    for s in "${SERVICES[@]}"; {
      IFS=':' read -r name dir mod appobj port <<<"$s"
      start_service "$name" "$dir" "$mod" "$appobj" "$port"
    }
    echo
    echo "All services launched. Logs in $LOG_DIR/"
    echo "Health: curl http://localhost:8000/health"
    echo "Stop:   ./run_backend.sh stop"
    ;;
  stop)
    for s in "${SERVICES[@]}"; { IFS=':' read -r name _ _ _ port <<<"$s"; stop_service "$name" "$port"; }
    stop_stores
    echo "Stopped."
    ;;
  status)
    for s in "${SERVICES[@]}"; {
      IFS=':' read -r name dir _ _ port <<<"$s"
      if [[ -f "$PID_DIR/$name.pid" ]] && kill -0 "$(cat "$PID_DIR/$name.pid")" 2>/dev/null; then
        printf "  %-20s :%s  RUNNING (pid %s)\n" "$name" "$port" "$(cat "$PID_DIR/$name.pid")"
      elif port_in_use "$port"; then
        printf "  %-20s :%s  RUNNING (external)\n" "$name" "$port"
      else
        printf "  %-20s :%s  stopped\n" "$name" "$port"
      fi
    }
    ;;
  logs)
    exec tail -f "$LOG_DIR"/*.log
    ;;
  *)
    echo "Usage: $0 {start|stop|status|logs}"
    exit 1
    ;;
esac
