"""Strata local inference backend and 8 GB VRAM workstation presets."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import Field, field_validator, model_validator

from omnicore.config import is_loopback
from omnicore.schemas import BackendInfo, Capability, ResourceUsage, WireModel
from omnicore.text.reasoning import normalize_stream, sse_data
from omnicore.text.types import EngineModel, GenerationParameters, TextChunk, TextError, TextMessage

MIN_VRAM_RESERVE_MB = 512
DEFAULT_STRATA_URL = "http://127.0.0.1:8081/v1"
DEFAULT_STRATA_CONTEXT = 32768
MAX_STRATA_CONTEXT = 81920
HARDWARE_TARGET_PROFILE = "8GB VRAM (discrete display GPU, no iGPU) + 32GB DDR5 + NVMe"


def normalize_strata_base_url(url: str) -> tuple[str, str]:
    """Validate a Strata HTTP(S) URL and return (origin_base_url, v1_endpoint_url)."""
    raw = (url or "").strip().rstrip("/")
    parsed = urlsplit(raw)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Strata URL must be an HTTP(S) address without credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("Strata URL must not contain a query or fragment")
    path = parsed.path.rstrip("/")
    if path.endswith("/v1"):
        base_path = path[:-3].rstrip("/")
    else:
        base_path = path
    base = f"{parsed.scheme}://{parsed.netloc}{base_path}".rstrip("/")
    return base, f"{base}/v1"


def strata_client_for(url: str, *, read_timeout: float | None = None) -> httpx.AsyncClient:
    """Create an AsyncClient for Strata with read/stream timeout disabled by default."""
    base, _ = normalize_strata_base_url(url)
    parsed = urlsplit(base)
    return httpx.AsyncClient(
        base_url=base,
        timeout=httpx.Timeout(connect=5.0, read=read_timeout, write=30.0, pool=None),
        trust_env=not is_loopback(parsed.hostname or ""),
        follow_redirects=False,
    )


class StrataPresetConfig(WireModel):
    """Hardware-tuned Strata preset for an 8 GB display GPU + 32 GB DDR5 workstation."""

    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=160)
    model: str = Field(min_length=1, max_length=160)
    quantization: str | None = Field(default=None, max_length=32)
    role: Literal["fast_daily", "deep_afk_reasoning"]
    speculative_enabled: bool = False
    speculative_decoding: str | None = Field(default=None, max_length=64)
    speculative_mode: str | None = Field(default=None, max_length=32)
    kv_cache_quantization: Literal["q4_0", "q8_0", "f16"] = "q4_0"
    context_length: int = Field(default=DEFAULT_STRATA_CONTEXT, ge=128, le=MAX_STRATA_CONTEXT)
    max_context_length: int = Field(default=MAX_STRATA_CONTEXT, ge=128, le=1_048_576)
    vram_reserve_mb: int = Field(default=MIN_VRAM_RESERVE_MB, ge=MIN_VRAM_RESERVE_MB)
    thinking: bool = False
    hardware_target: str = HARDWARE_TARGET_PROFILE

    @field_validator("vram_reserve_mb")
    @classmethod
    def _enforce_vram_floor(cls, value: int) -> int:
        if value < MIN_VRAM_RESERVE_MB:
            raise ValueError(
                f"vram_reserve_mb must be >= {MIN_VRAM_RESERVE_MB} MB to keep the desktop "
                "compositor safe on a display GPU"
            )
        return value

    @model_validator(mode="after")
    def _validate_context_bounds(self) -> StrataPresetConfig:
        if self.context_length > self.max_context_length:
            raise ValueError(
                f"context_length ({self.context_length}) exceeds preset maximum "
                f"({self.max_context_length})"
            )
        return self

    def to_generation_parameters(self, **overrides) -> GenerationParameters:
        """Convert this preset into OmniCore GenerationParameters."""
        payload = {
            "context_size": self.context_length,
            "cache_type_k": self.kv_cache_quantization,
            "cache_type_v": self.kv_cache_quantization,
            "thinking": self.thinking,
            "device": "auto",
            "gpu_offload_mode": "auto",
            "max_tokens": None,
        }
        payload.update(overrides)
        return GenerationParameters.model_validate(payload)

    def to_server_args(self, *, host: str = "127.0.0.1", port: int = 8081) -> list[str]:
        """Build deterministic Strata server CLI arguments with VRAM floor enforced."""
        reserve_mb = max(MIN_VRAM_RESERVE_MB, self.vram_reserve_mb)
        args = [
            "--host",
            host,
            "--port",
            str(port),
            "--model",
            self.model,
            "--ctx-size",
            str(self.context_length),
            "--kv-cache-quant",
            self.kv_cache_quantization,
            "--vram-reserve-mb",
            str(reserve_mb),
        ]
        if self.quantization:
            args += ["--quant", self.quantization]
        if self.speculative_enabled:
            if self.speculative_decoding:
                args += ["--speculative-decoding", self.speculative_decoding]
            if self.speculative_mode:
                args += ["--speculative-mode", self.speculative_mode]
        return args

    def to_runtime_config(self, *, endpoint_url: str = DEFAULT_STRATA_URL) -> dict:
        """Return a serializable Strata runtime configuration dictionary."""
        _, normalized_v1 = normalize_strata_base_url(endpoint_url)
        reserve_mb = max(MIN_VRAM_RESERVE_MB, self.vram_reserve_mb)
        return {
            "backend": "strata",
            "endpoint_url": normalized_v1,
            "preset_id": self.id,
            "name": self.name,
            "model": self.model,
            "quantization": self.quantization,
            "role": self.role,
            "speculative_decoding": {
                "enabled": self.speculative_enabled,
                "algorithm": self.speculative_decoding,
                "mode": self.speculative_mode,
            },
            "kv_cache_quantization": self.kv_cache_quantization,
            "context_length": self.context_length,
            "max_context_length": self.max_context_length,
            "vram_reserve_mb": reserve_mb,
            "thinking": self.thinking,
            "read_timeout_seconds": None,
            "hardware_target": self.hardware_target,
        }


STRATA_PRESETS: dict[str, StrataPresetConfig] = {
    "qwen3_8_flash_next_iq2_xs": StrataPresetConfig(
        id="qwen3_8_flash_next_iq2_xs",
        name="Qwen 3.8 Flash Next (IQ2_XS) — Fast Daily / Iteration",
        model="Qwen3.8-Flash-Next-IQ2_XS",
        quantization="IQ2_XS",
        role="fast_daily",
        speculative_enabled=True,
        speculative_decoding="D-Flash",
        speculative_mode="DF2",
        kv_cache_quantization="q4_0",
        context_length=32768,
        max_context_length=81920,
        vram_reserve_mb=MIN_VRAM_RESERVE_MB,
        thinking=False,
    ),
    "qwen4_max_deep_afk": StrataPresetConfig(
        id="qwen4_max_deep_afk",
        name="Qwen 4 Max — Deep AFK Reasoning",
        model="Qwen4-Max",
        quantization=None,
        role="deep_afk_reasoning",
        speculative_enabled=False,
        speculative_decoding=None,
        speculative_mode=None,
        kv_cache_quantization="q4_0",
        context_length=32768,
        max_context_length=81920,
        vram_reserve_mb=MIN_VRAM_RESERVE_MB,
        thinking=True,
    ),
}

_PRESET_ALIASES: dict[str, str] = {
    "fast": "qwen3_8_flash_next_iq2_xs",
    "daily": "qwen3_8_flash_next_iq2_xs",
    "fast_daily": "qwen3_8_flash_next_iq2_xs",
    "qwen3.8-flash-next": "qwen3_8_flash_next_iq2_xs",
    "qwen3.8-flash-next-iq2_xs": "qwen3_8_flash_next_iq2_xs",
    "deep": "qwen4_max_deep_afk",
    "afk": "qwen4_max_deep_afk",
    "deep_afk_reasoning": "qwen4_max_deep_afk",
    "qwen4-max": "qwen4_max_deep_afk",
}


def list_strata_presets() -> list[StrataPresetConfig]:
    """Return all built-in hardware-tuned Strata preset profiles."""
    return [preset.model_copy(deep=True) for preset in STRATA_PRESETS.values()]


def build_strata_preset(
    preset_id: str,
    *,
    context_length: int | None = None,
    vram_reserve_mb: int | None = None,
    model: str | None = None,
    clamp_vram_floor: bool = False,
) -> StrataPresetConfig:
    """Resolve and validate a Strata preset with optional overrides.

    Enforces ``vram_reserve_mb >= 512`` strictly: raises ``ValueError`` by default
    when a smaller value is supplied, or clamps up to 512 MB if ``clamp_vram_floor=True``.
    """
    key = _PRESET_ALIASES.get(preset_id.strip().lower(), preset_id.strip())
    base = STRATA_PRESETS.get(key)
    if base is None:
        raise ValueError(f"Unknown Strata preset: {preset_id!r}")
    data = base.model_dump()
    if context_length is not None:
        data["context_length"] = context_length
    if vram_reserve_mb is not None:
        if clamp_vram_floor:
            data["vram_reserve_mb"] = max(MIN_VRAM_RESERVE_MB, int(vram_reserve_mb))
        else:
            data["vram_reserve_mb"] = int(vram_reserve_mb)
    if model is not None and model.strip():
        data["model"] = model.strip()
    return StrataPresetConfig.model_validate(data)


def _anthropic_chunk(event: dict) -> TextChunk | None:
    """Parse an Anthropic /v1/messages SSE JSON payload into a TextChunk."""
    if not isinstance(event, dict):
        raise TextError("engine_invalid_response", 502)
    kind = event.get("type")
    if kind == "error":
        raise TextError("engine_rejected_request", 502)
    if kind == "content_block_delta":
        delta = event.get("delta") or {}
        if not isinstance(delta, dict):
            return None
        delta_type = delta.get("type")
        if delta_type == "text_delta":
            return TextChunk(content=str(delta.get("text") or ""))
        if delta_type == "thinking_delta":
            return TextChunk(reasoning_content=str(delta.get("thinking") or ""))
        return None
    if kind == "message_start":
        usage = (event.get("message") or {}).get("usage") or {}
        in_tok = usage.get("input_tokens")
        if isinstance(in_tok, int):
            return TextChunk(input_tokens=in_tok)
        return None
    if kind == "message_delta":
        delta = event.get("delta") or {}
        usage = event.get("usage") or {}
        stop_reason = delta.get("stop_reason")
        finish = (
            "stop"
            if stop_reason in {"end_turn", "stop_sequence"}
            else "length"
            if stop_reason == "max_tokens"
            else stop_reason
        )
        out_tok = usage.get("output_tokens")
        return TextChunk(
            output_tokens=out_tok if isinstance(out_tok, int) else None,
            finish_reason=finish,
        )
    return None


class StrataEngine:
    """Local Strata inference engine over OpenAI/Anthropic-compatible HTTP (/v1)."""

    id = "strata"

    def __init__(
        self,
        url: str = DEFAULT_STRATA_URL,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float | None = None,
        api_style: Literal["openai", "anthropic"] = "openai",
        preset: str | StrataPresetConfig | None = None,
    ):
        self.base_url, self.endpoint_url = normalize_strata_base_url(url)
        self.client = client or strata_client_for(self.base_url, read_timeout=timeout)
        self.api_style = api_style
        self.preset: StrataPresetConfig | None = (
            build_strata_preset(preset) if isinstance(preset, str) else preset
        )
        self._streams: set[httpx.Response] = set()
        self.version: str | None = None

    async def probe(self) -> BackendInfo:
        try:
            response = await self.client.get("/v1/models", timeout=2)
            if response.status_code == 404:
                response = await self.client.get("/health", timeout=2)
            response.raise_for_status()
            version = response.headers.get("x-strata-version")
            if not version:
                try:
                    payload = response.json()
                    if isinstance(payload, dict) and payload.get("version"):
                        version = str(payload["version"])
                except ValueError:
                    pass
            self.version = version or "strata-v1"
            return BackendInfo(
                id=self.id,
                version=self.version,
                available=True,
                capabilities=[Capability.TEXT],
            )
        except (httpx.HTTPError, ValueError, KeyError):
            return BackendInfo(id=self.id, available=False)

    async def capabilities(self, model: str) -> list[str]:
        return ["text-generation", "tool-calling"]

    async def models(self) -> list[EngineModel]:
        from omnicore.text.engines import engine_error

        try:
            response = await self.client.get("/v1/models", timeout=5)
            response.raise_for_status()
            payload = response.json()
            raw_items = (
                payload.get("data")
                if isinstance(payload, dict) and isinstance(payload.get("data"), list)
                else payload.get("models", [])
                if isinstance(payload, dict)
                else []
            )
            records: list[EngineModel] = []
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                name = item.get("id") or item.get("name")
                if not isinstance(name, str) or not name.strip():
                    continue
                caps = item.get("capabilities")
                if not isinstance(caps, list) or not caps:
                    caps = ["text-generation", "tool-calling"]
                records.append(
                    EngineModel(
                        name=name.strip(),
                        size_bytes=int(item.get("size_bytes") or item.get("size") or 0),
                        quantization=item.get("quantization"),
                        license=item.get("license"),
                        capabilities=[str(c) for c in caps],
                    )
                )
            return records
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise engine_error(exc) from None

    async def stream(
        self, model: str, messages: list[TextMessage], parameters: GenerationParameters
    ) -> AsyncIterator[TextChunk]:
        async for chunk in normalize_stream(self._stream(model, messages, parameters)):
            yield chunk

    async def _stream(
        self, model: str, messages: list[TextMessage], parameters: GenerationParameters
    ) -> AsyncIterator[TextChunk]:
        if self.api_style == "anthropic":
            async for chunk in self._stream_anthropic(model, messages, parameters):
                yield chunk
            return
        async for chunk in self._stream_openai(model, messages, parameters):
            yield chunk

    async def _stream_openai(
        self, model: str, messages: list[TextMessage], parameters: GenerationParameters
    ) -> AsyncIterator[TextChunk]:
        from omnicore.text.engines import engine_error, openai_chunk

        body: dict = {
            "model": model,
            "messages": [item.model_dump() for item in messages],
            "stream": True,
            "temperature": parameters.temperature,
            "top_p": parameters.top_p,
            "stream_options": {"include_usage": True},
        }
        if parameters.max_tokens is not None and parameters.max_tokens > 0:
            body["max_tokens"] = parameters.max_tokens
        if parameters.seed:
            body["seed"] = parameters.seed
        try:
            async with self.client.stream("POST", "/v1/chat/completions", json=body) as response:
                if response.is_error:
                    await response.aread()
                    response.raise_for_status()
                self._streams.add(response)
                try:
                    if response.headers.get("content-type", "").startswith("application/json"):
                        raw = bytearray()
                        async for part in response.aiter_bytes():
                            raw.extend(part)
                            if len(raw) > 2_000_000:
                                raise TextError("generation_limit_exceeded", 502)
                        yield openai_chunk(json.loads(raw))
                        return
                    finished = False
                    async for data in sse_data(response):
                        data = data.strip()
                        if data == "[DONE]":
                            return
                        chunk = openai_chunk(json.loads(data))
                        finished |= chunk.finish_reason is not None
                        yield chunk
                    if not finished:
                        raise TextError("engine_stream_interrupted", 502)
                finally:
                    self._streams.discard(response)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise engine_error(exc) from None

    async def _stream_anthropic(
        self, model: str, messages: list[TextMessage], parameters: GenerationParameters
    ) -> AsyncIterator[TextChunk]:
        from omnicore.text.engines import engine_error

        system_parts = [m.content for m in messages if m.role == "system"]
        chat_messages = [
            {"role": m.role, "content": m.content} for m in messages if m.role != "system"
        ]
        max_tokens = (
            parameters.max_tokens
            if parameters.max_tokens is not None and parameters.max_tokens > 0
            else 4096
        )
        body: dict = {
            "model": model,
            "messages": chat_messages,
            "max_tokens": max_tokens,
            "temperature": parameters.temperature,
            "top_p": parameters.top_p,
            "stream": True,
        }
        if system_parts:
            body["system"] = "\n\n".join(system_parts)
        try:
            async with self.client.stream(
                "POST",
                "/v1/messages",
                json=body,
                headers={"anthropic-version": "2023-06-01"},
            ) as response:
                if response.is_error:
                    await response.aread()
                    response.raise_for_status()
                self._streams.add(response)
                try:
                    finished = False
                    async for data in sse_data(response):
                        data = data.strip()
                        if not data or data == "[DONE]":
                            continue
                        chunk = _anthropic_chunk(json.loads(data))
                        if chunk is not None:
                            finished |= chunk.finish_reason is not None
                            yield chunk
                    if not finished:
                        raise TextError("engine_stream_interrupted", 502)
                finally:
                    self._streams.discard(response)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise engine_error(exc) from None

    async def cancel(self) -> None:
        for response in list(self._streams):
            await response.aclose()

    async def unload(self, model: str | None = None) -> None:
        await self.cancel()

    async def resources(self) -> ResourceUsage:
        return ResourceUsage()

    async def stop(self) -> None:
        await self.cancel()
        await self.client.aclose()
