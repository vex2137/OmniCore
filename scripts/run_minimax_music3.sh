#!/usr/bin/env bash
# Helper launcher for OmniCore + isolated MiniMax Music 3.0 (8 GB VRAM layer-streaming)
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
RUNNER_DIR="${MINIMAX_MUSIC3_RUNNER_DIR:-/home/lunex/Projekty/minimax-music3-runner}"
RUNNER_PY="${RUNNER_DIR}/.venv/bin/python"
RUNNER_SCRIPT="${RUNNER_DIR}/runner.py"
RUNNER_PORT="${MINIMAX_MUSIC3_PORT:-8091}"
OMNICORE_PORT="${OMNICORE_PORT:-8000}"

if [[ ! -x "$RUNNER_PY" || ! -f "$RUNNER_SCRIPT" ]]; then
  echo "MiniMax Music 3.0 runner not found at $RUNNER_DIR" >&2
  exit 1
fi

case "${1:-help}" in
  runner)
    shift
    exec "$RUNNER_PY" "$RUNNER_SCRIPT" --serve --host 127.0.0.1 --port "$RUNNER_PORT" "$@"
    ;;
  omnicore)
    shift
    export OMNICORE_AUDIO_EXTERNAL_URL="http://127.0.0.1:${RUNNER_PORT}/v1/audio"
    export OMNICORE_AUDIO_EXTERNAL_API_STYLE="generic"
    export OMNICORE_AUDIO_GENERATION_TIMEOUT="${OMNICORE_AUDIO_GENERATION_TIMEOUT:-1800}"
    export OMNICORE_AUDIO_MAX_DURATION_SECONDS="${OMNICORE_AUDIO_MAX_DURATION_SECONDS:-300}"
    cd "$REPO_DIR"
    exec uv run --frozen omnicore --host 127.0.0.1 --port "$OMNICORE_PORT" "$@"
    ;;
  omnicore-cli)
    shift
    export OMNICORE_AUDIO_COMMAND_TEMPLATE="${RUNNER_PY} ${RUNNER_SCRIPT} --prompt {prompt} --style-tags {style} --negative-prompt {negative_prompt} --duration {duration} --seed {seed} --output {output}"
    export OMNICORE_AUDIO_GENERATION_TIMEOUT="${OMNICORE_AUDIO_GENERATION_TIMEOUT:-1800}"
    export OMNICORE_AUDIO_MAX_DURATION_SECONDS="${OMNICORE_AUDIO_MAX_DURATION_SECONDS:-300}"
    cd "$REPO_DIR"
    exec uv run --frozen omnicore --host 127.0.0.1 --port "$OMNICORE_PORT" "$@"
    ;;
  *)
    cat <<EOF
Usage:
  # Terminal 1 — Start MiniMax Music 3.0 (8 GB VRAM layer-streaming HTTP server):
  $0 runner [--offload-transformer]

  # Terminal 2 — Start OmniCore Web UI wired to MiniMax Music 3.0:
  $0 omnicore

  # Or single-process CLI mode (launches runner per job via OMNICORE_AUDIO_COMMAND_TEMPLATE):
  $0 omnicore-cli
EOF
    ;;
esac
