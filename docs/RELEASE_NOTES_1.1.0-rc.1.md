# OmniCore 1.1.0-rc.1 Release Notes

Release candidate `1.1.0-rc.1` (PEP 440: `1.1.0rc1`, channel: `rc`) introduces local Image Generation via `stable-diffusion.cpp`, centralized Exclusive GPU Mode VRAM orchestration, and the built-in responsive Desktop & Mobile Web UI while preserving full `1.0.0` text/agent/hardware parity.

## Highlights

### Local Image Generation & Multi-Component Models (`stable-diffusion.cpp`)
- **Centralized VRAM Orchestrator (Exclusive GPU Mode):** Automatically coordinates GPU ownership between `llama.cpp` LLM inference and `stable-diffusion.cpp` image generation with verified VRAM release, configurable idle auto-unload, and `POST /api/v1/vram/unload`.
- **Multi-Component Architectures (`FLUX.2-klein`, `FLUX.1`, `Z-Image`, `SD3` GGUF):** Extended the image model registry, 1-level subfolder scanner, and CLI builder to auto-pair and manually configure `--diffusion-model`, `--llm`, `--t5xxl`, `--clip_l`, and `--vae` companion files while keeping monolithic single-file checkpoints (`-m`) working out of the box.
- **Scan Directory Management:** Persistent `image_model_dirs` storage with `GET/POST/DELETE /api/v1/images/directories`, live scan directory visibility under `Model obrazowy` and Settings, and visual folder selection.
- **Gap-Free Hardware-Aware Presets:** Symmetrical 4×2 desktop / 2×4 mobile resolution presets with dynamic GPU VRAM detection, custom resolution badge, and live step-rate ETA progress.

### Responsive Web UI & Chat Workspace
- **Built-in Desktop & Mobile Web UI:** Zero-framework responsive interface (`backend/src/omnicore/web/`) with complete `en-US` and `pl-PL` localization (`367/367` keys), dark/light themes, dark WebKit scrollbars, real OmniCore SVG icon/favicon, customizable keyboard shortcuts, auto chat naming, and inline rename.
- **LM Studio-Style Model, Quantization & Runtime Drawer:** Collapsible drawer with local GGUF filtering, VRAM fit badges, GPU Layers slider, Context Size (`n_ctx`) slider + `"Max modelu"` native GGUF `context_length` preset, KV Cache quantization (`f16`/`q8_0`/`q4_0`), Temperature presets, and `Auto / Max modelu` unlimited output tokens.
- **Accurate Hybrid/SSM & GGUF KV Cache VRAM Estimator:** Exposes real GGUF layout metadata (`block_count`, array `head_count_kv`, `key_length`/`value_length`, `full_attention_interval`, `sliding_window`, `shortconv`) so hybrid/SSM models like `LFM3 1.7B` at `262144` context estimate VRAM accurately instead of assuming dense MHA.
- **1M Token Ceiling & Safe Validation Details:** Raised `context_size` / `max_tokens` / `manual_tokens` validation ceiling to `1_048_576` with `max_tokens: null` / `-1` unlimited generation, and surfaced safe field-level validation error details without echoing rejected user input values.
- **Inline Agent Chat & Folder Permission Card:** Live inline Agent run polling inside Chat with collapsible step summaries, inline write approvals, Stop cancellation, and an interactive folder-permission card (`Grant Access & Resume`) backed by `GET /api/v1/files/browse` and `POST /api/v1/agents/runs/{run_id}/retry`.

---

## Reproducible Desktop Build Instructions

```bash
uv sync --frozen --extra desktop --group gui-test --group packaging
.venv/bin/python scripts/export_contracts.py --check
.venv/bin/pytest backend/tests -q
.venv/bin/python scripts/build_appimage.py --llama-server /path/to/llama-server
```

Existing configuration under `~/.config/omnicore/` and local models/history under `~/.local/share/omnicore/` are preserved automatically.
