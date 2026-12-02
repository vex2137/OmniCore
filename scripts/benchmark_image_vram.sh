#!/usr/bin/env bash
# RTX 4060 (8 GB VRAM) Image Generation & VRAM Orchestrator Benchmark Script
# Measures:
#   1. Baseline idle VRAM (nvidia-smi)
#   2. Cold-start model load + image generation time
#   3. Peak VRAM during diffusion sampling (250 ms polling)
#   4. Post-unload VRAM recovery after POST /api/v1/vram/unload
#
# Usage:
#   ./scripts/benchmark_image_vram.sh --model-id <ID> [--url http://127.0.0.1:8000] [--token <TOKEN>] [--width 512] [--height 512] [--steps 20]

set -euo pipefail

BASE_URL="${OMNICORE_URL:-http://127.0.0.1:8000}"
TOKEN="${OMNICORE_API_TOKEN:-}"
MODEL_ID=""
WIDTH=512
HEIGHT=512
STEPS=20
PROMPT="photorealistic studio portrait of a red fox in soft autumn light, sharp focus"
SAMPLER="euler_a"
CFG_SCALE="7.0"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --url) BASE_URL="$2"; shift 2 ;;
    --token) TOKEN="$2"; shift 2 ;;
    --model-id) MODEL_ID="$2"; shift 2 ;;
    --width) WIDTH="$2"; shift 2 ;;
    --height) HEIGHT="$2"; shift 2 ;;
    --steps) STEPS="$2"; shift 2 ;;
    --prompt) PROMPT="$2"; shift 2 ;;
    --sampler) SAMPLER="$2"; shift 2 ;;
    --cfg) CFG_SCALE="$2"; shift 2 ;;
    -h|--help)
      sed -n '2,12p' "$0"
      exit 0
      ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

command -v curl >/dev/null || { echo "curl is required" >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 is required" >&2; exit 1; }
command -v nvidia-smi >/dev/null || { echo "nvidia-smi is required for VRAM benchmark" >&2; exit 1; }

AUTH_HEADER=()
if [[ -n "$TOKEN" ]]; then
  AUTH_HEADER=(-H "Authorization: Bearer ${TOKEN}")
fi

vram_used_mib() {
  nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -n 1 | tr -d ' '
}

vram_total_mib() {
  nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -n 1 | tr -d ' '
}

gpu_name() {
  nvidia-smi --query-gpu=name --format=csv,noheader | head -n 1
}

if [[ -z "$MODEL_ID" ]]; then
  MODEL_ID="$(curl -fsS "${AUTH_HEADER[@]}" "${BASE_URL}/api/v1/images/models" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d[0]["id"] if d else "")')"
  if [[ -z "$MODEL_ID" ]]; then
    echo "No image models registered. Copy a .safetensors or .gguf file to ~/.local/share/omnicore/image_models/ or pass --model-id." >&2
    exit 1
  fi
fi

echo "=== OmniCore v1.1.0 RTX 4060 Image Benchmark ==="
echo "GPU:        $(gpu_name) ($(vram_total_mib) MiB total)"
echo "Backend:    ${BASE_URL}"
echo "Model ID:   ${MODEL_ID}"
echo "Resolution: ${WIDTH}x${HEIGHT}, steps=${STEPS}, sampler=${SAMPLER}, cfg=${CFG_SCALE}"
echo ""

# 1. Ensure clean idle baseline
curl -fsS -X POST "${AUTH_HEADER[@]}" "${BASE_URL}/api/v1/vram/unload" >/dev/null
sleep 1
BASELINE_MIB="$(vram_used_mib)"
echo "[1/4] Baseline idle VRAM: ${BASELINE_MIB} MiB"

# 2. Submit cold-start image generation job and poll nvidia-smi for peak VRAM
PEAK_FILE="$(mktemp)"
echo "$BASELINE_MIB" > "$PEAK_FILE"
trap 'rm -f "$PEAK_FILE"; [[ -n "${POLL_PID:-}" ]] && kill "$POLL_PID" 2>/dev/null || true' EXIT

(
  peak="$BASELINE_MIB"
  while true; do
    cur="$(vram_used_mib)"
    if [[ "$cur" -gt "$peak" ]]; then
      peak="$cur"
      echo "$peak" > "$PEAK_FILE"
    fi
    sleep 0.25
  done
) &
POLL_PID=$!

START_NS="$(date +%s%N)"
PAYLOAD="$(python3 - <<PY
import json
print(json.dumps({
    "model_id": ${MODEL_ID@Q},
    "prompt": ${PROMPT@Q},
    "width": ${WIDTH},
    "height": ${HEIGHT},
    "steps": ${STEPS},
    "cfg_scale": float(${CFG_SCALE}),
    "sampler": ${SAMPLER@Q},
    "vae_tiling": True
}))
PY
)"

JOB_JSON="$(curl -fsS -X POST "${AUTH_HEADER[@]}" -H "Content-Type: application/json" -d "$PAYLOAD" "${BASE_URL}/api/v1/images/generations")"
JOB_ID="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["id"])' "$JOB_JSON")"
echo "[2/4] Submitted job ${JOB_ID} — polling progress..."

while true; do
  STATUS_JSON="$(curl -fsS "${AUTH_HEADER[@]}" "${BASE_URL}/api/v1/images/generations/${JOB_ID}")"
  STATE="$(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["state"])' "$STATUS_JSON")"
  STEP="$(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(f"{d[\"current_step\"]}/{d[\"total_steps\"]}")' "$STATUS_JSON")"
  printf "\r      state=%-15s step=%-8s vram=%s MiB" "$STATE" "$STEP" "$(vram_used_mib)"
  if [[ "$STATE" == "completed" || "$STATE" == "failed" || "$STATE" == "cancelled" ]]; then
    echo ""
    break
  fi
  sleep 0.3
done

END_NS="$(date +%s%N)"
kill "$POLL_PID" 2>/dev/null || true
wait "$POLL_PID" 2>/dev/null || true
unset POLL_PID

WALL_SEC="$(python3 -c "print(f'{(${END_NS} - ${START_NS}) / 1e9:.3f}')")"
PEAK_MIB="$(cat "$PEAK_FILE")"
DELTA_MIB="$((PEAK_MIB - BASELINE_MIB))"

if [[ "$STATE" != "completed" ]]; then
  echo "Generation ended with state=${STATE}: ${STATUS_JSON}" >&2
  exit 1
fi

GEN_SEC="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("generation_seconds"))' "$STATUS_JSON")"
LOAD_SEC="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("model_load_seconds"))' "$STATUS_JSON")"
echo "[3/4] Completed! wall=${WALL_SEC}s  engine_gen=${GEN_SEC}s  model_load=${LOAD_SEC}s  peak_vram=${PEAK_MIB} MiB (+${DELTA_MIB} MiB)"

# 3. Unload VRAM and measure recovery
UNLOAD_JSON="$(curl -fsS -X POST "${AUTH_HEADER[@]}" "${BASE_URL}/api/v1/vram/unload")"
sleep 1
RECOVERED_MIB="$(vram_used_mib)"
RESIDUAL_MIB="$((RECOVERED_MIB - BASELINE_MIB))"
echo "[4/4] Post-unload VRAM:   ${RECOVERED_MIB} MiB (residual vs baseline: ${RESIDUAL_MIB} MiB)"
echo ""
echo "=== Summary ==="
printf "Baseline VRAM:       %6s MiB\n" "$BASELINE_MIB"
printf "Peak VRAM:           %6s MiB (+%s MiB)\n" "$PEAK_MIB" "$DELTA_MIB"
printf "Post-Unload VRAM:    %6s MiB (delta %+d MiB)\n" "$RECOVERED_MIB" "$RESIDUAL_MIB"
printf "Cold-Start Wall:     %6s s\n" "$WALL_SEC"
printf "Engine Gen Time:     %6s s\n" "$GEN_SEC"
printf "Model Load Time:     %6s s\n" "${LOAD_SEC:-N/A}"
