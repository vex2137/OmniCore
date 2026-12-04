"""Unit and lifecycle tests for managed local llama-server (MoE-optimized OpenAI /v1 backend)."""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import struct
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from omnicore.agents.afk_runner import AfkRunner, AfkRunnerConfig
from omnicore.app import create_app
from omnicore.config import RuntimeConfig
from omnicore.text.engines import LlamaServerEngine, StrataEngine
from omnicore.text.llama_server import (
    LlamaServerConfig,
    is_moe_model,
    llama_server_client_for,
    resolve_llama_server_binary,
    should_enable_cpu_moe,
)
from omnicore.text.types import GenerationParameters, TextMessage


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _write_test_gguf(path: Path, entries: list[tuple[str, int, bytes]]) -> Path:
    def pack_str(val: str) -> bytes:
        raw = val.encode("utf-8")
        return struct.pack("<Q", len(raw)) + raw

    buf = bytearray(b"GGUF")
    buf += struct.pack("<IQQ", 3, 1, len(entries))
    for key, kind, val in entries:
        buf += pack_str(key)
        buf += struct.pack("<I", kind)
        buf += val
    buf += pack_str("w")
    buf += struct.pack("<IQ", 1, 1)
    buf += struct.pack("<IQ", 0, 0)
    pad = (-len(buf)) % 32
    buf += b"\x00" * pad + b"\x00" * 32
    path.write_bytes(bytes(buf))
    return path


def _make_fake_llama_server(
    path: Path, *, model_id: str = "Qwen4-35B-A3B-Q4_K_M.gguf", afk_reply: str | None = None
) -> Path:
    args_file = Path(f"{path}.args.json")
    path.write_text(
        f"#!{sys.executable}\n"
        f"ARGS_FILE = {str(args_file)!r}\n"
        f"MODEL_ID = {model_id!r}\n"
        f"AFK_REPLY = {afk_reply!r}\n"
        + r"""
import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--host", default="127.0.0.1")
parser.add_argument("--port", type=int, default=8081)
args, _ = parser.parse_known_args()
Path(ARGS_FILE).write_text(json.dumps(sys.argv), encoding="utf-8")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Server", "llama.cpp")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
            return
        if self.path == "/v1/models":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            payload = {"object": "list", "data": [{"id": MODEL_ID, "object": "model"}]}
            self.wfile.write(json.dumps(payload).encode("utf-8"))
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        if self.path != "/v1/chat/completions":
            self.send_response(404)
            self.end_headers()
            return
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = [
                'data: {"choices":[{"index":0,"delta":{"reasoning_content":"check"}}]}\n\n',
                'data: {"choices":[{"index":0,"delta":{"content":"Hello MoE"}}]}\n\n',
                (
                    'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],'
                    '"usage":{"prompt_tokens":14,"completion_tokens":3}}\n\n'
                ),
                "data: [DONE]\n\n",
            ]
            for line in chunks:
                self.wfile.write(line.encode("utf-8"))
                self.wfile.flush()
            return
        content = AFK_REPLY or "Hello non-stream"
        payload = {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "model": body.get("model", MODEL_ID),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 25, "completion_tokens": 40, "total_tokens": 65},
        }
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode("utf-8"))

    def log_message(self, *a):
        pass


HTTPServer((args.host, args.port), Handler).serve_forever()
""",
        encoding="utf-8",
    )
    path.chmod(0o700)
    return path


def test_llama_server_config_default_moe_command_builder():
    cfg = LlamaServerConfig(
        model_path="/models/Qwen4-35B-A3B-Q4_K_M.gguf",
        binary_path="/usr/local/bin/llama-server",
    )
    assert cfg.endpoint_url == "http://127.0.0.1:8081/v1"
    assert cfg.resolved_cpu_moe() is True

    cmd = cfg.build_command()
    assert cmd == [
        "/usr/local/bin/llama-server",
        "-m",
        "/models/Qwen4-35B-A3B-Q4_K_M.gguf",
        "-ngl",
        "99",
        "--cpu-moe",
        "-c",
        "65536",
        "-ctk",
        "q4_0",
        "-ctv",
        "q4_0",
        "-fa",
        "on",
        "-np",
        "1",
        "--no-mmap",
        "--host",
        "127.0.0.1",
        "--port",
        "8081",
    ]
    runtime = cfg.to_runtime_config()
    assert runtime["backend"] == "llama-server"
    assert runtime["read_timeout_seconds"] is None
    assert runtime["cpu_moe"] is True
    assert runtime["command"] == cmd


def test_llama_server_config_custom_overrides_and_cpu_moe_auto_detection(tmp_path):
    # Explicit cpu_moe=False disables --cpu-moe even on MoE models.
    disabled = LlamaServerConfig(
        model_path="/models/Qwen4-35B-A3B-Q4_K_M.gguf",
        binary_path="/opt/llama-server",
        cpu_moe=False,
        context_size=32768,
        cache_type_k="q8_0",
        cache_type_v="q8_0",
        gpu_layers=40,
        flash_attn="auto",
        parallel=2,
        no_mmap=False,
        port=8095,
    )
    args = disabled.to_server_args()
    assert "--cpu-moe" not in args
    assert "--no-mmap" not in args
    assert args[args.index("-c") + 1] == "32768"
    assert args[args.index("-ctk") + 1] == "q8_0"
    assert args[args.index("-ctv") + 1] == "q8_0"
    assert args[args.index("-ngl") + 1] == "40"
    assert args[args.index("-fa") + 1] == "auto"
    assert args[args.index("-np") + 1] == "2"
    assert args[args.index("--port") + 1] == "8095"

    # Dense models do not auto-enable --cpu-moe, unless explicitly forced.
    dense = LlamaServerConfig(model_path="/models/Llama-3.1-8B-Instruct-Q4_K_M.gguf")
    assert dense.resolved_cpu_moe() is False
    assert "--cpu-moe" not in dense.to_server_args()

    dense_forced = LlamaServerConfig(
        model_path="/models/Llama-3.1-8B-Instruct-Q4_K_M.gguf", cpu_moe=True
    )
    assert dense_forced.resolved_cpu_moe() is True
    assert "--cpu-moe" in dense_forced.to_server_args()

    # Small MoE fitting in 8 GB VRAM does not auto-enable --cpu-moe.
    assert is_moe_model("/models/TinyMoE-4B-A1B-Q4_K_M.gguf") is True
    assert should_enable_cpu_moe("/models/TinyMoE-4B-A1B-Q4_K_M.gguf") is False

    # GGUF header expert_count > 1 detects MoE even with an opaque filename.
    def pack_str(s: str) -> bytes:
        raw = s.encode("utf-8")
        return struct.pack("<Q", len(raw)) + raw

    moe_gguf = _write_test_gguf(
        tmp_path / "opaque-model.gguf",
        [
            ("general.architecture", 8, pack_str("qwen3moe")),
            ("general.alignment", 4, struct.pack("<I", 32)),
            ("qwen3moe.expert_count", 4, struct.pack("<I", 128)),
            ("qwen3moe.expert_used_count", 4, struct.pack("<I", 8)),
        ],
    )
    assert is_moe_model(moe_gguf) is True
    assert should_enable_cpu_moe(moe_gguf) is True


def test_resolve_llama_server_binary_defaults_and_fallbacks(tmp_path, monkeypatch):
    from omnicore.text import llama_server as ls_mod

    # Explicit path wins.
    explicit = tmp_path / "custom-llama-server"
    assert resolve_llama_server_binary(explicit) == explicit.absolute()

    # Falls back to ~/.local/bin/llama-server when not in PATH.
    fake_home = tmp_path / "home"
    local_bin = fake_home / ".local" / "bin" / "llama-server"
    local_bin.parent.mkdir(parents=True)
    local_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(ls_mod.shutil, "which", lambda _name: None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    assert resolve_llama_server_binary(None) == local_bin.absolute()

    # Falls back to bare "llama-server" when neither PATH nor ~/.local/bin has it.
    local_bin.unlink()
    assert resolve_llama_server_binary(None) == Path("llama-server")

    # Uses PATH when shutil.which finds it.
    path_bin = tmp_path / "bin" / "llama-server"
    monkeypatch.setattr(ls_mod.shutil, "which", lambda _name: str(path_bin))
    assert resolve_llama_server_binary(None) == path_bin.absolute()


def test_runtime_config_llama_server_and_strata_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNICORE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OMNICORE_STRATA_ENABLED", "1")
    monkeypatch.setenv("OMNICORE_STRATA_URL", "http://127.0.0.1:8082/v1")
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_ENABLED", "1")
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_AUTOSTART", "0")
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_BINARY", "/opt/bin/llama-server")
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_MODEL", "/models/Qwen4-35B-A3B-Q4_K_M.gguf")
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_PORT", "8081")
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_GPU_LAYERS", "99")
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_CPU_MOE", "auto")
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_CONTEXT_SIZE", "65536")
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_CACHE_TYPE_K", "q4_0")
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_CACHE_TYPE_V", "q4_0")
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_FLASH_ATTN", "on")
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_PARALLEL", "1")
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_NO_MMAP", "1")

    cfg = RuntimeConfig.from_env()
    assert cfg.strata_enabled is True
    assert cfg.strata_url == "http://127.0.0.1:8082/v1"
    assert cfg.llama_server_enabled is True
    assert cfg.llama_server_cpu_moe is None
    ls_cfg = cfg.to_llama_server_config()
    assert ls_cfg is not None
    assert ls_cfg.resolved_cpu_moe() is True
    assert "--cpu-moe" in ls_cfg.build_command()
    assert ls_cfg.endpoint_url == "http://127.0.0.1:8081/v1"

    with pytest.raises(ValueError, match="llama-server port"):
        RuntimeConfig(data_dir=tmp_path, llama_server_port=70000)
    with pytest.raises(ValueError, match="cache_type_k"):
        RuntimeConfig(data_dir=tmp_path, llama_server_cache_type_k="invalid")
    with pytest.raises(ValueError, match="Non-loopback llama-server"):
        RuntimeConfig(data_dir=tmp_path, llama_server_host="0.0.0.0")


def test_llama_server_http_client_disables_read_timeout():
    client = llama_server_client_for("http://127.0.0.1:8081/v1")
    assert client.timeout.read is None
    asyncio.run(client.aclose())

    engine = LlamaServerEngine(
        config=LlamaServerConfig(model_path="/models/Qwen4-35B-A3B.gguf")
    )
    assert engine.endpoint_url == "http://127.0.0.1:8081/v1"
    assert engine.client.timeout.read is None
    asyncio.run(engine.stop())


def test_llama_server_managed_subprocess_lifecycle_and_streaming(tmp_path):
    port = _free_port()
    fake_bin = _make_fake_llama_server(tmp_path / "llama-server")
    model_path = tmp_path / "Qwen4-35B-A3B-Q4_K_M.gguf"
    model_path.write_bytes(b"placeholder")

    cfg = LlamaServerConfig(
        model_path=str(model_path),
        binary_path=str(fake_bin),
        port=port,
    )

    async def exercise():
        engine = LlamaServerEngine(config=cfg, startup_timeout=10)
        try:
            info = await engine.start()
            assert info.available is True
            assert info.id == "llama-server"
            assert engine.is_running is True

            argv = json.loads(Path(f"{fake_bin}.args.json").read_text(encoding="utf-8"))
            assert argv[argv.index("-m") + 1] == str(model_path)
            assert argv[argv.index("-ngl") + 1] == "99"
            assert "--cpu-moe" in argv
            assert argv[argv.index("-c") + 1] == "65536"
            assert argv[argv.index("-ctk") + 1] == "q4_0"
            assert argv[argv.index("-ctv") + 1] == "q4_0"
            assert argv[argv.index("-fa") + 1] == "on"
            assert argv[argv.index("-np") + 1] == "1"
            assert "--no-mmap" in argv
            assert argv[argv.index("--host") + 1] == "127.0.0.1"
            assert argv[argv.index("--port") + 1] == str(port)

            models = await engine.models()
            assert models and models[0].name == "Qwen4-35B-A3B-Q4_K_M.gguf"

            chunks = [
                chunk
                async for chunk in engine.stream(
                    models[0].name,
                    [TextMessage(role="user", content="ping")],
                    GenerationParameters(thinking=True),
                )
            ]
            assert "".join(c.content for c in chunks) == "Hello MoE"
            assert "".join(c.reasoning_content for c in chunks) == "check"
            assert chunks[-1].output_tokens == 3

            # unload() cancels active streams without terminating the managed server.
            await engine.unload()
            assert engine.is_running is True
        finally:
            await engine.stop()
        assert engine.is_running is False

    asyncio.run(exercise())


def test_llama_server_api_lifecycle_and_coexistence_with_strata(tmp_path):
    port = _free_port()
    fake_bin = _make_fake_llama_server(tmp_path / "llama-server")
    model_path = tmp_path / "Qwen4-35B-A3B-Q4_K_M.gguf"
    model_path.write_bytes(b"placeholder")

    runtime = RuntimeConfig(
        data_dir=tmp_path / "data",
        ollama_enabled=False,
        strata_enabled=True,
        strata_url=f"http://127.0.0.1:{_free_port()}/v1",
        llama_server_enabled=True,
        llama_server_binary=fake_bin,
        llama_server_model=model_path,
        llama_server_port=port,
    )
    app = create_app(runtime)
    assert isinstance(app.state.text.engines["strata"], StrataEngine)
    assert isinstance(app.state.text.engines["llama-server"], LlamaServerEngine)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # Strata presets remain fully intact alongside llama-server.
        presets = client.get("/api/v1/text/strata/presets")
        assert presets.status_code == 200
        assert {"qwen3_8_flash_next_iq2_xs", "qwen4_max_deep_afk"} <= {
            p["id"] for p in presets.json()
        }

        status = client.get("/api/v1/text/llama-server/status")
        assert status.status_code == 200
        body = status.json()
        assert body["configured"] is True
        assert body["running"] is False
        assert body["cpu_moe"] is True
        assert body["context_size"] == 65536

        started = client.post("/api/v1/text/llama-server/start")
        assert started.status_code == 200
        assert started.json()["running"] is True
        assert started.json()["available"] is True

        engines = client.get("/api/v1/text/engines")
        assert engines.status_code == 200
        ls_entry = next(e for e in engines.json() if e["info"]["id"] == "llama-server")
        assert ls_entry["info"]["available"] is True

        stopped = client.post("/api/v1/text/llama-server/stop")
        assert stopped.status_code == 200
        assert stopped.json()["running"] is False

    # Autostart launches llama-server on lifespan entry and stops it on exit.
    auto_port = _free_port()
    auto_app = create_app(
        RuntimeConfig(
            data_dir=tmp_path / "auto_data",
            ollama_enabled=False,
            llama_server_autostart=True,
            llama_server_binary=fake_bin,
            llama_server_model=model_path,
            llama_server_port=auto_port,
        )
    )
    with TestClient(auto_app, base_url="http://127.0.0.1") as auto_client:
        auto_status = auto_client.get("/api/v1/text/llama-server/status")
        assert auto_status.status_code == 200
        assert auto_status.json()["running"] is True
        assert auto_status.json()["available"] is True
    assert auto_app.state.text.llama_server_engine.is_running is False


def test_afk_runner_works_seamlessly_with_managed_llama_server(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git_bin = shutil.which("git") or "/usr/bin/git"
    for cmd in (
        [git_bin, "init", "-b", "main"],
        [git_bin, "config", "user.email", "afk@example.com"],
        [git_bin, "config", "user.name", "AFK"],
    ):
        subprocess.run(cmd, cwd=str(repo), check=True, capture_output=True)  # noqa: S603
    (repo / "value.py").write_text("ANSWER = 1\n", encoding="utf-8")
    subprocess.run(  # noqa: S603
        [git_bin, "add", "value.py"], cwd=str(repo), check=True, capture_output=True
    )
    subprocess.run(  # noqa: S603
        [git_bin, "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True
    )

    tasks_file = repo / "afk_tasks.json"
    tasks_file.write_text(
        json.dumps(
            {
                "verify_command": "python3 -c 'import value; assert value.ANSWER == 42'",
                "tasks": [
                    {
                        "id": "t1",
                        "title": "Update value.py ANSWER to 42",
                        "prompt": "Edit value.py so ANSWER equals 42.",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    reply = json.dumps(
        {
            "summary": "Set ANSWER to 42",
            "edits": [{"path": "value.py", "search": "ANSWER = 1", "replace": "ANSWER = 42"}],
        }
    )
    port = _free_port()
    fake_bin = _make_fake_llama_server(tmp_path / "llama-server", afk_reply=reply)
    model_path = tmp_path / "Qwen4-35B-A3B-Q4_K_M.gguf"
    model_path.write_bytes(b"placeholder")

    cfg = LlamaServerConfig(model_path=str(model_path), binary_path=str(fake_bin), port=port)

    async def exercise():
        engine = LlamaServerEngine(config=cfg, startup_timeout=10)
        try:
            await engine.start()
            afk_cfg = AfkRunnerConfig(
                repo_path=repo,
                tasks_file=tasks_file,
                endpoint_url=engine.endpoint_url,
            )
            summary = await AfkRunner(afk_cfg).run()
            assert summary.done_count == 1
            assert summary.failed_count == 0
            assert (repo / "value.py").read_text(encoding="utf-8") == "ANSWER = 42\n"
        finally:
            await engine.stop()

    asyncio.run(exercise())
