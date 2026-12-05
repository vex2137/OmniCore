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
        model_path="/models/Qwen4-35B-A3B-Q4_K_M-00001-of-00002.gguf",
        binary_path="/usr/local/bin/llama-server",
    )
    assert cfg.endpoint_url == "http://127.0.0.1:8081/v1"
    assert cfg.resolved_cpu_moe() is True

    cmd = cfg.build_command()
    assert "--no-mmap" not in cmd
    assert cmd == [
        "/usr/local/bin/llama-server",
        "-m",
        "/models/Qwen4-35B-A3B-Q4_K_M-00001-of-00002.gguf",
        "-ngl",
        "99",
        "--cpu-moe",
        "-c",
        "16384",
        "-ctk",
        "q4_0",
        "-ctv",
        "q4_0",
        "-fa",
        "on",
        "-np",
        "1",
        "--load-mode",
        "none",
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
    assert "--load-mode" not in args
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
    monkeypatch.setenv("OMNICORE_LLAMA_SERVER_CTX_SIZE", "8192")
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
    assert ls_cfg.context_size == 8192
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
    assert client.timeout.connect == 10.0
    assert client.timeout.write == 30.0
    assert client.timeout.pool == 10.0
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
            assert argv[argv.index("-c") + 1] == "16384"
            assert argv[argv.index("-ctk") + 1] == "q4_0"
            assert argv[argv.index("-ctv") + 1] == "q4_0"
            assert argv[argv.index("-fa") + 1] == "on"
            assert argv[argv.index("-np") + 1] == "1"
            assert "--no-mmap" not in argv
            assert argv[argv.index("--load-mode") + 1] == "none"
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
        assert body["context_size"] == 16384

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


def _write_multipart_moe_shards(directory: Path) -> tuple[Path, Path]:
    def pack_str(val: str) -> bytes:
        raw = val.encode("utf-8")
        return struct.pack("<Q", len(raw)) + raw

    shard1 = _write_test_gguf(
        directory / "Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf",
        [
            ("general.architecture", 8, pack_str("qwen4exp")),
            ("general.name", 8, pack_str("Qwen4-35B-A3B")),
            ("general.alignment", 4, struct.pack("<I", 32)),
            ("qwen4exp.block_count", 4, struct.pack("<I", 41)),
            ("qwen4exp.context_length", 4, struct.pack("<I", 1048576)),
            ("qwen4exp.expert_count", 4, struct.pack("<I", 256)),
            ("split.count", 4, struct.pack("<I", 2)),
            ("split.no", 4, struct.pack("<I", 0)),
        ],
    )
    shard2 = _write_test_gguf(
        directory / "Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf",
        [
            ("general.architecture", 8, pack_str("qwen4exp")),
            ("general.name", 8, pack_str("Qwen4-35B-A3B")),
            ("general.alignment", 4, struct.pack("<I", 32)),
            ("split.count", 4, struct.pack("<I", 2)),
            ("split.no", 4, struct.pack("<I", 1)),
        ],
    )
    return shard1, shard2


def test_ui_model_reload_and_generation_route_through_managed_llama_server(tmp_path):
    port = _free_port()
    fake_bin = _make_fake_llama_server(tmp_path / "llama-server")
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    shard1, _shard2 = _write_multipart_moe_shards(models_dir)

    runtime = RuntimeConfig(
        data_dir=tmp_path / "data",
        model_roots=(models_dir,),
        ollama_enabled=False,
        llama_server_enabled=True,
        llama_server_binary=fake_bin,
        llama_server_port=port,
    )
    app = create_app(runtime)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        scanned = client.post("/api/v1/text/models/scan")
        assert scanned.status_code == 200
        models = scanned.json()
        assert len(models) == 1
        model_id = models[0]["id"]
        assert models[0]["location"] == str(shard1.absolute())

        # Reload model via UI endpoint with n_ctx=8192 and q4_0 KV cache.
        loaded = client.post(
            f"/api/v1/text/models/{model_id}/load",
            json={
                "device": "auto",
                "gpu_offload_mode": "auto",
                "gpu_layers": 99,
                "context_size": 8192,
                "cache_type_k": "q4_0",
                "cache_type_v": "q4_0",
            },
        )
        assert loaded.status_code == 200
        argv = json.loads(Path(f"{fake_bin}.args.json").read_text(encoding="utf-8"))
        assert argv[argv.index("-m") + 1] == str(shard1.absolute())
        assert argv[argv.index("-ngl") + 1] == "99"
        assert "--cpu-moe" in argv
        assert argv[argv.index("-c") + 1] == "8192"
        assert argv[argv.index("-ctk") + 1] == "q4_0"
        assert argv[argv.index("-ctv") + 1] == "q4_0"
        assert argv[argv.index("--load-mode") + 1] == "none"

        # Context inspection reports managed llama-server as active with applied n_ctx.
        ctx_resp = client.get(f"/api/v1/text/models/{model_id}/context")
        assert ctx_resp.status_code == 200
        ctx_body = ctx_resp.json()
        assert ctx_body["active"] is True
        assert ctx_body["applied_tokens"] == 8192

        # Reload with updated n_ctx=16384 and q8_0 KV cache restarts llama-server cleanly.
        reloaded = client.post(
            f"/api/v1/text/models/{model_id}/load",
            json={
                "device": "auto",
                "gpu_offload_mode": "auto",
                "gpu_layers": 99,
                "context_size": 16384,
                "cache_type_k": "q8_0",
                "cache_type_v": "q8_0",
            },
        )
        assert reloaded.status_code == 200
        argv2 = json.loads(Path(f"{fake_bin}.args.json").read_text(encoding="utf-8"))
        assert argv2[argv2.index("-c") + 1] == "16384"
        assert argv2[argv2.index("-ctk") + 1] == "q8_0"
        assert argv2[argv2.index("-ctv") + 1] == "q8_0"

        # Chat generation routes through managed llama-server and streams output cleanly.
        conv = client.post("/api/v1/text/conversations", json={"model_id": model_id}).json()
        gen = client.post(
            f"/api/v1/text/conversations/{conv['id']}/generations",
            json={
                "content": "hello",
                "request_key": "req-llama-server-1",
                "parameters": {
                    "device": "auto",
                    "gpu_offload_mode": "auto",
                    "gpu_layers": 99,
                    "context_size": 16384,
                    "cache_type_k": "q8_0",
                    "cache_type_v": "q8_0",
                    "thinking": True,
                },
            },
        )
        assert gen.status_code == 202
        job_id = gen.json()["id"]
        for _ in range(100):
            snap = client.get(f"/api/v1/text/generations/{job_id}").json()
            if snap["state"] in {"completed", "failed", "cancelled"}:
                break
            asyncio.run(asyncio.sleep(0.05))
        assert snap["state"] == "completed"
        assert snap["content"] == "Hello MoE"
        assert snap["reasoning_content"] == "check"


@pytest.mark.parametrize(
    ("stderr_msg", "expected_status", "expected_code", "expected_snippet"),
    [
        (
            "ggml_backend_cuda_buffer_type_alloc_buffer: cudaMalloc failed: out of memory",
            503,
            "out_of_memory",
            "out of memory",
        ),
        (
            "error: invalid argument: --no-mmap",
            502,
            "model_load_failed",
            "invalid argument: --no-mmap",
        ),
        (
            "error loading model architecture: unknown model architecture: 'qwen99'",
            422,
            "unsupported_architecture",
            "unknown model architecture",
        ),
    ],
)
def test_llama_server_surfaces_stderr_diagnostics_in_api_and_logs(
    tmp_path, caplog, stderr_msg, expected_status, expected_code, expected_snippet
):
    failing_bin = tmp_path / "failing-llama-server"
    failing_bin.write_text(
        f"#!{sys.executable}\n"
        f"import sys\n"
        f"sys.stderr.write({stderr_msg!r} + '\\n')\n"
        f"sys.stderr.flush()\n"
        f"sys.exit(1)\n",
        encoding="utf-8",
    )
    failing_bin.chmod(0o700)

    models_dir = tmp_path / "models"
    models_dir.mkdir()
    _write_multipart_moe_shards(models_dir)

    runtime = RuntimeConfig(
        data_dir=tmp_path / "data",
        model_roots=(models_dir,),
        ollama_enabled=False,
        llama_server_enabled=True,
        llama_server_binary=failing_bin,
        llama_server_port=_free_port(),
    )
    app = create_app(runtime)
    with caplog.at_level("ERROR"), TestClient(app, base_url="http://127.0.0.1") as client:
        model_id = client.post("/api/v1/text/models/scan").json()[0]["id"]
        resp = client.post(
            f"/api/v1/text/models/{model_id}/load",
            json={
                "device": "auto",
                "gpu_offload_mode": "auto",
                "gpu_layers": 99,
                "context_size": 8192,
                "cache_type_k": "q4_0",
                "cache_type_v": "q4_0",
            },
        )
        assert resp.status_code == expected_status
        err = resp.json()["error"]
        assert err["code"] == expected_code
        assert expected_snippet in err.get("detail", "")
        assert expected_snippet in caplog.text

        # Diagnostics status endpoint surfaces last_error and stderr_tail.
        diag = client.get("/api/v1/text/llama-server/status")
        assert diag.status_code == 200
        d = diag.json()
        assert d["last_error_code"] == expected_code
        assert expected_snippet in (d.get("last_error_detail") or "")
        assert any(expected_snippet in line for line in d.get("stderr_tail", []))


def test_llama_server_alive_stream_error_not_mapped_to_engine_unavailable():
    import httpx

    from omnicore.text.types import TextError

    class AliveProc:
        returncode = None
        pid = 42424

    async def exercise():
        def broken_stream(request):
            raise httpx.RemoteProtocolError("peer closed connection", request=request)

        engine = LlamaServerEngine(
            url="http://127.0.0.1:8081/v1",
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(broken_stream),
                base_url="http://127.0.0.1:8081",
            ),
        )
        engine.process = AliveProc()
        with pytest.raises(TextError) as exc:
            _ = [
                c
                async for c in engine.stream(
                    "Qwen4-35B-A3B",
                    [TextMessage(role="user", content="hi")],
                    GenerationParameters(max_tokens=16384),
                )
            ]
        # Process is alive -> must NOT blindly report engine_unavailable.
        assert exc.value.code == "engine_stream_interrupted"
        assert "RemoteProtocolError" in (exc.value.detail or "")
        assert engine.last_error_code == "engine_stream_interrupted"
        assert "RemoteProtocolError" in (engine.last_error_detail or "")
        engine.process = None
        await engine.stop()

    asyncio.run(exercise())


def test_llama_server_supports_max_tokens_above_8192_and_midstream_cancel(tmp_path):
    port = _free_port()
    slow_bin = tmp_path / "slow-llama-server"
    req_log = tmp_path / "req.json"
    slow_bin.write_text(
        f"#!{sys.executable}\n"
        f"REQ_LOG = {str(req_log)!r}\n"
        + r"""
import argparse
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--host", default="127.0.0.1")
parser.add_argument("--port", type=int, default=8081)
args, _ = parser.parse_known_args()
sys.stderr.write("llama-server test ready\n")
sys.stderr.flush()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        Path(REQ_LOG).write_text(json.dumps(body), encoding="utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            for idx in range(200):
                line = f'data: {{"choices":[{{"index":0,"delta":{{"content":"tok{idx} "}}}}]}}\n\n'
                self.wfile.write(line.encode("utf-8"))
                self.wfile.flush()
                time.sleep(0.03)
            self.wfile.write(
                b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],'
                b'"usage":{"prompt_tokens":10,"completion_tokens":200}}\n\n'
            )
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except OSError:
            pass

    def log_message(self, *a):
        pass


HTTPServer((args.host, args.port), Handler).serve_forever()
""",
        encoding="utf-8",
    )
    slow_bin.chmod(0o700)

    models_dir = tmp_path / "models"
    models_dir.mkdir()
    _write_multipart_moe_shards(models_dir)

    runtime = RuntimeConfig(
        data_dir=tmp_path / "data",
        model_roots=(models_dir,),
        ollama_enabled=False,
        llama_server_enabled=True,
        llama_server_binary=slow_bin,
        llama_server_port=port,
    )
    app = create_app(runtime)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        model_id = client.post("/api/v1/text/models/scan").json()[0]["id"]
        conv = client.post("/api/v1/text/conversations", json={"model_id": model_id}).json()
        gen = client.post(
            f"/api/v1/text/conversations/{conv['id']}/generations",
            json={
                "content": "write long output",
                "request_key": "req-cancel-16k",
                "parameters": {
                    "device": "auto",
                    "gpu_offload_mode": "auto",
                    "gpu_layers": 99,
                    "context_size": 32768,
                    "max_tokens": 16384,
                    "cache_type_k": "q4_0",
                    "cache_type_v": "q4_0",
                },
            },
        )
        assert gen.status_code == 202
        job_id = gen.json()["id"]

        # Wait until live streaming tokens appear with incremental token count.
        live_snap = None
        for _ in range(150):
            snap = client.get(f"/api/v1/text/generations/{job_id}").json()
            if snap["state"] == "running" and (snap.get("output_tokens") or 0) >= 3:
                live_snap = snap
                break
            asyncio.run(asyncio.sleep(0.05))
        assert live_snap is not None
        assert live_snap["output_tokens"] >= 3
        assert live_snap["ttft_seconds"] is not None

        # Verify max_tokens=16384 (> 8192) was sent unmodified to llama-server.
        sent_body = json.loads(req_log.read_text(encoding="utf-8"))
        assert sent_body["max_tokens"] == 16384

        # Verify diagnostics endpoint reports live PID, context_size, gpu_layers, stderr_tail.
        diag = client.get("/api/v1/text/llama-server/status").json()
        assert diag["engine"] == "llama-server"
        assert diag["running"] is True
        assert isinstance(diag["pid"], int)
        assert diag["context_size"] == 32768
        assert diag["gpu_layers"] == 99
        assert any("llama-server test ready" in line for line in diag["stderr_tail"])

        # Cancel mid-stream and verify clean cancellation while server stays healthy.
        cancelled = client.post(f"/api/v1/text/generations/{job_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["state"] == "cancelled"
        assert app.state.text.llama_server_engine.is_running is True

        # Fallback cancel-active endpoint returns cleanly even when idle.
        fallback = client.post("/api/v1/text/generations/cancel-active")
        assert fallback.status_code == 200
        assert fallback.json()["cancelled"] == 0


def test_llama_server_cuda_illegal_memory_access_marks_poisoned_and_restarts(tmp_path):
    import tempfile

    import httpx

    from omnicore.text.types import TextError

    class FakeProc:
        returncode = None
        pid = 51515

    async def exercise():
        def crash_transport(request):
            raise httpx.RemoteProtocolError(
                "Server disconnected without sending a response", request=request
            )

        engine = LlamaServerEngine(
            url="http://127.0.0.1:8081/v1",
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(crash_transport),
                base_url="http://127.0.0.1:8081",
            ),
        )
        engine.process = FakeProc()
        log = tempfile.TemporaryFile()
        log.write(
            b"ggml_backend_cuda_synchronize: CUDA error: an illegal memory access was encountered\n"
        )
        log.flush()
        engine._log = log

        terminated = []

        async def fake_terminate():
            terminated.append(True)
            engine.process = None

        engine._terminate_process = fake_terminate

        with pytest.raises(TextError) as exc:
            _ = [
                c
                async for c in engine.stream(
                    "Qwen4-35B-A3B",
                    [TextMessage(role="user", content="test")],
                    GenerationParameters(context_size=32768),
                )
            ]
        assert exc.value.code == "engine_stream_interrupted"
        assert "illegal memory access" in (exc.value.detail or "").lower()
        assert "flash attention" in (exc.value.detail or "").lower()
        assert engine._poisoned is True
        assert terminated == [True]
        log.close()
        await engine.client.aclose()

    asyncio.run(exercise())


def test_llama_server_flash_attention_off_and_enable_thinking_forwarding():
    import httpx

    cfg_off = LlamaServerConfig(
        model_path="/models/Qwen4-35B-A3B-Q4_K_M.gguf",
        binary_path="/usr/local/bin/llama-server",
        flash_attention=False,
    )
    args_off = cfg_off.to_server_args()
    assert args_off[args_off.index("-fa") + 1] == "off"

    engine_cfg = LlamaServerEngine().build_config_for_load(
        Path("/models/Qwen4-35B-A3B-Q4_K_M.gguf"),
        GenerationParameters(
            device="auto", gpu_offload_mode="auto", gpu_layers=99, flash_attention=False
        ),
    )
    assert engine_cfg.resolved_flash_attn() == "off"

    captured_bodies = []

    def handler(request):
        body = json.loads(request.content)
        captured_bodies.append(body)
        return httpx.Response(
            200,
            content=(
                'data: {"choices":[{"index":0,"delta":'
                '{"content":"<think>plan</think>Answer"}}]}\n\n'
                'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],'
                '"usage":{"prompt_tokens":8,"completion_tokens":4}}\n\n'
                "data: [DONE]\n\n"
            ),
        )

    async def exercise():
        engine = LlamaServerEngine(
            url="http://127.0.0.1:8081/v1",
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(handler), base_url="http://127.0.0.1:8081"
            ),
        )
        chunks_on = [
            c
            async for c in engine.stream(
                "Qwen4-35B-A3B",
                [TextMessage(role="user", content="solve")],
                GenerationParameters(enable_thinking=True, min_p=0.05),
            )
        ]
        assert captured_bodies[0]["chat_template_kwargs"] == {"enable_thinking": True}
        assert captured_bodies[0]["min_p"] == 0.05
        assert "reasoning_effort" not in captured_bodies[0]
        assert "".join(c.reasoning_content for c in chunks_on) == "plan"
        assert "".join(c.content for c in chunks_on) == "Answer"

        _ = [
            c
            async for c in engine.stream(
                "Qwen4-35B-A3B",
                [TextMessage(role="user", content="solve")],
                GenerationParameters(thinking=True, enable_thinking=False),
            )
        ]
        assert captured_bodies[1]["chat_template_kwargs"] == {"enable_thinking": False}
        assert captured_bodies[1]["reasoning_effort"] == "none"
        await engine.stop()

    asyncio.run(exercise())


def test_llama_server_multimodal_images_and_unsupported_error():
    import httpx

    from omnicore.text.types import TextError

    captured_bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_bodies.append(body)
        if len(captured_bodies) == 1:
            sse = (
                'data: {"choices":[{"delta":{"content":"A cat"},"finish_reason":null}]}\n\n'
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
                "data: [DONE]\n\n"
            )
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
        return httpx.Response(
            400,
            json={"error": {"message": "image input is not supported without --mmproj"}},
        )

    async def exercise():
        engine = LlamaServerEngine(
            url="http://127.0.0.1:8081/v1",
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(handler), base_url="http://127.0.0.1:8081"
            ),
        )
        img_url = "data:image/jpeg;base64,AAAA"
        chunks = [
            c
            async for c in engine.stream(
                "Qwen4-VL",
                [TextMessage(role="user", content="What is in this image?", images=[img_url])],
                GenerationParameters(),
            )
        ]
        assert "".join(c.content for c in chunks) == "A cat"
        assert captured_bodies[0]["messages"] == [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "What is in this image?"},
                    {"type": "image_url", "image_url": {"url": img_url}},
                ],
            }
        ]

        with pytest.raises(TextError) as exc:
            _ = [
                c
                async for c in engine.stream(
                    "Qwen4-TextOnly",
                    [TextMessage(role="user", content="Describe", images=[img_url])],
                    GenerationParameters(),
                )
            ]
        assert exc.value.code == "multimodal_unsupported"
        assert exc.value.status == 422
        assert "--mmproj" in (exc.value.detail or "")
        await engine.stop()

    asyncio.run(exercise())
