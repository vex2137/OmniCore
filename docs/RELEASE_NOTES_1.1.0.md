# OmniCore 1.1.0 Release Notes

OmniCore `1.1.0` (channel: `stable`) delivers local Image Generation via `stable-diffusion.cpp`, centralized Exclusive GPU Mode VRAM orchestration, a built-in responsive Desktop & Mobile Web UI, and a complete Jetpack Compose UI/UX & streaming overhaul for the native Android client — while preserving all `1.0.0` security policies (`FilePolicy`, `SecurityBoundary`), text/agent capabilities, and hardware parity.

## Highlights

### Native Android Client (`1.1.0`, `versionCode 13`)
- **Modern Obsidian/Slate Design System:** Cohesive dark and light themes matching the OmniCore Web UI (`OmniTheme`), tabular figures (`tnum`), top-bar status pill, 2×2 dashboard metric grid, tightened Chat header with quick generation parameters bottom sheet, Material 3 `Switch` settings rows, human-readable download progress (`MB`/`GB`), and structured hardware telemetry cards.
- **Native Markdown & Code Blocks:** Streaming-safe Compose Markdown renderer with headings, lists, blockquotes, inline code pills, and syntax-styled fenced code blocks with working Copy buttons, plus collapsible `<think>` reasoning accordions.
- **Smooth Local GGUF Streaming:** Fixed backpressure disconnects via `.conflate()`, migrated loopback streaming to OkHttp SSE with 40 ms coalesced deltas and instant `Call.cancel()`, added inline `<think>...</think>` splitting (`reasoning_format: "deepseek"`, `reasoning_effort: "none"`), bounded log memory, and added a `"loading"` state indicator during `llama-server` startup.
- **v1.1 Backend Parity & Remote Clarity:** Added support for `max_tokens: null` / `-1` (Model Max), `1_048_576` context/token ceiling, KV cache quantization (`f16`/`q8_0`/`q4_0`), `gpu_offload_mode`, pasted API token trimming, and actionable HTTP `403 forbidden_host`/`forbidden_origin` guidance instead of misleading token errors.

### Local Image Generation & VRAM Orchestrator
- **Exclusive GPU Mode (`VRAMOrchestrator`):** Coordinates `llama.cpp` LLM inference and `stable-diffusion.cpp` image generation with verified VRAM release, configurable idle auto-unload, and CUDA OOM prevention.
- **Multi-Component `stable-diffusion.cpp` Models:** Supports single-file checkpoints as well as `FLUX.2-klein`, `FLUX.1`, `Z-Image`, and `SD3` GGUF models with companion `--diffusion-model`, `--llm`, `--t5xxl`, `--clip_l`, and `--vae` paths, automatic 1-level subfolder pairing on scan, and manual component editing in the UI.
- **Persistent Image Model Scan Directories:** Manage scan folders directly from Image Studio and Settings (`GET/POST/DELETE /api/v1/images/directories`) with safe `$HOME`/`data_dir` path validation.

### Responsive Web UI & Chat Workspace
- **Built-in Zero-Framework Web UI (`en-US` & `pl-PL`, `367/367` keys):** Dark/light themes, OmniCore SVG branding, customizable shortcuts, auto chat naming, and mobile drawer/bottom navigation.
- **Redesigned Chat Workspace:** Full-width layout, inline SVG metric pills (`Model`, `tok/s`, `TTFT`, `Tokens`, `CUDA0`/`CPU`), collapsible Custom Instructions drawer, and LM Studio-style collapsible Model, Quantization & Runtime/KV Cache drawer (`f16`/`q8_0`/`q4_0`).
- **Accurate Hybrid/SSM & GGUF KV Cache VRAM Estimator:** Reads native GGUF head/layer/architecture metadata (`lfm2`/`lfm3`, `mamba`, `rwkv`, GQA, `sliding_window`) and native `context_length` (`"Max modelu"` preset) with a `1_048_576` `context_size`/`max_tokens` ceiling.
- **Inline Agent Experience:** Live inline step tracking, tool write approvals, interactive folder-permission request card (`Grant Access & Resume`), and safe server-side Folder Browser (`GET /api/v1/files/browse`).
- **Image Studio Presets:** Gap-free 4×2 desktop / 2×4 mobile resolution presets with dynamic GPU VRAM detection, live step ETA, and responsive Gallery layout.

### Platform Support Note
- **Supported Release Artifacts for `1.1.0`:** Linux `x86_64` AppImage (`OmniCore-1.1.0-x86_64.AppImage`) and Android `arm64-v8a` APK (`OmniCore-1.1.0-android-arm64.apk`).
- **Windows:** Native Windows packaging is not included in `1.1.0` (core POSIX security and lifecycle primitives such as `O_NOFOLLOW`, `dir_fd`, `/proc/self/fd`, `prctl`, and `os.killpg` require a dedicated Win32 portability layer in a future release).
