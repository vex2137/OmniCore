"""Comprehensive unit & integration tests for the OmniCore Audio Generation subsystem."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import shutil
import stat
import struct
import sys
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from omnicore.app import create_app
from omnicore.audio.backends import (
    AudioGenerationContext,
    ExternalHttpAudioBackend,
    LocalSubprocessAudioBackend,
    is_valid_audio_cli_help,
    parse_audio_progress,
    validate_command_template,
    validate_external_audio_url,
)
from omnicore.audio.postprocess import AudioPostProcessor, detect_audio_format, probe_wav_stdlib
from omnicore.audio.store import AudioStore
from omnicore.audio.types import (
    AUDIO_PRESETS,
    AUDIO_TERMINAL,
    AudioError,
    AudioJobRecord,
    AudioParameters,
)
from omnicore.config import RuntimeConfig
from omnicore.database import Database
from omnicore.events import EventHub
from omnicore.vram import VRAMOrchestrator


def make_wav_bytes(
    *,
    duration_seconds: float = 0.25,
    sample_rate: int = 16000,
    channels: int = 1,
    freq_hz: float = 440.0,
) -> bytes:
    """Synthesize a valid PCM16 WAV buffer purely in stdlib (no GPU/FFmpeg needed)."""
    num_frames = max(1, int(duration_seconds * sample_rate))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        samples = bytearray()
        for i in range(num_frames):
            val = int(12000 * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)))
            packed = struct.pack("<h", val)
            samples.extend(packed * channels)
        wf.writeframes(bytes(samples))
    return buf.getvalue()


def make_fake_audio_cli(
    tmp_path: Path,
    *,
    name: str = "fake-audio-cli",
    mode: str = "ok",
    sleep_seconds: float = 0.0,
    piper_stdin: bool = False,
) -> Path:
    """Create an executable Python fake audio runner script for deterministic subprocess tests."""
    script = tmp_path / name
    wav_b64 = base64.b64encode(make_wav_bytes(duration_seconds=0.3, sample_rate=22050)).decode()
    help_flags = "--output_file --length_scale" if piper_stdin else "--mode --prompt --output"
    body = f"""#!{sys.executable}
import base64, json, pathlib, sys, time

args = sys.argv[1:]
if "--help" in args:
    print("fake-audio-cli version: 1.0.0 {help_flags}")
    sys.exit(0)

stdin_text = sys.stdin.read().strip() if {piper_stdin!r} else ""
out_path = None
for i, tok in enumerate(args):
    if tok in ("--output", "--output_file", "-o") and i + 1 < len(args):
        out_path = pathlib.Path(args[i + 1])

if {mode!r} == "oom":
    print("CUDA out of memory while allocating audio tensor", flush=True)
    sys.exit(1)
if {mode!r} == "fail":
    print("synthetic runner failure", file=sys.stderr, flush=True)
    sys.exit(2)
if {mode!r} == "empty":
    if out_path:
        out_path.write_bytes(b"")
    sys.exit(0)

print("Step 1/4 25%", flush=True)
if {sleep_seconds!r} > 0:
    time.sleep({sleep_seconds!r})
print("Step 3/4 75%", flush=True)
if {sleep_seconds!r} > 0:
    time.sleep({sleep_seconds!r})

if out_path is None:
    out_path = pathlib.Path.cwd() / "output.wav"
out_path.parent.mkdir(parents=True, exist_ok=True)
out_path.write_bytes(base64.b64decode({wav_b64!r}))
(out_path.parent / "invocation.json").write_text(json.dumps({{"args": args, "stdin": stdin_text}}))
print("100% done", flush=True)
"""
    script.write_text(body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


def wait_audio_job(client: TestClient, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/audio/jobs/{job_id}")
        assert resp.status_code == 200
        last = resp.json()
        if last["state"] in AUDIO_TERMINAL:
            return last
        time.sleep(0.03)
    raise AssertionError(f"Audio job {job_id} did not reach terminal state: {last}")


# ---------------------------------------------------------------------------
# 1. Schema, Config, Template & SSRF URL Validation
# ---------------------------------------------------------------------------


def test_audio_parameters_and_config_validation(tmp_path):
    # Accepts prompt or text alias and normalizes both
    p_tts = AudioParameters(mode="tts", text="  Hello OmniCore  ", voice="nova", speed=1.25)
    assert p_tts.prompt == "Hello OmniCore"
    assert p_tts.text == "Hello OmniCore"

    p_music = AudioParameters(
        mode="music",
        prompt="Warm synth pad",
        duration_seconds=12.0,
        bpm=96,
        style_tags="  ambient, lo-fi  ",
        output_format="flac",
    )
    assert p_music.style_tags == "ambient, lo-fi"
    assert len(AUDIO_PRESETS) >= 6

    with pytest.raises(ValidationError):
        AudioParameters(mode="tts", prompt="   ")
    with pytest.raises(ValidationError):
        AudioParameters(mode="tts", prompt="hi", output_format="exe")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        AudioParameters(mode="tts", prompt="hi", voice="../etc/passwd")
    with pytest.raises(ValidationError):
        AudioParameters(mode="sfx", prompt="boom", duration_seconds=999.0)

    # RuntimeConfig validation
    with pytest.raises(ValueError, match="Audio runner"):
        RuntimeConfig(data_dir=tmp_path, audio_runner="unknown")
    with pytest.raises(ValueError, match="Audio external URL"):
        RuntimeConfig(data_dir=tmp_path, audio_external_url="https://user:pass@api.example.com")
    with pytest.raises(ValueError, match="Audio external URL"):
        RuntimeConfig(data_dir=tmp_path, audio_external_url="file:///etc/passwd")
    cfg = RuntimeConfig(data_dir=tmp_path, audio_external_api_key="supersecretapikey123")
    assert "supersecretapikey123" not in repr(cfg)


def test_command_template_validation():
    tokens = validate_command_template(
        "/usr/bin/my-tts --text {prompt} --out {output} --seed {seed}"
    )
    assert tokens == [
        "/usr/bin/my-tts",
        "--text",
        "{prompt}",
        "--out",
        "{output}",
        "--seed",
        "{seed}",
    ]

    for dangerous in (
        "/usr/bin/tts {prompt}; rm -rf /",
        "/usr/bin/tts {prompt} | cat",
        "/usr/bin/tts $(whoami) {output}",
        "/usr/bin/tts `id` {output}",
        "/usr/bin/tts {prompt} > /tmp/pwn",
        "/usr/bin/tts {unknown_field}",
        "/usr/bin/tts {prompt!r}",
        "   ",
    ):
        with pytest.raises(AudioError):
            validate_command_template(dangerous)


def test_external_audio_url_ssrf_guard():
    # Allowed: public HTTPS and loopback local TTS server
    assert validate_external_audio_url("https://api.openai.com/v1/") == "https://api.openai.com/v1"
    assert validate_external_audio_url("http://127.0.0.1:8880/v1") == "http://127.0.0.1:8880/v1"
    assert validate_external_audio_url("http://localhost:8880") == "http://localhost:8880"

    # Blocked: non-HTTP, creds, cloud metadata, link-local, unspecified, private LAN by default
    for blocked in (
        "file:///etc/passwd",
        "ftp://example.com/audio",
        "https://user:secret@api.example.com",
        "https://api.example.com?token=1",
        "http://169.254.169.254/latest/meta-data",
        "http://metadata.google.internal/computeMetadata/v1",
        "http://0.0.0.0:8000",
        "http://10.0.0.5:8000",
        "http://192.168.1.50:8000",
    ):
        with pytest.raises(AudioError) as exc_info:
            validate_external_audio_url(blocked)
        assert exc_info.value.code == "audio_invalid_endpoint"

    # Private LAN allowed only when explicitly opted in; cloud metadata remains blocked
    assert (
        validate_external_audio_url("http://192.168.1.50:8000", allow_private_network=True)
        == "http://192.168.1.50:8000"
    )
    with pytest.raises(AudioError):
        validate_external_audio_url("http://169.254.169.254", allow_private_network=True)


def test_progress_line_parser():
    assert parse_audio_progress("Step 2/4") == pytest.approx(0.5)
    assert parse_audio_progress("Rendering 75%") == pytest.approx(0.75)
    assert parse_audio_progress("\x1b[32m3/10 [00:01]\x1b[0m") == pytest.approx(0.3)
    assert parse_audio_progress("no progress here") is None


# ---------------------------------------------------------------------------
# 2. Local Subprocess End-to-End (TTS, SFX, Music, Piper stdin, Template, Errors)
# ---------------------------------------------------------------------------


def test_local_subprocess_tts_sfx_music_lifecycle_range_and_cleanup(tmp_path):
    cli = make_fake_audio_cli(tmp_path, name="fake-audio-cli")
    cfg = RuntimeConfig(
        data_dir=tmp_path / "data",
        audio_cli=cli,
        audio_runner="generic",
        ffmpeg_bin=Path(
            "/nonexistent/ffmpeg"
        ),  # Force graceful WAV fallback for deterministic test
        ollama_enabled=False,
    )
    app = create_app(cfg)
    with TestClient(app, base_url="http://localhost") as client:
        caps = client.get("/api/v1/audio/capabilities")
        assert caps.status_code == 200
        caps_data = caps.json()
        assert caps_data["default_backend"] == "local-subprocess"
        assert caps_data["ffmpeg_available"] is False
        assert any(b["id"] == "local-subprocess" and b["available"] for b in caps_data["backends"])

        # 1. TTS job
        r_tts = client.post(
            "/api/v1/audio/jobs",
            json={
                "mode": "tts",
                "text": "Welcome to OmniCore Audio Studio.",
                "voice": "nova",
                "speed": 1.15,
                "language": "en",
                "output_format": "wav",
                "device": "cpu",
            },
        )
        assert r_tts.status_code == 202
        job_tts = wait_audio_job(client, r_tts.json()["id"])
        assert job_tts["state"] == "completed"
        assert job_tts["phase"] == "completed"
        assert job_tts["progress"] == 1.0
        assert job_tts["output_format"] == "wav"
        assert job_tts["mime_type"] == "audio/wav"
        assert job_tts["sample_rate"] == 22050
        assert job_tts["channels"] == 1
        assert job_tts["duration_seconds"] is not None and job_tts["duration_seconds"] > 0.2
        assert job_tts["file_size_bytes"] > 44
        assert job_tts["audio_url"] == f"/api/v1/audio/jobs/{job_tts['id']}/file"

        # Work dir cleaned up and sidecar written atomically
        work_dir = app.state.audio.generations.work_root / job_tts["id"]
        assert not work_dir.exists()
        sidecar = app.state.audio.media_dir / f"{job_tts['id']}.json"
        assert sidecar.is_file()
        assert json.loads(sidecar.read_text())["id"] == job_tts["id"]

        # Full file download & HTTP Range 206 streaming
        full = client.get(job_tts["audio_url"])
        assert full.status_code == 200
        assert full.headers["content-type"].startswith("audio/wav")
        assert full.headers.get("accept-ranges") == "bytes"
        assert full.content[:4] == b"RIFF"

        partial = client.get(job_tts["audio_url"], headers={"Range": "bytes=0-15"})
        assert partial.status_code == 206
        assert len(partial.content) == 16
        assert partial.content == full.content[:16]
        assert partial.headers["content-range"].startswith("bytes 0-15/")

        dl = client.get(f"{job_tts['audio_url']}?download=true")
        assert dl.status_code == 200
        assert "attachment;" in dl.headers["content-disposition"]

        # 2. SFX job requesting mp3 while FFmpeg is absent -> graceful WAV fallback
        r_sfx = client.post(
            "/api/v1/audio/jobs",
            json={
                "mode": "sfx",
                "prompt": "Heavy rain hitting a cabin window",
                "negative_prompt": "voices, music",
                "duration_seconds": 3.0,
                "seed": 1234,
                "output_format": "mp3",
                "device": "cpu",
            },
        )
        assert r_sfx.status_code == 202
        job_sfx = wait_audio_job(client, r_sfx.json()["id"])
        assert job_sfx["state"] == "completed"
        assert job_sfx["output_format"] == "wav"
        assert job_sfx["postprocess_fallback"] is True
        assert job_sfx["resolved_seed"] == 1234

        # 3. Music job using preset_id
        r_music = client.post(
            "/api/v1/audio/jobs",
            json={
                "mode": "music",
                "prompt": "Dreamy analog arpeggio",
                "preset_id": "music_cpu_offload",
                "bpm": 108,
                "style_tags": "synthwave, warm",
            },
        )
        assert r_music.status_code == 202
        job_music = wait_audio_job(client, r_music.json()["id"])
        assert job_music["state"] == "completed"
        assert job_music["mode"] == "music"
        assert job_music["parameters"]["bpm"] == 108

        # List & filter jobs
        all_jobs = client.get("/api/v1/audio/jobs").json()
        assert len(all_jobs) == 3
        sfx_only = client.get("/api/v1/audio/jobs", params={"mode": "sfx"}).json()
        assert [j["id"] for j in sfx_only] == [job_sfx["id"]]
        searched = client.get("/api/v1/audio/jobs", params={"query": "arpeggio"}).json()
        assert [j["id"] for j in searched] == [job_music["id"]]

        # Delete removes DB row, audio file, and sidecar
        audio_file = app.state.audio.media_dir / job_sfx["output_filename"]
        sfx_sidecar = app.state.audio.media_dir / f"{job_sfx['id']}.json"
        assert audio_file.is_file() and sfx_sidecar.is_file()
        del_resp = client.delete(f"/api/v1/audio/jobs/{job_sfx['id']}")
        assert del_resp.status_code == 200
        assert not audio_file.exists() and not sfx_sidecar.exists()
        assert client.get(f"/api/v1/audio/jobs/{job_sfx['id']}").status_code == 404


def test_local_piper_stdin_and_custom_command_template(tmp_path):
    piper_cli = make_fake_audio_cli(tmp_path, name="piper", piper_stdin=True)
    cfg = RuntimeConfig(
        data_dir=tmp_path / "data_piper",
        audio_cli=piper_cli,
        audio_runner="auto",
        ffmpeg_bin=Path("/nonexistent/ffmpeg"),
        ollama_enabled=False,
    )
    app = create_app(cfg)
    with TestClient(app, base_url="http://localhost") as client:
        caps = client.get("/api/v1/audio/capabilities").json()
        local_status = next(b for b in caps["backends"] if b["id"] == "local-subprocess")
        assert local_status["runner"] == "piper"
        assert local_status["uses_local_gpu"] is False

        resp = client.post("/api/v1/audio/jobs", json={"mode": "tts", "prompt": "Cześć OmniCore"})
        assert resp.status_code == 202
        done = wait_audio_job(client, resp.json()["id"])
        assert done["state"] == "completed"
        assert done["execution_device"] == "cpu"

    # Custom template runner
    tpl_cli = make_fake_audio_cli(tmp_path, name="custom-synth")
    cfg2 = RuntimeConfig(
        data_dir=tmp_path / "data_tpl",
        audio_command_template=f"{tpl_cli} --mode {{mode}} --prompt {{prompt}} --output {{output}}",
        ffmpeg_bin=Path("/nonexistent/ffmpeg"),
        ollama_enabled=False,
    )
    app2 = create_app(cfg2)
    with TestClient(app2, base_url="http://localhost") as client2:
        resp2 = client2.post(
            "/api/v1/audio/jobs",
            json={"mode": "sfx", "prompt": "Laser zap", "device": "cpu"},
        )
        assert resp2.status_code == 202
        done2 = wait_audio_job(client2, resp2.json()["id"])
        assert done2["state"] == "completed"


def test_local_subprocess_failures_oom_and_cancellation(tmp_path):
    # OOM failure
    oom_cli = make_fake_audio_cli(tmp_path, name="oom-cli", mode="oom")
    cfg_oom = RuntimeConfig(
        data_dir=tmp_path / "d_oom",
        audio_cli=oom_cli,
        audio_runner="generic",
        ffmpeg_bin=Path("/nonexistent/ffmpeg"),
        ollama_enabled=False,
    )
    with TestClient(create_app(cfg_oom), base_url="http://localhost") as client:
        job = client.post(
            "/api/v1/audio/jobs", json={"mode": "sfx", "prompt": "boom", "device": "cpu"}
        ).json()
        res = wait_audio_job(client, job["id"])
        assert res["state"] == "failed"
        assert res["error_code"] == "out_of_memory"
        assert not (client.app.state.audio.generations.work_root / job["id"]).exists()

    # Slow job cancellation
    slow_cli = make_fake_audio_cli(tmp_path, name="slow-cli", sleep_seconds=5.0)
    cfg_slow = RuntimeConfig(
        data_dir=tmp_path / "d_slow",
        audio_cli=slow_cli,
        audio_runner="generic",
        ffmpeg_bin=Path("/nonexistent/ffmpeg"),
        ollama_enabled=False,
    )
    with TestClient(create_app(cfg_slow), base_url="http://localhost") as client:
        job = client.post(
            "/api/v1/audio/jobs", json={"mode": "music", "prompt": "long track", "device": "cpu"}
        ).json()
        time.sleep(0.2)
        cancelled = client.post(f"/api/v1/audio/jobs/{job['id']}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["state"] == "cancelled"
        assert not (client.app.state.audio.generations.work_root / job["id"]).exists()
        assert list(client.app.state.audio.media_dir.glob(f"{job['id']}.*")) == []


# ---------------------------------------------------------------------------
# 3. External HTTP Backend (OpenAI /v1/audio/speech, Generic Async, No VRAM Eviction)
# ---------------------------------------------------------------------------


def test_external_http_openai_speech_never_evicts_local_gpu_vram(tmp_path):
    wav_payload = make_wav_bytes(duration_seconds=0.4, sample_rate=24000)
    seen_requests: list[tuple[str, str, dict, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "tts-1"}]})
        if request.method == "POST" and request.url.path == "/v1/audio/speech":
            seen_requests.append(
                (
                    request.method,
                    str(request.url),
                    dict(request.headers),
                    json.loads(request.content),
                )
            )
            return httpx.Response(200, content=wav_payload, headers={"Content-Type": "audio/wav"})
        return httpx.Response(404)

    cfg = RuntimeConfig(
        data_dir=tmp_path / "data_ext",
        audio_external_url="https://audio.example.com/v1",
        audio_external_api_key="test-key-xyz",
        audio_external_api_style="openai",
        ffmpeg_bin=Path("/nonexistent/ffmpeg"),
        ollama_enabled=False,
    )
    app = create_app(cfg)
    app.state.audio.external_backend._transport = httpx.MockTransport(handler)

    # Track whether local LLM / Image unloaders are EVER called by VRAMOrchestrator
    unloaded = {"text": 0, "image": 0}

    async def fake_text_unload() -> list[int]:
        unloaded["text"] += 1
        return []

    async def fake_image_unload() -> list[int]:
        unloaded["image"] += 1
        return []

    app.state.vram.register_text(fake_text_unload, lambda: "loaded-local-llm.gguf")
    app.state.vram.register_image(fake_image_unload, lambda: "loaded-flux.gguf")
    app.state.vram.owner = "text"
    app.state.vram.active_model = "loaded-local-llm.gguf"

    with TestClient(app, base_url="http://localhost") as client:
        resp = client.post(
            "/api/v1/audio/jobs",
            json={
                "backend_id": "external-http",
                "mode": "tts",
                "text": "External speech keeps local GPU warm.",
                "voice": "shimmer",
                "speed": 1.2,
                "output_format": "wav",
                "device": "cuda",  # Even if device=cuda, external backend MUST NOT touch VRAM
            },
        )
        assert resp.status_code == 202
        done = wait_audio_job(client, resp.json()["id"])
        assert done["state"] == "completed"
        assert done["backend_kind"] == "external"
        assert done["execution_device"] == "external"
        assert done["duration_seconds"] == pytest.approx(0.4, abs=0.05)

        assert len(seen_requests) == 1
        _, url, headers, body = seen_requests[0]
        assert url == "https://audio.example.com/v1/audio/speech"
        assert headers.get("authorization") == "Bearer test-key-xyz"
        assert body["input"] == "External speech keeps local GPU warm."
        assert body["voice"] == "shimmer"
        assert body["speed"] == 1.2

        # Local LLM and Image models were NOT evicted!
        assert unloaded == {"text": 0, "image": 0}
        assert app.state.vram.owner == "text"
        assert app.state.vram.active_model == "loaded-local-llm.gguf"


def test_local_gpu_audio_coordinates_vram_while_cpu_mode_preserves_vram(tmp_path):
    cli = make_fake_audio_cli(tmp_path, name="musicgen")
    cfg = RuntimeConfig(
        data_dir=tmp_path / "data_vram",
        audio_cli=cli,
        audio_runner="musicgen",
        ffmpeg_bin=Path("/nonexistent/ffmpeg"),
        ollama_enabled=False,
    )
    app = create_app(cfg)
    unloaded = {"text": 0}

    async def fake_text_unload() -> list[int]:
        unloaded["text"] += 1
        return []

    text_loaded = {"model": "local-llm.gguf"}
    app.state.vram.register_text(fake_text_unload, lambda: text_loaded["model"])
    app.state.vram.owner = "text"
    app.state.vram.active_model = "local-llm.gguf"

    with TestClient(app, base_url="http://localhost") as client:
        # 1. CPU-only local job leaves local LLM untouched in VRAM
        r_cpu = client.post(
            "/api/v1/audio/jobs",
            json={"mode": "music", "prompt": "CPU ambient", "device": "cpu"},
        )
        assert wait_audio_job(client, r_cpu.json()["id"])["state"] == "completed"
        assert unloaded["text"] == 0
        assert app.state.vram.owner == "text"

        # 2. Local GPU audio job acquires VRAMOrchestrator and unloads text model first
        r_gpu = client.post(
            "/api/v1/audio/jobs",
            json={"mode": "music", "prompt": "GPU ambient", "device": "cuda"},
        )
        assert wait_audio_job(client, r_gpu.json()["id"])["state"] == "completed"
        assert unloaded["text"] == 1


def test_external_http_generic_async_polling_and_redirect_ssrf_block(tmp_path):
    wav_payload = make_wav_bytes(duration_seconds=0.2, sample_rate=16000)
    polls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "version": "2.3"})
        if request.method == "POST" and request.url.path == "/generations":
            return httpx.Response(202, json={"id": "rem-1", "state": "running", "progress": 0.25})
        if request.method == "GET" and request.url.path == "/generations/rem-1":
            polls["count"] += 1
            if polls["count"] == 1:
                return httpx.Response(
                    200, json={"id": "rem-1", "state": "running", "progress": 0.7}
                )
            return httpx.Response(
                200,
                json={
                    "id": "rem-1",
                    "state": "completed",
                    "format": "wav",
                    "audio_url": "/files/rem-1.wav",
                },
            )
        if request.method == "GET" and request.url.path == "/files/rem-1.wav":
            return httpx.Response(200, content=wav_payload, headers={"Content-Type": "audio/wav"})
        return httpx.Response(404)

    backend = ExternalHttpAudioBackend(
        "https://provider.example.com",
        api_key="tok123",
        api_style="generic",
        custom_headers={"X-Custom-Client": "OmniCore"},
        poll_interval=0.05,
        transport=httpx.MockTransport(handler),
    )

    # Cross-origin download URL must be denied
    with pytest.raises(AudioError) as exc_info:
        backend._validate_download_url("https://evil.attacker.example/steal.wav")
    assert exc_info.value.code == "download_redirect_denied"

    cfg = RuntimeConfig(
        data_dir=tmp_path / "data_gen",
        ffmpeg_bin=Path("/nonexistent/ffmpeg"),
        ollama_enabled=False,
    )
    app = create_app(cfg)
    app.state.audio.registry.register(backend, replace=True)
    with TestClient(app, base_url="http://localhost") as client:
        resp = client.post(
            "/api/v1/audio/jobs",
            json={"backend_id": "external-http", "mode": "music", "prompt": "Ambient chords"},
        )
        assert resp.status_code == 202
        done = wait_audio_job(client, resp.json()["id"])
        assert done["state"] == "completed"
        assert polls["count"] == 2
        file_resp = client.get(done["audio_url"])
        assert file_resp.status_code == 200 and file_resp.content == wav_payload


# ---------------------------------------------------------------------------
# 4. Path Traversal, Symlink Rejection, Post-Processing (FFmpeg + Fallback) & SSE
# ---------------------------------------------------------------------------


def test_audio_path_traversal_and_symlink_rejection(tmp_path):
    cli = make_fake_audio_cli(tmp_path, name="safe-cli")
    cfg = RuntimeConfig(
        data_dir=tmp_path / "data_sec",
        audio_cli=cli,
        audio_runner="generic",
        ffmpeg_bin=Path("/nonexistent/ffmpeg"),
        ollama_enabled=False,
    )
    app = create_app(cfg)
    with TestClient(app, base_url="http://localhost") as client:
        resp = client.post(
            "/api/v1/audio/jobs", json={"mode": "tts", "prompt": "Security test", "device": "cpu"}
        )
        done = wait_audio_job(client, resp.json()["id"])
        assert done["state"] == "completed"

        # Tamper stored record with traversal path -> 403 invalid_path
        rec = app.state.audio.store.job(done["id"])
        rec.output_filename = "../../etc/passwd"
        app.state.audio.store.save_job(rec)
        bad = client.get(f"/api/v1/audio/jobs/{done['id']}/file")
        assert bad.status_code == 403
        assert bad.json()["error"]["code"] == "invalid_path"

        # Replace output with symlink inside media_dir -> 403 invalid_path
        outside = tmp_path / "outside.wav"
        outside.write_bytes(make_wav_bytes())
        link = app.state.audio.media_dir / "escape.wav"
        link.symlink_to(outside)
        rec.output_filename = "escape.wav"
        app.state.audio.store.save_job(rec)
        bad_link = client.get(f"/api/v1/audio/jobs/{done['id']}/file")
        assert bad_link.status_code == 403
        assert bad_link.json()["error"]["code"] == "invalid_path"


def test_audio_postprocessor_ffmpeg_transcoding_and_fallback(tmp_path):
    work = tmp_path / "work"
    media = tmp_path / "media"
    work.mkdir()
    src = work / "raw.wav"
    src.write_bytes(make_wav_bytes(duration_seconds=0.35, sample_rate=24000, channels=1))

    assert detect_audio_format(src) == "wav"
    meta = probe_wav_stdlib(src)
    assert meta["sample_rate"] == 24000
    assert meta["channels"] == 1
    assert meta["duration_seconds"] == pytest.approx(0.35, abs=0.02)

    # 1. Fallback without FFmpeg preserves WAV safely
    pp_fallback = AudioPostProcessor(ffmpeg_bin=Path("/nonexistent/ffmpeg"))
    res_fb = asyncio.run(
        pp_fallback.process(
            input_path=src,
            work_dir=work,
            media_dir=media,
            job_id="job-fb",
            requested_format="mp3",
            sample_rate=44100,
            channels=2,
            normalize=True,
        )
    )
    assert res_fb.fallback_used is True
    assert res_fb.output_format == "wav"
    assert res_fb.output_path == media / "job-fb.wav"
    assert res_fb.sample_rate == 24000

    # 2. Real FFmpeg transcode if ffmpeg is available on the machine
    if shutil.which("ffmpeg"):
        pp_real = AudioPostProcessor()
        # Loudness normalization with auto sample_rate must preserve input rate
        # instead of letting ffmpeg loudnorm upsample to 192 kHz.
        res_norm = asyncio.run(
            pp_real.process(
                input_path=src,
                work_dir=work,
                media_dir=media,
                job_id="job-norm-sr",
                requested_format="wav",
                sample_rate=None,
                channels=None,
                normalize=True,
            )
        )
        assert res_norm.fallback_used is False
        assert res_norm.sample_rate == 24000
        for fmt in ("mp3", "ogg", "flac"):
            res = asyncio.run(
                pp_real.process(
                    input_path=src,
                    work_dir=work,
                    media_dir=media,
                    job_id=f"job-{fmt}",
                    requested_format=fmt,  # type: ignore[arg-type]
                    sample_rate=22050,
                    channels=2,
                    normalize=False,
                )
            )
            assert res.fallback_used is False
            assert res.output_format == fmt
            assert res.output_path.is_file() and res.file_size_bytes > 0
            assert detect_audio_format(res.output_path) == fmt


def test_audio_sse_events_job_stream_and_global_ready(tmp_path):
    cli = make_fake_audio_cli(tmp_path, name="sse-cli")
    cfg = RuntimeConfig(
        data_dir=tmp_path / "data_sse",
        audio_cli=cli,
        audio_runner="generic",
        ffmpeg_bin=Path("/nonexistent/ffmpeg"),
        ollama_enabled=False,
    )
    with TestClient(create_app(cfg), base_url="http://localhost") as client:
        # Global stream initial ready snapshot
        global_resp = client.get("/api/v1/audio/events?once=true")
        assert global_resp.status_code == 200
        assert global_resp.headers["content-type"].startswith("text/event-stream")
        first_data = next(
            line[6:] for line in global_resp.text.splitlines() if line.startswith("data: ")
        )
        assert json.loads(first_data)["type"] == "audio.ready"

        # Single-job SSE stream reaches completed snapshot
        job = client.post(
            "/api/v1/audio/jobs",
            json={"mode": "tts", "prompt": "Stream my progress", "device": "cpu"},
        ).json()
        stream_resp = client.get(f"/api/v1/audio/events?job_id={job['id']}")
        assert stream_resp.status_code == 200
        frames = [
            json.loads(line[6:])
            for line in stream_resp.text.splitlines()
            if line.startswith("data: ")
        ]
        assert frames and frames[-1]["id"] == job["id"]
        assert frames[-1]["state"] == "completed"


def test_audio_store_concurrent_writes_and_restart_interruption(tmp_path):
    db = Database(tmp_path / "db")
    db.initialize()
    store = AudioStore(db)
    store.initialize()

    workers = 6
    barrier = threading.Barrier(workers)

    def write_job(idx: int) -> str:
        barrier.wait()
        rec = AudioJobRecord(
            id=f"job-{idx:04d}",
            mode="tts",
            backend_id="local-subprocess",
            backend_kind="local",
            state="running",
            phase="generating",
            parameters=AudioParameters(mode="tts", prompt=f"Hello {idx}"),
            created_at=f"2026-12-09T19:00:{idx:02d}+00:00",
            updated_at=f"2026-12-09T19:00:{idx:02d}+00:00",
        )
        store.save_job(rec)
        return rec.id

    with ThreadPoolExecutor(max_workers=workers) as pool:
        ids = [f.result() for f in [pool.submit(write_job, i) for i in range(workers)]]
    assert len(ids) == workers
    assert len(store.jobs()) == workers

    # Restarting manager marks non-terminal jobs as interrupted
    cfg = RuntimeConfig(data_dir=tmp_path / "db", ollama_enabled=False)
    hub = EventHub()
    vram = VRAMOrchestrator(hub)
    from omnicore.audio.api import AudioService

    svc = AudioService(db, cfg, hub, vram)
    svc.initialize()
    for job in store.jobs():
        assert job.state == "interrupted"
        assert job.error_code == "backend_restarted"


def test_minimax_music3_preset_and_external_timeout_wiring(tmp_path):
    presets = {preset.id: preset for preset in AUDIO_PRESETS}
    assert "minimax_music_3" in presets
    mm3 = presets["minimax_music_3"]
    assert mm3.mode == "music"
    assert mm3.vram_tier == "8gb_max"
    assert mm3.output_format == "wav"
    assert mm3.sample_rate == 44100
    assert mm3.channels == 2
    assert mm3.duration_seconds == 15.0
    assert mm3.recommended_offload_to_cpu is True
    assert mm3.recommended_low_vram is True

    # Full-length MiniMax Music 3 tracks up to 300s are accepted by schema & config
    params = AudioParameters(
        mode="music",
        prompt="acoustic pop, warm vocals\n\n[Verse]\nMorning light on the floor",
        duration_seconds=180.0,
        output_format="wav",
        sample_rate=44100,
        channels=2,
    )
    assert params.duration_seconds == 180.0

    # ExternalHttpAudioBackend honors long request_timeout rather than capping read at 60s
    captured_timeouts: list[float | httpx.Timeout] = []
    wav_bytes = make_wav_bytes(duration_seconds=0.25, sample_rate=44100, channels=2)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/audio/generations"
        return httpx.Response(200, content=wav_bytes, headers={"content-type": "audio/wav"})

    backend = ExternalHttpAudioBackend(
        endpoint_url="http://127.0.0.1:8091/v1/audio",
        api_style="generic",
        request_timeout=900.0,
        transport=httpx.MockTransport(handler),
    )
    orig_client = backend._client

    def spy_client(*, timeout: float | httpx.Timeout) -> httpx.AsyncClient:
        captured_timeouts.append(timeout)
        return orig_client(timeout=timeout)

    backend._client = spy_client  # type: ignore[method-assign]
    work = tmp_path / "mm3_work"
    work.mkdir()
    ctx = AudioGenerationContext(
        job_id="mm3-timeout-check",
        parameters=params,
        resolved_seed=42,
    )
    artifact = asyncio.run(backend.generate(ctx, work))
    assert artifact.audio_path.is_file()
    assert len(captured_timeouts) == 1
    recorded = captured_timeouts[0]
    assert isinstance(recorded, httpx.Timeout)
    assert recorded.read == 900.0


def test_piper_gtk_gui_utility_rejected_during_discovery(tmp_path):
    gtk_piper = tmp_path / "piper"
    gtk_piper.write_text(
        "#!/bin/sh\necho 'Usage: piper [OPTION] --help-gtk --help-gapplication --display'\n",
        encoding="utf-8",
    )
    gtk_piper.chmod(0o755)
    assert (
        is_valid_audio_cli_help(gtk_piper, "--help-gtk --help-gapplication", explicit=False)
        is False
    )
    assert (
        is_valid_audio_cli_help(gtk_piper, "piper-tts --output_file FILE --model M", explicit=False)
        is True
    )
    assert is_valid_audio_cli_help(gtk_piper, "generic mouse tool", explicit=False) is False

    backend = LocalSubprocessAudioBackend(gtk_piper, runner="auto")
    status = asyncio.run(backend.probe())
    assert status.available is False
    assert status.error_code == "audio_engine_unavailable"
    assert status.error_detail is not None and "GUI utility" in status.error_detail


def test_audio_external_config_api_persistence_ssrf_and_error_detail(tmp_path, monkeypatch):
    # 1. OMNICORE_AUDIO_HTTP_URL fallback alias is recognized by RuntimeConfig.from_env()
    monkeypatch.delenv("OMNICORE_AUDIO_EXTERNAL_URL", raising=False)
    monkeypatch.setenv("OMNICORE_AUDIO_HTTP_URL", "http://127.0.0.1:8091/v1/audio")
    env_cfg = RuntimeConfig.from_env()
    assert env_cfg.audio_external_url == "http://127.0.0.1:8091/v1/audio"

    # 2. Config API validates SSRF, probes full endpoint URLs (/v1/audio/generations -> /health),
    # persists across restarts, surfaces error_detail on 503 OOM / 500, and supports reset_to_env.
    fail_mode = {"mode": "ok"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path in {"/health", "/v1/audio/health"}:
            return httpx.Response(200, json={"status": "ok", "version": "1.0.0"})
        if request.method == "POST" and request.url.path == "/v1/audio/generations":
            if fail_mode["mode"] == "oom":
                return httpx.Response(
                    503,
                    json={
                        "state": "failed",
                        "error_code": "out_of_memory",
                        "detail": "CUDA OOM 8GB",
                    },
                )
            if fail_mode["mode"] == "err500":
                return httpx.Response(500, json={"detail": "Model weights not cached"})
            return httpx.Response(
                200,
                content=make_wav_bytes(duration_seconds=0.2, sample_rate=44100, channels=2),
                headers={"content-type": "audio/wav"},
            )
        return httpx.Response(404)

    cfg = RuntimeConfig(
        data_dir=tmp_path / "data_ext_cfg",
        audio_external_url="http://127.0.0.1:8091/v1/audio",
        audio_external_api_style="generic",
        ffmpeg_bin=Path("/nonexistent/ffmpeg"),
        ollama_enabled=False,
    )
    app = create_app(cfg)
    app.state.audio.external_backend._transport = httpx.MockTransport(handler)

    with TestClient(app, base_url="http://localhost") as client:
        initial = client.get("/api/v1/audio/config")
        assert initial.status_code == 200
        init_body = initial.json()
        assert init_body["source"] == "env"
        assert init_body["external_url"] == "http://127.0.0.1:8091/v1/audio"
        assert init_body["status"]["available"] is True

        # SSRF blocked on PUT /api/v1/audio/config
        for blocked_url in (
            "file:///etc/passwd",
            "http://169.254.169.254/latest/meta-data",
            "http://192.168.1.50:8091/v1/audio",
        ):
            bad = client.put(
                "/api/v1/audio/config",
                json={"external_url": blocked_url, "api_style": "generic"},
            )
            assert bad.status_code in {403, 422}
            assert bad.json()["error"]["code"] == "audio_invalid_endpoint"

        # Save full /v1/audio/generations URL -> probe falls back to /v1/audio/health & /health
        saved = client.put(
            "/api/v1/audio/config",
            json={
                "external_url": "http://127.0.0.1:8091/v1/audio/generations",
                "api_style": "generic",
                "allow_private_network": False,
            },
        )
        assert saved.status_code == 200
        saved_body = saved.json()
        assert saved_body["source"] == "saved"
        assert saved_body["external_url"] == "http://127.0.0.1:8091/v1/audio/generations"
        assert saved_body["status"]["available"] is True

        # HTTP 503 with out_of_memory preserves error_code + error_detail on AudioJobRecord
        fail_mode["mode"] = "oom"
        r_oom = client.post(
            "/api/v1/audio/jobs",
            json={"backend_id": "external-http", "mode": "music", "prompt": "Synth beat"},
        )
        assert r_oom.status_code == 202
        done_oom = wait_audio_job(client, r_oom.json()["id"])
        assert done_oom["state"] == "failed"
        assert done_oom["error_code"] == "out_of_memory"
        assert "CUDA OOM 8GB" in (done_oom.get("error_detail") or "")

        # HTTP 500 surfaces detail clearly instead of swallowing it
        fail_mode["mode"] = "err500"
        r_500 = client.post(
            "/api/v1/audio/jobs",
            json={"backend_id": "external-http", "mode": "music", "prompt": "Synth beat"},
        )
        assert r_500.status_code == 202
        done_500 = wait_audio_job(client, r_500.json()["id"])
        assert done_500["state"] == "failed"
        assert done_500["error_code"] == "audio_generation_failed"
        assert "Model weights not cached" in (done_500.get("error_detail") or "")

    # Persistence across restart
    app2 = create_app(cfg)
    app2.state.audio.external_backend._transport = httpx.MockTransport(handler)
    with TestClient(app2, base_url="http://localhost") as client2:
        reloaded = client2.get("/api/v1/audio/config").json()
        assert reloaded["source"] == "saved"
        assert reloaded["external_url"] == "http://127.0.0.1:8091/v1/audio/generations"

        # Reset back to env default
        reset = client2.put("/api/v1/audio/config", json={"reset_to_env": True})
        assert reset.status_code == 200
        reset_body = reset.json()
        assert reset_body["source"] == "env"
        assert reset_body["external_url"] == "http://127.0.0.1:8091/v1/audio"


def test_external_http_audio_runner_telemetry_headers_and_phase_detail(tmp_path):
    wav_payload = make_wav_bytes(duration_seconds=0.3, sample_rate=44100, channels=2)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path in {"/health", "/v1/audio/health"}:
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "version": "1.1.0",
                    "active_device": "cuda",
                    "memory_mode": "staged",
                    "gpu_name": "NVIDIA GeForce RTX 4060",
                    "vram_free_gb": 7.1,
                    "process_rss_gb": 1.4,
                    "system_ram_used_pct": 41.2,
                    "weights_cached": True,
                },
            )
        if request.method == "POST" and request.url.path == "/v1/audio/generations":
            return httpx.Response(
                200,
                content=wav_payload,
                headers={
                    "content-type": "audio/wav",
                    "X-MiniMax-Device": "cuda",
                    "X-MiniMax-Memory-Mode": "staged",
                    "X-MiniMax-Peak-Rss-Bytes": str(6 * 1024**3),
                    "X-MiniMax-Peak-Vram-Bytes": str(5 * 1024**3),
                },
            )
        return httpx.Response(404)

    backend = ExternalHttpAudioBackend(
        endpoint_url="http://127.0.0.1:8091/v1/audio",
        api_style="generic",
        transport=httpx.MockTransport(handler),
    )

    status = asyncio.run(backend.probe())
    assert status.available is True
    assert status.active_device == "cuda"
    assert status.memory_mode == "staged"
    assert status.gpu_name == "NVIDIA GeForce RTX 4060"
    assert status.vram_free_gb == pytest.approx(7.1)
    assert status.process_rss_gb == pytest.approx(1.4)
    assert status.system_ram_used_pct == pytest.approx(41.2)
    assert status.weights_cached is True

    cfg = RuntimeConfig(
        data_dir=tmp_path / "data_telemetry",
        ffmpeg_bin=Path("/nonexistent/ffmpeg"),
        ollama_enabled=False,
    )
    app = create_app(cfg)
    app.state.audio.registry.register(backend, replace=True)
    with TestClient(app, base_url="http://localhost") as client:
        caps = client.get("/api/v1/audio/capabilities").json()
        ext = next(b for b in caps["backends"] if b["id"] == "external-http")
        assert ext["active_device"] == "cuda"
        assert ext["memory_mode"] == "staged"
        assert ext["weights_cached"] is True

        resp = client.post(
            "/api/v1/audio/jobs",
            json={
                "backend_id": "external-http",
                "mode": "music",
                "prompt": "synthwave instrumental",
                "device": "cpu",
            },
        )
        assert resp.status_code == 202
        done = wait_audio_job(client, resp.json()["id"])
        assert done["state"] == "completed"
        # Actual runner device from X-MiniMax-Device overrides requested fallback label
        assert done["execution_device"] == "cuda"
        assert done["peak_ram_bytes"] == 6 * 1024**3
        assert done["peak_vram_bytes"] == 5 * 1024**3
        assert "phase_detail" in done


def test_audio_language_auto_detection_and_style_wiring(tmp_path):
    from omnicore.audio.types import detect_text_language

    assert detect_text_language("Cześć, jak się masz dzisiaj? Proszę o muzykę.") == "pl"
    assert detect_text_language("Hello world, this is an English prompt.") == "en"
    assert detect_text_language("Guten Morgen, das ist eine deutsche Nachricht für dich.") == "de"
    assert detect_text_language("Bonjour, merci beaucoup pour votre aide aujourd'hui.") == "fr"
    assert detect_text_language("こんにちは、静かなピアノの曲を作ってください。") == "ja"
    assert detect_text_language("12345 !!!") == "en"

    params_pl = AudioParameters(
        mode="music",
        prompt="Spokojna ballada wieczorna, bardzo ciepły nastrój.",
        style="acoustic guitar, warm soft vocals, intimate reverb",
    )
    assert params_pl.language == "pl"
    assert params_pl.style == "acoustic guitar, warm soft vocals, intimate reverb"
    assert params_pl.style_tags == "acoustic guitar, warm soft vocals, intimate reverb"

    # Explicit language override is still respected
    params_explicit = AudioParameters(
        mode="tts", prompt="Hello world", language="de", style="calm narrator"
    )
    assert params_explicit.language == "de"

    captured_body: dict = {}
    wav_payload = make_wav_bytes(duration_seconds=0.25, sample_rate=44100, channels=2)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/audio/generations":
            captured_body.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, content=wav_payload, headers={"content-type": "audio/wav"})
        return httpx.Response(200, json={"status": "ok"})

    backend = ExternalHttpAudioBackend(
        endpoint_url="http://127.0.0.1:8091/v1/audio",
        api_style="generic",
        transport=httpx.MockTransport(handler),
    )
    work = tmp_path / "style_work"
    work.mkdir()
    ctx = AudioGenerationContext(job_id="style-e2e", parameters=params_pl, resolved_seed=7)
    artifact = asyncio.run(backend.generate(ctx, work))
    assert artifact.audio_path.is_file()
    assert captured_body["language"] == "pl"
    assert captured_body["style"] == "acoustic guitar, warm soft vocals, intimate reverb"
    assert captured_body["style_tags"] == "acoustic guitar, warm soft vocals, intimate reverb"


def test_yue2_music_preset_and_generic_audio_telemetry_headers(tmp_path):
    presets = {preset.id: preset for preset in AUDIO_PRESETS}
    assert "yue2_music" in presets
    yue2 = presets["yue2_music"]
    assert yue2.mode == "music"
    assert yue2.vram_tier == "8gb_max"
    assert yue2.output_format == "wav"
    assert yue2.sample_rate == 48000
    assert yue2.channels == 2
    assert yue2.duration_seconds == 30.0
    assert yue2.recommended_device == "cuda"
    assert yue2.recommended_offload_to_cpu is True
    assert yue2.recommended_low_vram is True

    wav_payload = make_wav_bytes(duration_seconds=0.25, sample_rate=48000, channels=2)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/audio/generations":
            body = json.loads(request.content.decode("utf-8"))
            assert body["style"] == "indie pop, female vocals, 104 bpm"
            return httpx.Response(
                200,
                content=wav_payload,
                headers={
                    "content-type": "audio/wav",
                    "X-Audio-Device": "cuda",
                    "X-Audio-Peak-Rss-Bytes": str(5 * 1024**3),
                    "X-Audio-Peak-Vram-Bytes": str(4 * 1024**3),
                },
            )
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "engine": "yue2",
                "active_device": "cuda",
                "memory_mode": "staged_low_vram_fp8",
                "weights_cached": True,
            },
        )

    backend = ExternalHttpAudioBackend(
        endpoint_url="http://127.0.0.1:8092/v1/audio",
        api_style="generic",
        transport=httpx.MockTransport(handler),
    )
    params = AudioParameters(
        mode="music",
        prompt="[Verse]\nNeon rain on midnight glass",
        style="indie pop, female vocals, 104 bpm",
        duration_seconds=30.0,
        output_format="wav",
        sample_rate=48000,
        channels=2,
    )
    work = tmp_path / "yue2_work"
    work.mkdir()
    ctx = AudioGenerationContext(job_id="yue2-headers", parameters=params, resolved_seed=11)
    artifact = asyncio.run(backend.generate(ctx, work))
    assert artifact.audio_path.is_file()
    assert artifact.device == "cuda"
    assert artifact.peak_ram_bytes == 5 * 1024**3
    assert artifact.peak_vram_bytes == 4 * 1024**3


def test_audio_config_scopes_api_key_and_blocks_private_network_override(tmp_path):
    from fastapi.testclient import TestClient

    from omnicore.app import create_app
    from omnicore.config import RuntimeConfig

    seen_auth: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append((str(request.url), request.headers.get("authorization")))
        return httpx.Response(200, json={"status": "ok", "version": "1.0"})

    cfg = RuntimeConfig(
        data_dir=tmp_path / "data",
        ollama_enabled=False,
        audio_external_url="http://127.0.0.1:8091/v1/audio",
        audio_external_api_key="super-secret-env-key",
        audio_external_allow_private=False,
    )
    app = create_app(cfg)
    app.state.audio.external_backend._transport = httpx.MockTransport(handler)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        # Original env origin receives Bearer key
        caps = client.get("/api/v1/audio/capabilities")
        assert caps.status_code == 200
        assert any(
            url.startswith("http://127.0.0.1:8091/") and auth == "Bearer super-secret-env-key"
            for url, auth in seen_auth
        )

        # API client cannot enable allow_private_network when disabled on server
        private_attempt = client.put(
            "/api/v1/audio/config",
            json={
                "external_url": "http://192.168.1.50:8091/v1/audio",
                "api_style": "generic",
                "allow_private_network": True,
            },
        )
        assert private_attempt.status_code == 403
        assert private_attempt.json()["error"]["code"] == "audio_invalid_endpoint"

        # Changing origin via API must NEVER send server env API key to the new origin
        seen_auth.clear()
        changed = client.put(
            "/api/v1/audio/config",
            json={
                "external_url": "http://127.0.0.1:9999/v1/audio",
                "api_style": "generic",
                "allow_private_network": False,
            },
        )
        assert changed.status_code == 200
        assert seen_auth
        assert all(auth is None for _, auth in seen_auth)
