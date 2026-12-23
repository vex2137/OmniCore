# Changelog

## 1.4.0 — Unreleased audit changes

- Isolate cancellation and recover queue slots when a job stops before startup.
- Preserve partial conversation settings, artifact revisions and continuation links. Track live token estimates separately from usage reported by the engine.
- Match audio jobs to backend modes, expose GPU waiters and reject prompts that exceed the estimated context budget.
- Restore mobile composer space, localize chat controls, reconnect Qt streams and reduce idle transfer polling.

## 1.2.0

- Promoted the canonical distribution version to `1.2.0` and incremented the Android `versionCode` to `14`.

## 1.1.0

### Android Native Client (UI/UX Overhaul, Streaming & v1.1 Parity)
- Overhauled the Jetpack Compose UI with a cohesive obsidian/slate dark & light design system (`OmniTheme`), tabular numerals (`tnum`), top-bar status pill, 2×2 dashboard metrics, sleek Chat header with quick generation parameters bottom sheet, right-aligned user bubbles, native streaming-safe Markdown & syntax-styled code block cards with Copy buttons, Material 3 `Switch` settings rows, human-readable download progress (`MB`/`GB`), and structured hardware telemetry cards.
- Fixed local on-device GGUF streaming stalls and spurious disconnects by switching `OmniRepository.snapshots()` to `.conflate()`, migrating `LocalLlamaEngine` to OkHttp SSE with 40 ms coalesced deltas and instant `Call.cancel()`, adding a streaming `<think>...</think>` tag splitter (`reasoning_format: "deepseek"`, `reasoning_effort: "none"`), bounding server log memory, and surfacing a `"loading"` state while `llama-server` initializes.
- Aligned Android `Parameters` and settings with v1.1 (`max_tokens: null` / `-1` for model maximum, `1_048_576` context/token ceiling, KV cache `f16`/`q8_0`/`q4_0`, `gpu_offload_mode`), surfaced HTTP `403 forbidden_host`/`forbidden_origin` clearly instead of masking them as token errors, trimmed pasted API tokens, and bumped Android `versionCode` to `13`.

### Local Image Generation & VRAM Orchestrator
- Added centralized Exclusive GPU Mode (`VRAMOrchestrator`) coordinating `llama.cpp` LLM inference and `stable-diffusion.cpp` image generation with verified VRAM release, configurable idle auto-unload, and CUDA OOM prevention.
- Added multi-component `stable-diffusion.cpp` model support (`FLUX.2-klein`, `FLUX.1`, `Z-Image`, `SD3` GGUF) with `--diffusion-model`, `--llm`, `--t5xxl`, `--clip_l`, and `--vae` companion paths, 1-level subfolder auto-pairing on scan, and manual component configuration in the UI.
- Added persistent image model scan directory management (`GET/POST/DELETE /api/v1/images/directories`) with safe `$HOME`/`data_dir` path validation and live visibility in the Image Studio and Settings views.

### Responsive Web UI & Chat Workspace
- Added built-in zero-framework Desktop & Mobile Web UI (`backend/src/omnicore/web/`) with full `en-US` and `pl-PL` parity (`367/367` keys), dark/light themes, real OmniCore SVG branding/favicon, customizable keyboard shortcuts, auto chat naming, and mobile drawer/bottom navigation.
- Redesigned the Chat workspace with full-width layout, inline SVG icon metric pills (`Model`, `tok/s`, `TTFT`, `Tokens`, `CUDA0`/`CPU`), collapsible Custom Instructions drawer, and LM Studio-style collapsible Model, Quantization & Runtime/KV Cache drawer (`f16`/`q8_0`/`q4_0`).
- Added accurate hybrid/SSM & GGUF KV cache VRAM estimation (`lfm2`/`lfm3`, `mamba`, `rwkv`, GQA, `sliding_window`), native GGUF `context_length` detection with `"Max modelu"` preset, and raised `context_size` / `max_tokens` ceiling to `1_048_576` with true unlimited `max_tokens: null` / `-1` support.
- Added live inline Agent run tracking, step summaries, tool write approvals, and an interactive inline folder-permission request card (`Grant Access & Resume`) directly inside Chat, plus a safe server-side visual Folder Browser modal (`GET /api/v1/files/browse`).
- Built gap-free 4×2 desktop / 2×4 mobile Image Studio resolution presets with dynamic GPU VRAM detection, live generation step ETA, and responsive Gallery wrapping.

### Provenance, CLI & Validation
- Promoted canonical version to stable `1.1.0` (channel `stable`), re-exported `contracts/`, surfaced safe field-level validation error details without echoing rejected user input values, and added a startup warning in `omnicore` CLI when listening on `0.0.0.0`/`::` with loopback-only `OMNICORE_ALLOWED_HOSTS`.

## 1.0.0

### Android
- Compact assistant message statistics footer (`speed · elapsed · Details`) with accessible expandable full metrics panel supporting EN/PL and light/dark themes.
- Preserved partial assistant output and cancellation metrics cleanly without losing message state on stop.
- Upgraded pinned on-device `llama.cpp` runtime (`c3df4b7e`) with `lfm3` architecture support, Vulkan/Mali-G720 offload diagnostics, structural GGUF v2/v3 validation (`GgufReader`), unified-memory-safe reporting, and clean `OmniCore` release metadata.
- Added optional release keystore signing configuration (`OMNICORE_KEYSTORE_*` environment variables) in Gradle while keeping debug and unsigned APKs clearly distinguished.

### Linux Desktop & Backend
- Fixed Agent mode unnecessarily invoking `list_files` on greetings and general questions (updated conversational-first system prompt and omitted filesystem tools when no folders are granted and no filesystem intent is detected, validated on `LFM3 1.7B` and `Qwen3.5 4B`).
- Fixed premature word-wrapping of short user message bubbles (`SafeMarkdown` now re-measures with polished fonts and viewport-aware ~72% caps across window resizes and drawer toggles).
- Fixed black rectangular background bleed on Settings checkboxes (`Włącz opcjonalną integrację z Ollamą`, `Myślenie (tylko zgodne szablony modeli)`) across all 7 themes and 80–200% UI scales, with custom HiDPI checkmark icons and explicit disabled/focus/hover states.
- Expanded UI scaling support from 80% to 200% with wrapping toolbar/inspector FlowLayout controls and safe topbar compaction.
- Restricted engine VRAM budget estimation (`_available_vram_bytes`) strictly to CUDA devices.
- Updated `1.0.0` version provenance, OpenAPI contracts, and Android `versionCode` (`10` -> `11`).

## 0.1.0-rc.1

- Automatyczne wykrywanie lokalnych silników CUDA, niezależnie od silnika CPU w AppImage.
- Izolacja bibliotek AppImage, potwierdzenie offloadu, Auto fallback, VRAM i diagnostyka.
- Przyrostowa obsługa znaczników myślenia i wieloliniowego SSE; brak pustego sukcesu.
- Nazwa modelu i statystyki przy odpowiedzi, prosty wybór wykonania i zaawansowane opcje.
- Partie starszych dymków w długich rozmowach, bez utraty historii.
- Android: poprawki Alpha.3, wybór wykonania na backendzie i raportowane warstwy GPU.
- Izolowany test sprzętowy wewnątrz AppImage i instrukcja bramki Stable.

Rzeczywiste testy RTX4060, LFM3/Qwen użytkownika i telefonu pozostają do potwierdzenia.
RC APK ma testowy podpis oraz osobny identyfikator; nie zastępuje zainstalowanej Alpha.

## 0.1.0 Alpha.3

Synchronizacja kolejki i rozmów, anulowanie, snapshot modelu/statystyki, natywne
Markdown/dymki/wyszukiwanie Linux oraz systemowy język/reconnect/UX Android.
Szczegóły testów i checkpointów: docs/PROGRESS.md. Alpha.3 pozostała szkicem.

## 0.1.0 Alpha.2 / Alpha.1

Pierwsze publiczne testowe paczki Linux/Android i lokalna inferencja GGUF CPU.
