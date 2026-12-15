#!/usr/bin/env bash
# Helper launcher for OmniCore + memory-bounded YuE2-3B (8 GB VRAM / 32 GiB RAM safe)
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
RUNNER_DIR="${YUE_RUNNER_DIR:-${REPO_DIR}/../yue-runner}"
RUNNER_PY="${RUNNER_DIR}/.venv/bin/python"
RUNNER_SCRIPT="${RUNNER_DIR}/runner.py"
RUNNER_PORT="${YUE_PORT:-8092}"
OMNICORE_PORT="${OMNICORE_PORT:-8000}"

# 8 GB VRAM / 32 GiB RAM safety defaults (FP8 AR + low_vram staged AR/NAR/VAE).
QUANTIZE="${YUE_QUANTIZE:-auto}"
COT_MODE="${YUE_COT:-full}"
MEMORY_BUDGET_GIB="${YUE_MEMORY_BUDGET_GIB:-8.0}"
MEMORY_HIGH="${YUE_MEMORY_HIGH:-16G}"
MEMORY_MAX="${YUE_MEMORY_MAX:-20G}"
MEMORY_SWAP_MAX="${YUE_MEMORY_SWAP_MAX:-4G}"

if [[ ! -x "$RUNNER_PY" || ! -f "$RUNNER_SCRIPT" ]]; then
  echo "YuE2 runner not found at $RUNNER_DIR" >&2
  exit 1
fi

run_with_memory_cap() {
  export YUE_MEMORY_HIGH="$MEMORY_HIGH"
  export YUE_MEMORY_MAX="$MEMORY_MAX"
  export PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}"

  if [[ "${YUE_NO_SYSTEMD_CAP:-0}" != "1" ]] \
      && command -v systemd-run >/dev/null 2>&1 \
      && systemd-run --user --scope --quiet true 2>/dev/null; then
    echo "Starting YuE2-3B in systemd user scope (MemoryHigh=$MEMORY_HIGH, MemoryMax=$MEMORY_MAX, SwapMax=$MEMORY_SWAP_MAX)…" >&2
    exec systemd-run --user --scope --quiet \
      -p "MemoryHigh=${MEMORY_HIGH}" \
      -p "MemoryMax=${MEMORY_MAX}" \
      -p "MemorySwapMax=${MEMORY_SWAP_MAX}" \
      -p "OOMPolicy=kill" \
      -- "$@"
  fi
  echo "systemd-run --user unavailable; launching YuE2-3B runner directly (quantize=$QUANTIZE, budget=${MEMORY_BUDGET_GIB} GiB)." >&2
  exec "$@"
}

case "${1:-help}" in
  runner)
    shift
    run_with_memory_cap \
      "$RUNNER_PY" "$RUNNER_SCRIPT" \
      --serve --host 127.0.0.1 --port "$RUNNER_PORT" \
      --low-vram \
      --quantize "$QUANTIZE" \
      --cot "$COT_MODE" \
      --memory-budget-gib "$MEMORY_BUDGET_GIB" \
      "$@"
    ;;
  omnicore)
    shift
    export OMNICORE_AUDIO_EXTERNAL_URL="http://127.0.0.1:${RUNNER_PORT}/v1/audio"
    export OMNICORE_AUDIO_EXTERNAL_API_STYLE="generic"
    export OMNICORE_AUDIO_GENERATION_TIMEOUT="${OMNICORE_AUDIO_GENERATION_TIMEOUT:-1800}"
    export OMNICORE_AUDIO_MAX_DURATION_SECONDS="${OMNICORE_AUDIO_MAX_DURATION_SECONDS:-240}"
    cd "$REPO_DIR"
    exec uv run --frozen omnicore --host 127.0.0.1 --port "$OMNICORE_PORT" "$@"
    ;;
  omnicore-cli)
    shift
    export OMNICORE_AUDIO_COMMAND_TEMPLATE="${RUNNER_PY} ${RUNNER_SCRIPT} --low-vram --quantize ${QUANTIZE} --cot ${COT_MODE} --memory-budget-gib ${MEMORY_BUDGET_GIB} --prompt {prompt} --style-tags {style} --duration {duration} --seed {seed} --output {output}"
    export OMNICORE_AUDIO_GENERATION_TIMEOUT="${OMNICORE_AUDIO_GENERATION_TIMEOUT:-1800}"
    export OMNICORE_AUDIO_MAX_DURATION_SECONDS="${OMNICORE_AUDIO_MAX_DURATION_SECONDS:-240}"
    cd "$REPO_DIR"
    exec uv run --frozen omnicore --host 127.0.0.1 --port "$OMNICORE_PORT" "$@"
    ;;
  *)
    cat <<EOF
Usage:
  # Terminal 1 — Recommended 8 GB VRAM / 32 GiB RAM staged FP8 HTTP runner:
  $0 runner

  # Terminal 2 — Start OmniCore Web UI wired to YuE2-3B:
  $0 omnicore

  # Or single-process CLI mode (launches runner per job via OMNICORE_AUDIO_COMMAND_TEMPLATE):
  $0 omnicore-cli
EOF
    ;;
esac
