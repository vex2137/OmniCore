<div align="center">

# 🚀 OmniCore

### Your AI. Your Hardware. Your Control.

**Open-source local AI for Linux, Android and the Web.**

Run AI models on your own hardware, manage conversations, monitor inference performance, and explore local AI without relying on cloud subscriptions.

[![Version](https://img.shields.io/badge/version-1.3.0-blue)](https://github.com/vex2137/OmniCore/releases/tag/v1.3.0)
[![Release](https://img.shields.io/badge/release-stable-brightgreen)](https://github.com/vex2137/OmniCore/releases)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Linux](https://img.shields.io/badge/Linux-x86__64-orange?logo=linux)](https://github.com/vex2137/OmniCore/releases)
[![Android](https://img.shields.io/badge/Android-ARM64-green?logo=android)](https://github.com/vex2137/OmniCore/releases)

**[Download](https://github.com/vex2137/OmniCore/releases/latest) · [Features](#-features) · [Installation](#-installation) · [Documentation](#-documentation)**

</div>

---

## 🌟 What is OmniCore?

**OmniCore** is a free and open-source application for running and interacting with AI models locally.

Built with a focus on performance, privacy, and usability, OmniCore provides a unified environment for local AI inference on desktop and mobile devices.

Instead of relying on remote AI services, supported models can run directly on your own hardware.

### Why OmniCore?

- 🧠 **Local AI** — Run compatible GGUF language models.
- 🔒 **Privacy** — Keep local inference on your own device.
- ⚡ **Performance** — Take advantage of supported GPU acceleration.
- 🤖 **AI Agent** — Use tools and advanced workflows on Linux.
- 🎨 **Modern UI** — Responsive interface with customizable themes.
- 📊 **Statistics** — Monitor generation speed, latency, and token usage.
- 🌍 **Multilingual** — Polish and English interface support.
- 💻 **Cross-platform** — Use the Linux desktop, the Android app or the responsive Web UI.
- ❤️ **Open source** — Licensed under MIT.

---

## 📥 Download

### Latest Stable Release · v1.3.0

| Platform | Architecture | Download |
|---|---|---|
| 🐧 Linux backend + Web UI | Python 3.12+ | [Wheel](https://github.com/vex2137/OmniCore/releases/download/v1.3.0/omnicore-1.3.0-py3-none-any.whl) · [Source archive](https://github.com/vex2137/OmniCore/releases/download/v1.3.0/omnicore-1.3.0.tar.gz) |
| 🤖 Android | ARM64 | [Download APK](https://github.com/vex2137/OmniCore/releases/download/v1.3.0/OmniCore-1.3.0-android-arm64.apk) |

**[Release notes and SHA-256 files](https://github.com/vex2137/OmniCore/releases/tag/v1.3.0)** · [All releases](https://github.com/vex2137/OmniCore/releases)

The public 1.3.0 release includes the browser interface in the backend. For Qt desktop, use the Python desktop extra below. This release has no AppImage.

> **Development · 1.4.0** — The [v1.4.0 source](https://github.com/vex2137/OmniCore/tree/v1.4.0) on the main development line adds artifact handling and expands Strata inference profiles. Context limits depend on the profile and available memory. Android versionCode is 16 in development and 15 in the public APK.

---

## ✨ Features

### 🧠 Local AI Inference

Run compatible GGUF language models locally using llama.cpp.

- Support for LFM3 and Qwen model families.
- Real-time token streaming.
- Configurable generation settings.
- Adjustable context length.
- Model import and management.
- CPU inference and supported GPU offloading.
- Conversation history and regeneration.

Model compatibility depends on the selected model architecture and the bundled inference engine.

### ⚡ Hardware Acceleration

OmniCore supports hardware-accelerated inference on compatible devices.

**Linux**
- NVIDIA CUDA support through compatible local llama.cpp engines.
- CPU inference fallback.
- GPU offloading information.
- Inference performance monitoring.

**Android**
- Vulkan acceleration on supported GPUs.
- CPU fallback when Vulkan is unavailable.
- GPU capability detection.
- GPU offloading diagnostics.

Actual performance depends on your hardware, drivers, model size, and configuration.

### 🤖 AI Agent — Linux

OmniCore includes an Agent mode for more advanced interactions.

- Switch between Chat and Agent modes.
- Execute supported tools when necessary.
- Perform multi-step tasks.
- Control filesystem access through permissions.
- Inspect agent activity.
- Ask ordinary questions without unnecessary tool calls.

Tool availability depends on the installed configuration.

### 🌐 Web UI
Open the same backend from a desktop or mobile browser. Switch between Polish and English, inspect the VRAM estimate, tune the context and KV cache, and follow agent steps as they run.

### 🎨 Images & 🎬 Video
- Generate images with a compatible `stable-diffusion.cpp` installation. Select model folders and supply the components required by FLUX.1, FLUX.2-klein or Z-Image.
- Use Exclusive GPU Mode to free memory between text and image jobs.
- Configure a compatible video runner to submit and monitor video jobs. The API alone cannot render a clip.

### 🎧 Audio Generation Studio
Create speech, sound effects or ambient music in the Web UI. Choose a local runner such as Piper or MusicGen, or configure an external HTTP endpoint in Settings. External jobs send input to that endpoint.

Track progress over SSE, cancel jobs and review the waveform and history. FFmpeg enables MP3, OGG and FLAC conversion with WAV fallback. The [API contract](contracts/openapi.json) describes the backend routes.

### 💬 Conversations

- Real-time response streaming.
- Conversation history.
- Response regeneration.
- Message copying.
- Generation cancellation.
- Model selection.
- Context and inference statistics.

### 📊 Performance Statistics

Monitor your local AI inference.

Available metrics may include:

- Tokens per second.
- Input and output tokens.
- Time to first token (TTFT).
- Total generation time.
- Context usage.
- GPU offloading information.
- CPU/GPU execution details.

Android includes compact response statistics with expandable details.

### 🎨 Customizable Interface

- Modern desktop and mobile interfaces.
- Multiple desktop themes.
- Responsive layouts.
- Adjustable desktop interface scaling.
- Polish and English localization.
- Model management and settings.

---

## 🖼️ Screenshots

### Linux Desktop

![OmniCore Linux Desktop](docs/images/linux-desktop.png)

### Android

![OmniCore Android](docs/images/android-chat.png)

> Historical screenshots from the RC era. The current controls and layout may differ.

---

## 🛠️ Installation

### 🐧 Linux

Use Python 3.12+ and `uv` on Linux x86_64. Download the [wheel checksum](https://github.com/vex2137/OmniCore/releases/download/v1.3.0/omnicore-1.3.0-py3-none-any.whl.sha256) and wheel into a new directory. Run the following commands there. Stop if checksum verification fails.

```bash
sha256sum -c omnicore-1.3.0-py3-none-any.whl.sha256
uv venv --python 3.12
uv pip install ./omnicore-1.3.0-py3-none-any.whl
.venv/bin/omnicore
```

Open [the Web UI](http://127.0.0.1:8000/) on the same machine. Stop the server with Ctrl+C. For the Qt client, install the desktop dependencies in the same environment.

```bash
uv pip install './omnicore-1.3.0-py3-none-any.whl[desktop]'
.venv/bin/omnicore-desktop
```

For GGUF inference, install a compatible [llama-server](docs/ENGINES.md) on your PATH or set `OMNICORE_LLAMA_SERVER` to its absolute path. Set `OMNICORE_MODEL_ROOTS` to your model directories, separated by colons. Restart OmniCore and select a model. CUDA requires a compatible engine and driver.

### 🤖 Android

**Requirements**
- Android 8.0 or newer (API 26+).
- ARM64 device.
- Sufficient storage and memory for your selected models.
- Compatible Vulkan GPU and drivers for optional Vulkan acceleration.

**Steps**

1. Download the official release APK.
2. Open the APK on your Android device.
3. Allow installation from the selected source if prompted.
4. Install and launch OmniCore.
5. Import a compatible GGUF model.

> Back up your data before upgrading. An existing installation must have a compatible application ID and signing certificate for an in-place update.

---

## 🧩 Supported Technologies

| Component | Technology |
|---|---|
| Linux desktop | Python, PySide6 / Qt6 |
| Android | Kotlin, Jetpack Compose |
| AI inference | llama.cpp |
| Model format | GGUF |
| Linux GPU acceleration | NVIDIA CUDA |
| Android GPU acceleration | Vulkan |
| Backend | FastAPI |
| Database | SQLite |
| API | REST / WebSocket |

---

## 🔒 Privacy

OmniCore is designed around local AI execution.

Running a local model does not require sending your prompts to an external AI provider.

Some optional features, such as online tools, model downloads, or external integrations, may require network access.

Always review permissions before granting an AI agent access to local files.

---

## 👨‍💻 Development

OmniCore is open source and welcomes contributions.

### Clone the Repository

```bash
git clone https://github.com/vex2137/OmniCore.git
cd OmniCore
```

### Linux Development

The backend uses Python 3.12+ and `uv`.

```bash
uv sync --frozen --extra desktop
uv run --frozen --extra desktop omnicore-desktop
```

### Run Tests

```bash
uv sync --frozen --extra desktop --group gui-test --group packaging
uv run --frozen --extra desktop --group gui-test --group packaging pytest
```

Android development requires a compatible Android SDK, JDK, Gradle environment, and native inference libraries.

See the documentation for additional build instructions.

---

## 🇵🇱 Backend i API po polsku

**Wydanie publiczne 1.3.0** obejmuje backend z interfejsem Web i aplikację Android ARM64. W przeglądarce można prowadzić czat, zarządzać modelami, generować obrazy i korzystać z Audio Generation Studio. **Rozwojowa wersja 1.4.0** dodaje obsługę artefaktów i rozszerza profile Strata. Poniższe polecenia dotyczą kodu źródłowego z wybranej gałęzi.

<details>
<summary>Uruchomienie, konfiguracja dostępu, REST, WebSocket i testy</summary>

### Uruchomienie backendu na Linux

Wymagania: Python 3.12+ i uv.
Nie potrzeba GPU, Ollama, ComfyUI ani żadnych wag. Polecenia z katalogu repozytorium:

```sh
uv sync --frozen
uv run --frozen omnicore
```

Backend nasłuchuje domyślnie na `127.0.0.1:8000`. Baza znajduje się w
`$XDG_DATA_HOME/omnicore` lub `~/.local/share/omnicore`; ustawienia utrzymują się
po restarcie. Zatrzymanie: Ctrl+C. Alternatywny katalog/port:

```sh
uv run --frozen omnicore --data-dir .local-data --port 8001
```

Sprawdzenie gotowości: `curl --fail http://127.0.0.1:8000/api/v1/health`.
Odpowiedź `status=ok` potwierdza odczyt tabeli ustawień i wersji schematu bazy.
Nie potwierdza dostępności silników AI.

### API backendu

| Operacja | Działanie |
| --- | --- |
| `GET /api/v1/health` | Stan backendu i wersja schematu SQLite |
| `GET /api/v1/settings` | Odczyt preferencji |
| `PUT /api/v1/settings` | Zastąpienie preferencji i zdarzenie dla podłączonych klientów |
| `GET /api/v1/locales` | Lista `en-US`, `pl-PL` |
| `GET /api/v1/locales/{locale}` | Katalog tekstów interfejsu i błędów |
| `GET /api/v1/backends` | Wykryte silniki i dostępne usługi |
| `GET /openapi.json` | Kontrakt REST, bez zewnętrznego CDN |
| `WS /api/v1/events` | `hello`, `settings.updated`, `pong`, `error` |

```sh
curl --fail -X PUT http://127.0.0.1:8000/api/v1/settings \
  -H 'Content-Type: application/json' \
  -d '{"schema_version":1,"locale":"pl-PL","theme":"dark","mode":"advanced"}'
```

PUT zastępuje całe ustawienia; pominięte pola przyjmują wartości domyślne.
Motywy: `system/light/dark`; tryby: `simple/advanced`. Preferencje są zapisywane w bazie.

Klient WS otrzymuje aktualne ustawienia w `hello`. Może wysłać `{"type":"ping"}`
i otrzyma `pong`; zapis przez REST rozsyła `settings.updated`. Zdarzenia zawierają
`schema_version: 1`. Wolne połączenia mają bufor 32 zdarzeń; pełne snapshoty
ustawień zastępują najstarsze wpisy, więc klient powinien przyjmować ostatni stan.
Ponowne połączenie odtwarza stan przez `hello`, bez dziennika historii zdarzeń.

Błędy mają format `{"error":{"code":"...","message":"..."}}`.
`Accept-Language` wybiera PL/EN dla błędów niezależnie od zapisanej preferencji
interfejsu. Nieobsługiwany język nagłówka przechodzi na en-US; nieobsługiwane
`locale` w ustawieniach jest odrzucane.

### Konfiguracja i dostęp zdalny

| Zmienna | Domyślna wartość / znaczenie |
| --- | --- |
| `OMNICORE_DATA_DIR` | Katalog bazy; domyślnie ścieżka XDG opisana wyżej |
| `OMNICORE_HOST` | `127.0.0.1` |
| `OMNICORE_PORT` | `8000` |
| `OMNICORE_ALLOW_REMOTE` | Dostęp spoza loopback wyłączony; włączenie: `1` |
| `OMNICORE_API_TOKEN` | Brak; wymagany po włączeniu dostępu zdalnego |
| `OMNICORE_ALLOWED_ORIGINS` | Pusta lista; jawne origins rozdzielone przecinkami |
| `OMNICORE_ALLOWED_HOSTS` | `127.0.0.1,localhost,::1`; jawne nazwy lub IP backendu |

Zdalne bindowanie wymaga `OMNICORE_ALLOW_REMOTE=1` i losowego tokenu co najmniej
32 znaków ASCII (litery/cyfry, np. `secrets.token_hex(32)`). Wartość podawaj przez
bezpieczne ustawienia procesu; nie zapisuj w repozytorium, bazie, URL ani historii
poleceń. Jeśli token jest ustawiony, także lokalne żądania do chronionego API wymagają
`Authorization: Bearer <token>`. Token nie trafia do odpowiedzi ani `repr` konfiguracji.

WebSocket akceptuje nagłówek Authorization, a dla przeglądarki protokoły
`omnicore.v1` oraz `bearer.<token>`; negocjuje wyłącznie `omnicore.v1`.
Origin przeglądarki musi być jawnie dozwolony. Domyślnie dozwolony jest też własny
origin skonfigurowanego adresu loopback i portu. CORS nie jest uwierzytelnianiem.
Przed połączeniem przez niezaufaną sieć skonfiguruj TLS w zaufanym reverse proxy;
serwer sam nie kończy TLS. Nie wystawiaj niezabezpieczonego HTTP z tokenem w Internecie.
Kontrola nagłówka Host chroni przed DNS rebinding. Przy bindzie `0.0.0.0` lub `::`
dodaj adres/nazwę używaną przez klientów do `OMNICORE_ALLOWED_HOSTS`. Konkretna
nazwa lub IP ustawione jako host nasłuchu są dopuszczane automatycznie.

Nie uruchamiaj wielu
workerów: ustawienia zdarzeń są rozsyłane w obrębie jednego procesu.
Nie edytuj SQLite ręcznie podczas działania; wykonuj kopię bazy przed migracjami.
Nowszy nieobsługiwany schemat bazy jest odrzucany bez automatycznego downgrade.

### Walidacja i rozwój

```sh
uv sync --frozen
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen python scripts/export_contracts.py --check
uv run --frozen pytest
uv run --frozen python scripts/smoke.py
uv build
```

Smoke test uruchamia prawdziwy proces CLI na wolnym porcie loopback,
sprawdza HTTP, WS, katalog PL, zapis ustawień, restart i zachowanie danych.
Używa tymczasowego katalogu i zatrzymuje wyłącznie własny proces.

Po zmianie schematów lub tłumaczeń uruchom
`uv run --frozen python scripts/export_contracts.py`, przejrzyj diff i zapisz
snapshoty z kodem. Katalogi źródłowe są w `backend/src/omnicore/locales`,
kopie dla klientów w `contracts/locales`. Protokół WS ma osobne schematy JSON,
ponieważ OpenAPI opisuje tylko HTTP.

</details>

---

## 📚 Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Linux Desktop](docs/LINUX_DESKTOP.md)
- [Android](docs/ANDROID.md)
- [AppImage packaging and earlier releases](docs/APPIMAGE.md)
- [CUDA Configuration](docs/CUDA.md)
- [AI Engines](docs/ENGINES.md)
- [Roadmap](docs/ROADMAP.md)
- [Changelog](CHANGELOG.md)
- [Release notes — 1.3.0](https://github.com/vex2137/OmniCore/releases/tag/v1.3.0)
- [Project progress](docs/PROGRESS.md) · [Contributor instructions](AGENTS.md)

---

## 🗺️ Roadmap

OmniCore will continue evolving beyond its first stable release.

Areas of future development include:

- Expanded model compatibility.
- Improved inference performance.
- More advanced agent capabilities.
- Additional hardware acceleration improvements.
- Expanded AI functionality.
- Further desktop and Android improvements.
- Wider support for image, video and audio engines.

Features listed here are planned directions, not commitments or existing functionality.

---

## 🤝 Contributing

Contributions, bug reports, and suggestions are welcome.

If you discover a problem or have an idea for improvement, open an issue in the repository.

**[Report an Issue](https://github.com/vex2137/OmniCore/issues)**

Please avoid including personal information, API keys, or private model data in bug reports.

---

## 📄 License

OmniCore is released under the **MIT License**.

See [LICENSE](LICENSE) for details.

Third-party dependencies and model files may have their own licenses.

---

<div align="center">

### 🚀 OmniCore 1.3.0

**Local AI. Open Source. Built for Your Hardware.**

[⬇️ Download OmniCore](https://github.com/vex2137/OmniCore/releases/latest)

Made with ❤️ by [vex2137](https://github.com/vex2137)

</div>
