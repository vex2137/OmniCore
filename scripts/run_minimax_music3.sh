#!/usr/bin/env bash
# Helper launcher for OmniCore + memory-bounded MiniMax Music 3.0 (8 GB VRAM / 32 GiB RAM safe)
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
RUNNER_DIR="${MINIMAX_MUSIC3_RUNNER_DIR:-${REPO_DIR}/../minimax-music3-runner}"
RUNNER_PY="${RUNNER_DIR}/.venv/bin/python"
RUNNER_SCRIPT="${RUNNER_DIR}/runner.py"
RUNNER_PORT="${MINIMAX_MUSIC3_PORT:-8091}"
OMNICORE_PORT="${OMNICORE_PORT:-8000}"

# Memory safety caps (prevents desktop freeze / kswapd0 thrashing on 32 GiB hosts).
MEMORY_MODE="${MINIMAX_MEMORY_MODE:-staged}"
QUANTIZE="${MINIMAX_QUANTIZE:-auto}"
VRAM_FRACTION="${MINIMAX_VRAM_FRACTION:-0.95}"
MEMORY_HIGH="${MINIMAX_MEMORY_HIGH:-18G}"
MEMORY_MAX="${MINIMAX_MEMORY_MAX:-22G}"
MEMORY_SWAP_MAX="${MINIMAX_MEMORY_SWAP_MAX:-4G}"

if [[ ! -x "$RUNNER_PY" || ! -f "$RUNNER_SCRIPT" ]]; then
  echo "MiniMax Music 3.0 runner not found at $RUNNER_DIR" >&2
  exit 1
fi

run_with_memory_cap() {
  export MINIMAX_MEMORY_HIGH="$MEMORY_HIGH"
  export MINIMAX_MEMORY_MAX="$MEMORY_MAX"
  export PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}"

  if [[ "${MINIMAX_NO_SYSTEMD_CAP:-0}" != "1" ]] \
      && command -v systemd-run >/dev/null 2>&1 \
      && systemd-run --user --scope --quiet true 2>/dev/null; then
    echo "Starting MiniMax Music 3.0 in systemd user scope (MemoryHigh=$MEMORY_HIGH, MemoryMax=$MEMORY_MAX, SwapMax=$MEMORY_SWAP_MAX)…" >&2
    exec systemd-run --user --scope --quiet \
      -p "MemoryHigh=${MEMORY_HIGH}" \
      -p "MemoryMax=${MEMORY_MAX}" \
      -p "MemorySwapMax=${MEMORY_SWAP_MAX}" \
      -p "OOMPolicy=kill" \
      -- "$@"
  fi
  echo "systemd-run --user unavailable; launching runner directly (mode=$MEMORY_MODE, vram_fraction=$VRAM_FRACTION)." >&2
  exec "$@"
}

case "${1:-help}" in
  runner)
    shift
    run_with_memory_cap \
      "$RUNNER_PY" "$RUNNER_SCRIPT" \
      --serve --host 127.0.0.1 --port "$RUNNER_PORT" \
      --memory-mode "$MEMORY_MODE" \
      --quantize "$QUANTIZE" \
      --vram-fraction "$VRAM_FRACTION" \
      "$@"
    ;;
  runner-lowram)
    shift
    MEMORY_MODE="disk_staged"
    MEMORY_HIGH="${MINIMAX_MEMORY_HIGH:-10G}"
    MEMORY_MAX="${MINIMAX_MEMORY_MAX:-14G}"
    run_with_memory_cap \
      "$RUNNER_PY" "$RUNNER_SCRIPT" \
      --serve --host 127.0.0.1 --port "$RUNNER_PORT" \
      --memory-mode disk_staged \
      --quantize "$QUANTIZE" \
      --vram-fraction "$VRAM_FRACTION" \
      "$@"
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
    export OMNICORE_AUDIO_COMMAND_TEMPLATE="${RUNNER_PY} ${RUNNER_SCRIPT} --memory-mode ${MEMORY_MODE} --quantize ${QUANTIZE} --vram-fraction ${VRAM_FRACTION} --prompt {prompt} --style-tags {style} --negative-prompt {negative_prompt} --duration {duration} --seed {seed} --output {output}"
    export OMNICORE_AUDIO_GENERATION_TIMEOUT="${OMNICORE_AUDIO_GENERATION_TIMEOUT:-1800}"
    export OMNICORE_AUDIO_MAX_DURATION_SECONDS="${OMNICORE_AUDIO_MAX_DURATION_SECONDS:-300}"
    cd "$REPO_DIR"
    exec uv run --frozen omnicore --host 127.0.0.1 --port "$OMNICORE_PORT" "$@"
    ;;
  *)
    cat <<EOF
Usage:
  # Terminal 1 — Recommended 8 GB VRAM / 32 GiB RAM staged HTTP runner (with systemd MemoryMax cap):
  $0 runner

  # Terminal 1 (alt) — Ultra-low RAM (~5-8 GiB) NVMe disk-offload runner:
  $0 runner-lowram

  # Terminal 2 — Start OmniCore Web UI wired to MiniMax Music 3.0:
  $0 omnicore

  # Or single-process CLI mode (launches runner per job via OMNICORE_AUDIO_COMMAND_TEMPLATE):
  $0 omnicore-cli
EOF
    ;;
esac
