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
    assert fast.max_context_length == 81920
    assert fast.vram_reserve_mb == 512

    deep = presets["qwen4_max_deep_afk"]
    assert deep.kv_cache_quantization == "q4_0"
    assert deep.vram_reserve_mb == 512
    assert deep.context_length == 32768
    assert deep.thinking is True

    # Configurable up to 81920 context length.
    expanded = build_strata_preset("qwen3_8_flash_next_iq2_xs", context_length=81920)
    assert expanded.context_length == 81920
    args = expanded.to_server_args(port=8089)
    assert "--ctx-size" in args and "81920" in args
    assert "--kv-cache-quant" in args and "q4_0" in args
    assert "--vram-reserve-mb" in args and "512" in args
    assert "--speculative-decoding" in args and "D-Flash" in args
    assert "--speculative-mode" in args and "DF2" in args

    params = expanded.to_generation_parameters()
    assert params.context_size == 81920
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
    clamped = build_strata_preset(
        "qwen4_max_deep_afk", vram_reserve_mb=128, clamp_vram_floor=True
    )
    assert clamped.vram_reserve_mb == MIN_VRAM_RESERVE_MB
    assert clamped.to_runtime_config()["vram_reserve_mb"] == 512

    # Rejects context length above 81920 ceiling.
    with pytest.raises(ValidationError):
        build_strata_preset("qwen3_8_flash_next_iq2_xs", context_length=131072)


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
