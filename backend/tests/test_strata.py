"""Unit tests for Strata inference backend, 8 GB VRAM presets, and timeout safety."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from omnicore.app import create_app
from omnicore.config import RuntimeConfig
from omnicore.text.engines import StrataEngine, client_for
from omnicore.text.strata import (
    MIN_VRAM_RESERVE_MB,
    StrataPresetConfig,
    build_strata_preset,
    list_strata_presets,
)
from omnicore.text.types import GenerationParameters, TextMessage


def test_strata_builtin_presets_match_8gb_workstation_profiles():
    presets = {p.id: p for p in list_strata_presets()}
    assert {"qwen3_8_flash_next_iq2_xs", "qwen4_max_deep_afk"} <= set(presets)

    fast = presets["qwen3_8_flash_next_iq2_xs"]
    assert fast.quantization == "IQ2_XS"
    assert fast.speculative_enabled is True
    assert fast.speculative_decoding == "D-Flash"
    assert fast.speculative_mode == "DF2"
    assert fast.kv_cache_quantization == "q4_0"
    assert fast.context_length == 32768
    assert fast.max_context_length == 262144
    assert fast.vram_reserve_mb == 512

    deep = presets["qwen4_max_deep_afk"]
    assert deep.kv_cache_quantization == "q4_0"
    assert deep.vram_reserve_mb == 512
    assert deep.context_length == 32768
    assert deep.thinking is True

    # Configurable up to 262144 context length on non-q4_lite Strata presets.
    expanded = build_strata_preset("qwen3_8_flash_next_iq2_xs", context_length=131072)
    assert expanded.context_length == 131072
    args = expanded.to_server_args(port=8089)
    assert "--ctx-size" in args and "131072" in args
    assert "--kv-cache-quant" in args and "q4_0" in args
    assert "--vram-reserve-mb" in args and "512" in args
    assert "--speculative-decoding" in args and "D-Flash" in args
    assert "--speculative-mode" in args and "DF2" in args

    params = expanded.to_generation_parameters()
    assert params.context_size == 131072
    assert params.cache_type_k == "q4_0"
    assert params.cache_type_v == "q4_0"


def test_strata_preset_strictly_enforces_512mb_vram_floor_and_context_cap():
    with pytest.raises(ValidationError):
        build_strata_preset("qwen3_8_flash_next_iq2_xs", vram_reserve_mb=256)

    with pytest.raises(ValidationError):
        StrataPresetConfig(
            id="custom",
            name="Unsafe Reserve",
            model="test",
            role="fast_daily",
            vram_reserve_mb=0,
        )

    # Clamp mode safely lifts below-floor overrides up to 512 MB.
    clamped = build_strata_preset("qwen4_max_deep_afk", vram_reserve_mb=128, clamp_vram_floor=True)
    assert clamped.vram_reserve_mb == MIN_VRAM_RESERVE_MB
    assert clamped.to_runtime_config()["vram_reserve_mb"] == 512

    # Rejects context length above 262144 ceiling.
    with pytest.raises(ValidationError):
        build_strata_preset("qwen3_8_flash_next_iq2_xs", context_length=524288)


def test_strata_and_engine_http_clients_disable_read_timeout():
    engine = StrataEngine("http://127.0.0.1:8081/v1")
    assert engine.endpoint_url == "http://127.0.0.1:8081/v1"
    assert engine.client.timeout.read is None
    asyncio.run(engine.stop())

    generic = client_for("http://127.0.0.1:11434", timeout=900)
    assert generic.timeout.read is None
    asyncio.run(generic.aclose())


def test_strata_engine_openai_and_anthropic_streaming():
    def openai_handler(request):
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={"data": [{"id": "Qwen3.8-Flash-Next-IQ2_XS", "quantization": "IQ2_XS"}]},
                headers={"x-strata-version": "0.9.0"},
            )
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == "Qwen3.8-Flash-Next-IQ2_XS"
        assert body["stream"] is True
        return httpx.Response(
            200,
            content=(
                'data: {"choices":[{"delta":{"content":"Hello "}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"Strata"},"finish_reason":"stop"}],'
                '"usage":{"prompt_tokens":10,"completion_tokens":2}}\n\n'
                "data: [DONE]\n\n"
            ),
        )

    def anthropic_handler(request):
        assert request.url.path == "/v1/messages"
        assert request.headers["anthropic-version"] == "2023-06-01"
        return httpx.Response(
            200,
            content=(
                'data: {"type":"message_start","message":{"usage":{"input_tokens":12}}}\n\n'
                'data: {"type":"content_block_delta","delta":{"type":"thinking_delta",'
                '"thinking":"plan"}}\n\n'
                'data: {"type":"content_block_delta","delta":{"type":"text_delta",'
                '"text":"Done"}}\n\n'
                'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},'
                '"usage":{"output_tokens":4}}\n\n'
            ),
        )

    async def exercise():
        openai_engine = StrataEngine(
            "http://127.0.0.1:8081/v1",
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(openai_handler), base_url="http://127.0.0.1:8081"
            ),
        )
        info = await openai_engine.probe()
        assert info.available and info.id == "strata" and info.version == "0.9.0"
        models = await openai_engine.models()
        assert models[0].name == "Qwen3.8-Flash-Next-IQ2_XS"
        chunks = [
            chunk
            async for chunk in openai_engine.stream(
                "Qwen3.8-Flash-Next-IQ2_XS",
                [TextMessage(role="user", content="hi")],
                GenerationParameters(),
            )
        ]
        assert "".join(c.content for c in chunks) == "Hello Strata"
        assert chunks[-1].output_tokens == 2
        await openai_engine.stop()

        anthro_engine = StrataEngine(
            "http://127.0.0.1:8081/v1",
            api_style="anthropic",
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(anthropic_handler), base_url="http://127.0.0.1:8081"
            ),
        )
        anthro_chunks = [
            chunk
            async for chunk in anthro_engine.stream(
                "Qwen4-Max",
                [TextMessage(role="user", content="solve")],
                GenerationParameters(thinking=True),
            )
        ]
        assert "".join(c.content for c in anthro_chunks) == "Done"
        assert "".join(c.reasoning_content for c in anthro_chunks) == "plan"
        assert anthro_chunks[-1].finish_reason == "stop"
        await anthro_engine.stop()

    asyncio.run(exercise())


def test_strata_presets_api_endpoint(tmp_path):
    app = create_app(RuntimeConfig(data_dir=tmp_path, ollama_enabled=False, strata_enabled=True))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get("/api/v1/text/strata/presets")
        assert response.status_code == 200
        ids = {item["id"] for item in response.json()}
        assert {"qwen3_8_flash_next_iq2_xs", "qwen4_max_deep_afk"} <= ids


def test_strata_managed_subprocess_lifecycle_and_api_routes(tmp_path):
    import socket
    import sys

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    fake_native = tmp_path / "model-trunk40.gguf"
    fake_native.write_bytes(b"GGUF" + b"\x00" * 64)
    profile = tmp_path / "qwen4-35b-a3b-iq3s.json"
    profile.write_text(
        json.dumps(
            {
                "exe": "component:strata-q4-lite",
                "model_name": "qwen4-35b-a3b-iq3s",
                "arch": "qwen4exp_q4_lite",
                "args": ["--native", str(fake_native), "--max-context", "16384"],
            }
        ),
        encoding="utf-8",
    )

    fake_strata = tmp_path / "strata"
    fake_strata.write_text(
        f"#!{sys.executable}\n"
        + r"""
import argparse, json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

parser = argparse.ArgumentParser()
parser.add_argument("cmd")
parser.add_argument("--profile", required=True)
parser.add_argument("--host", default="127.0.0.1")
parser.add_argument("--port", type=int, default=8082)
parser.add_argument("--quiet", action="store_true")
args, _ = parser.parse_known_args()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/v1/models":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Strata-Version", "0.1.77-test")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {"object": "list", "data": [{"id": "qwen4-35b-a3b-iq3s", "object": "model"}]}
                ).encode()
            )
            return
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok","loaded":true}')
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, *a):
        pass


HTTPServer((args.host, args.port), Handler).serve_forever()
""",
        encoding="utf-8",
    )
    fake_strata.chmod(0o700)

    runtime = RuntimeConfig(
        data_dir=tmp_path / "data",
        ollama_enabled=False,
        strata_enabled=True,
        strata_url=f"http://127.0.0.1:{port}/v1",
        strata_binary=fake_strata,
        strata_profile=profile,
        strata_port=port,
    )
    app = create_app(runtime)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        st0 = client.get("/api/v1/text/strata/status")
        assert st0.status_code == 200
        assert st0.json()["installed"] is True
        assert st0.json()["running"] is False

        started = client.post("/api/v1/text/strata/start", json={})
        assert started.status_code == 200
        body = started.json()
        assert body["running"] is True
        assert body["available"] is True
        assert body["model_name"] == "qwen4-35b-a3b-iq3s"
        assert body["context_size"] == 16384
        assert body["model_id"]

        models = client.get("/api/v1/text/models").json()
        strata_model = next(m for m in models if m["backend"] == "strata")
        assert strata_model["location"] == "qwen4-35b-a3b-iq3s"
        assert strata_model["metadata"]["context_length"] == 16384

        stopped = client.post("/api/v1/text/strata/stop")
        assert stopped.status_code == 200
        assert stopped.json()["running"] is False


def test_strata_dynamic_max_context_sync_reload_and_oom_rollback(tmp_path):
    import socket
    import sys

    from omnicore.text.strata import discover_strata_profiles

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    fake_native = tmp_path / "model-trunk40.gguf"
    fake_native.write_bytes(b"GGUF" + b"\x00" * 64)

    # Profile without --max-context falls back to 16384; explicit --max-context is parsed.
    # Helper JSONs (*.choices.json, *.tune.json) must be ignored.
    launch_dir = tmp_path / "launch"
    launch_dir.mkdir()
    (launch_dir / "qwen4-35b-a3b-iq3s.choices.json").write_text(
        json.dumps({"model_name": "should-ignore-choices", "args": []}), encoding="utf-8"
    )
    (launch_dir / "qwen4-35b-a3b-iq3s.tune.json").write_text(
        json.dumps({"model_name": "should-ignore-tune", "args": []}), encoding="utf-8"
    )
    default_prof = launch_dir / "plain.json"
    default_prof.write_text(
        json.dumps(
            {
                "exe": "component:strata-engine",
                "model_name": "plain-model",
                "args": ["--native", str(fake_native)],
            }
        ),
        encoding="utf-8",
    )
    qwen_prof = launch_dir / "qwen4-35b-a3b-iq3s.json"
    qwen_prof.write_text(
        json.dumps(
            {
                "exe": "component:strata-q4-lite",
                "model_name": "qwen4-35b-a3b-iq3s",
                "arch": "qwen4exp_q4_lite",
                "args": ["--native", str(fake_native), "--max-context", "16384"],
                "args_written": ["--native", str(fake_native), "--max-context", "16384"],
            }
        ),
        encoding="utf-8",
    )

    discovered = discover_strata_profiles((launch_dir,))
    assert len(discovered) == 2
    assert discovered[0]["model_name"] == "qwen4-35b-a3b-iq3s"
    assert discovered[0]["context_length"] == 16384
    assert discovered[0]["max_context_length"] == 32768
    assert discovered[1]["model_name"] == "plain-model"
    assert discovered[1]["context_length"] == 16384
    assert discovered[1]["max_context_length"] == 262144

    # Fake Strata reads --max-context from the profile JSON, reports it in /v1/models,
    # and simulates CUDA OOM when --max-context > 65536.
    fake_strata = tmp_path / "strata"
    fake_strata.write_text(
        f"#!{sys.executable}\n"
        + r"""
import argparse, json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("cmd")
parser.add_argument("--profile", required=True)
parser.add_argument("--host", default="127.0.0.1")
parser.add_argument("--port", type=int, default=8082)
parser.add_argument("--quiet", action="store_true")
args, _ = parser.parse_known_args()

prof = json.loads(Path(args.profile).read_text(encoding="utf-8"))
prof_args = [str(a) for a in prof.get("args", [])]
ctx = 16384
for i, tok in enumerate(prof_args):
    if tok == "--max-context" and i + 1 < len(prof_args):
        ctx = int(prof_args[i + 1])

if ctx > 65536:
    if ctx == 131072:
        ctx = 32768
    else:
        sys.stderr.write(f"fatal: CUDA error: out of memory allocating KV cache for {ctx}\n")
        sys.stderr.flush()
        sys.exit(1)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/v1/models":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Strata-Version", "0.1.77-test")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "object": "list",
                        "data": [
                            {
                                "id": "qwen4-35b-a3b-iq3s",
                                "object": "model",
                                "context_length": ctx,
                                "max_model_len": ctx,
                            }
                        ],
                    }
                ).encode()
            )
            return
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok", "max_context": ctx}).encode())
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, *a):
        pass


HTTPServer((args.host, args.port), Handler).serve_forever()
""",
        encoding="utf-8",
    )
    fake_strata.chmod(0o700)

    runtime = RuntimeConfig(
        data_dir=tmp_path / "data",
        ollama_enabled=False,
        strata_enabled=True,
        strata_url=f"http://127.0.0.1:{port}/v1",
        strata_binary=fake_strata,
        strata_profile=qwen_prof,
        strata_port=port,
    )
    app = create_app(runtime)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        # 1) Initial start uses 16384 from profile JSON and caps q4_lite max_context_length at 32768
        st1 = client.post("/api/v1/text/strata/start", json={}).json()
        assert st1["running"] is True
        assert st1["context_length"] == 16384
        assert st1["context_size"] == 16384
        assert st1["max_context_length"] == 32768
        first_pid = st1["pid"]
        strata_model_id = st1["model_id"]

        # 2) Dynamic switch to 32768 updates launch JSON, restarts Strata, and updates text_models
        st2 = client.post("/api/v1/text/strata/start", json={"max_context": 32768}).json()
        assert st2["running"] is True
        assert st2["context_length"] == 32768
        assert st2["context_size"] == 32768
        assert st2["max_context_length"] == 32768
        assert st2["pid"] != first_pid
        disk_prof = json.loads(qwen_prof.read_text(encoding="utf-8"))
        assert disk_prof["args"][disk_prof["args"].index("--max-context") + 1] == "32768"
        assert (
            disk_prof["args_written"][disk_prof["args_written"].index("--max-context") + 1]
            == "32768"
        )
        models = client.get("/api/v1/text/models").json()
        rec = next(m for m in models if m["id"] == strata_model_id)
        assert rec["metadata"]["context_length"] == 32768
        assert rec["metadata"]["max_context_length"] == 32768

        # 3) Oversized context (>65536) returns 503 out_of_memory and rolls back JSON to 32768
        oom = client.post("/api/v1/text/strata/start", json={"max_context": 81920})
        assert oom.status_code == 503
        assert oom.json()["error"]["code"] == "out_of_memory"
        disk_after_oom = json.loads(qwen_prof.read_text(encoding="utf-8"))
        assert disk_after_oom["args"][disk_after_oom["args"].index("--max-context") + 1] == "32768"

        # 3b) Requesting 131072 when q4_lite clamps to 32768 reports context_clamped=True
        clamped = client.post("/api/v1/text/strata/start", json={"max_context": 131072})
        assert clamped.status_code == 200
        assert clamped.json()["context_length"] == 32768
        assert clamped.json()["context_clamped"] is True
        assert clamped.json()["requested_context_length"] == 131072
        disk_after_clamp = json.loads(qwen_prof.read_text(encoding="utf-8"))
        assert (
            disk_after_clamp["args"][disk_after_clamp["args"].index("--max-context") + 1] == "32768"
        )

        # 4) Loading via /models/{id}/load with context_size=8192 also updates profile & metadata
        loaded = client.post(
            f"/api/v1/text/models/{strata_model_id}/load",
            json={"context_size": 8192, "device": "auto"},
        )
        assert loaded.status_code == 200
        assert loaded.json()["metadata"]["context_length"] == 8192

        # 5) Stop, edit launch JSON externally to 49152, verify /strata/status syncs text_models
        assert client.post("/api/v1/text/strata/stop").status_code == 200
        disk_manual = json.loads(qwen_prof.read_text(encoding="utf-8"))
        disk_manual["args"][disk_manual["args"].index("--max-context") + 1] = "49152"
        qwen_prof.write_text(json.dumps(disk_manual), encoding="utf-8")

        st_synced = client.get("/api/v1/text/strata/status").json()
        assert st_synced["context_length"] == 49152
        rec_synced = client.get(f"/api/v1/text/models/{strata_model_id}").json()
        assert rec_synced["metadata"]["context_length"] == 49152


def test_strata_start_rejects_untrusted_profile_path_without_rewriting_file(tmp_path):
    import sys

    from fastapi.testclient import TestClient

    from omnicore.app import create_app
    from omnicore.config import RuntimeConfig

    victim = tmp_path / "victim.json"
    original_content = json.dumps({"keep": True, "args": ["--untouched"]})
    victim.write_text(original_content, encoding="utf-8")

    fake_strata = tmp_path / "strata"
    fake_strata.write_text(f"#!{sys.executable}\nimport sys; sys.exit(0)\n", encoding="utf-8")
    fake_strata.chmod(0o700)

    runtime = RuntimeConfig(
        data_dir=tmp_path / "data",
        ollama_enabled=False,
        strata_enabled=True,
        strata_binary=fake_strata,
    )
    with TestClient(create_app(runtime), base_url="http://127.0.0.1") as client:
        resp = client.post(
            "/api/v1/text/strata/start",
            json={"profile_path": str(victim), "max_context": 32768},
        )
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "invalid_path"
        assert victim.read_text(encoding="utf-8") == original_content

        link = tmp_path / "link.json"
        link.symlink_to(victim)
        resp_link = client.post(
            "/api/v1/text/strata/start",
            json={"profile_path": str(link), "max_context": 32768},
        )
        assert resp_link.status_code == 403
        assert resp_link.json()["error"]["code"] == "invalid_path"
        assert victim.read_text(encoding="utf-8") == original_content
