"""Managed local llama-server engine (OpenAI-compatible /v1 API) optimized for MoE GGUF models."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import Field, field_validator

from omnicore.config import is_loopback
from omnicore.schemas import BackendInfo, Capability, ResourceUsage, WireModel
from omnicore.text import nvidia
from omnicore.text.gguf import read_gguf
from omnicore.text.offload import is_cuda_oom_log, is_unsupported_architecture_log
from omnicore.text.reasoning import normalize_stream, sse_data
from omnicore.text.strata import MIN_VRAM_RESERVE_MB, normalize_strata_base_url
from omnicore.text.types import EngineModel, GenerationParameters, TextChunk, TextError, TextMessage

DEFAULT_LLAMA_SERVER_HOST = "127.0.0.1"
DEFAULT_LLAMA_SERVER_PORT = 8081
DEFAULT_LLAMA_SERVER_URL = f"http://{DEFAULT_LLAMA_SERVER_HOST}:{DEFAULT_LLAMA_SERVER_PORT}/v1"
DEFAULT_LLAMA_SERVER_GPU_LAYERS = 99
DEFAULT_LLAMA_SERVER_CONTEXT = 65536
DEFAULT_LLAMA_SERVER_KV_QUANT: Literal["f16", "q8_0", "q4_0", "q4_1", "q5_0", "q5_1"] = "q4_0"
DEFAULT_LLAMA_SERVER_FLASH_ATTN: Literal["on", "off", "auto"] = "on"
DEFAULT_LLAMA_SERVER_PARALLEL = 1
DEFAULT_LLAMA_SERVER_VRAM_BUDGET_BYTES = 8 * 1024**3
_MIN_REAL_GGUF_SIZE_BYTES = 64 * 1024**2

_MOE_NAME_PATTERNS = (
    re.compile(r"(?:^|[-_.])a\d+(?:\.\d+)?b(?:$|[-_.])", re.IGNORECASE),
    re.compile(r"(?:^|[-_.])moe(?:$|[-_.])", re.IGNORECASE),
    re.compile(r"(?:^|[-_.])\d+x\d+(?:\.\d+)?b(?:$|[-_.])", re.IGNORECASE),
    re.compile(r"(?:mixtral|deepseek[-_]?v[23]|qwen\d+.*[-_.]a\d+(?:\.\d+)?b)", re.IGNORECASE),
)
_TOTAL_PARAMS_B_PATTERN = re.compile(
    r"(?:^|[-_.])(?<!a)(\d+(?:\.\d+)?)b(?:$|[-_.])", re.IGNORECASE
)
_EXPERT_MULT_PARAMS_PATTERN = re.compile(
    r"(?:^|[-_.])(\d+)x(\d+(?:\.\d+)?)b(?:$|[-_.])", re.IGNORECASE
)

KvCacheQuant = Literal["f16", "q8_0", "q4_0", "q4_1", "q5_0", "q5_1"]
FlashAttnMode = Literal["on", "off", "auto"]


def resolve_llama_server_binary(binary: str | Path | None = None) -> Path:
    """Resolve the llama-server executable path.

    Defaults to ``llama-server`` on ``PATH`` or ``~/.local/bin/llama-server``,
    falling back to the literal ``llama-server`` command name when neither exists yet.
    """
    if binary is not None:
        raw = str(binary).strip()
        if raw:
            candidate = Path(raw).expanduser()
            # Explicit path (contains a separator or is absolute).
            if candidate.is_absolute() or len(candidate.parts) > 1:
                return candidate.absolute()
            found = shutil.which(raw)
            if found:
                return Path(found).absolute()
            if raw == "llama-server":
                local_bin = Path.home() / ".local" / "bin" / "llama-server"
                if local_bin.is_file():
                    return local_bin.absolute()
            return Path(raw)

    found = shutil.which("llama-server")
    if found:
        return Path(found).absolute()
    local_bin = Path.home() / ".local" / "bin" / "llama-server"
    if local_bin.is_file():
        return local_bin.absolute()
    return Path("llama-server")


def _read_gguf_expert_count(path: Path) -> int | None:
    """Read ``*.expert_count`` from a GGUF header without loading tensors."""
    try:
        if not path.is_file() or path.stat().st_size < 64:
            return None
        with path.open("rb") as stream:
            info = read_gguf(stream)
    except Exception:
        return None
    meta = info.get("metadata", {}) if isinstance(info, dict) else {}
    if not isinstance(meta, dict):
        return None
    for key, val in meta.items():
        if (
            isinstance(key, str)
            and key.endswith(".expert_count")
            and isinstance(val, int)
            and not isinstance(val, bool)
            and val > 0
        ):
            return val
    return None


def is_moe_model(model_path: str | Path) -> bool:
    """Return True if a GGUF model is a Mixture-of-Experts architecture."""
    path = Path(model_path).expanduser()
    experts = _read_gguf_expert_count(path)
    if experts is not None:
        return experts > 1
    name = path.name or str(model_path)
    return any(pattern.search(name) for pattern in _MOE_NAME_PATTERNS)


def _estimate_model_size_bytes(model_path: str | Path) -> int | None:
    """Return real file size on disk, or a conservative size estimate from filename."""
    path = Path(model_path).expanduser()
    with suppress(OSError):
        if path.is_file():
            size = path.stat().st_size
            if size >= _MIN_REAL_GGUF_SIZE_BYTES:
                return size
    name = path.name or str(model_path)
    mult = _EXPERT_MULT_PARAMS_PATTERN.search(name)
    if mult:
        total_b = float(mult.group(1)) * float(mult.group(2))
        return int(total_b * 0.55 * 1024**3)
    param_matches = [float(m.group(1)) for m in _TOTAL_PARAMS_B_PATTERN.finditer(name)]
    if param_matches:
        total_b = max(param_matches)
        return int(total_b * 0.55 * 1024**3)
    return None


def should_enable_cpu_moe(
    model_path: str | Path,
    *,
    vram_budget_bytes: int = DEFAULT_LLAMA_SERVER_VRAM_BUDGET_BYTES,
    cpu_moe: bool | None = None,
) -> bool:
    """Decide whether ``--cpu-moe`` should be passed to ``llama-server``.

    - Explicit ``True`` or ``False`` always takes precedence.
    - When ``None`` (auto), enables ``--cpu-moe`` by default for MoE models whose
      estimated or on-disk footprint exceeds usable VRAM (budget minus 512 MB reserve).
    """
    if cpu_moe is not None:
        return bool(cpu_moe)
    if not is_moe_model(model_path):
        return False
    usable_vram = max(0, vram_budget_bytes - MIN_VRAM_RESERVE_MB * 1024**2)
    est_size = _estimate_model_size_bytes(model_path)
    if est_size is None:
        # Unknown MoE model size on an 8 GB workstation: enable --cpu-moe safely.
        return True
    return est_size > usable_vram


def llama_server_client_for(url: str, *, read_timeout: float | None = None) -> httpx.AsyncClient:
    """Create an AsyncClient for llama-server with read timeout disabled by default."""
    base, _ = normalize_strata_base_url(url)
    parsed = urlsplit(base)
    return httpx.AsyncClient(
        base_url=base,
        timeout=httpx.Timeout(connect=5.0, read=read_timeout, write=30.0, pool=None),
        trust_env=not is_loopback(parsed.hostname or ""),
        follow_redirects=False,
    )


class LlamaServerConfig(WireModel):
    """Configuration and command builder for a managed local ``llama-server`` process."""

    model_path: str = Field(min_length=1, max_length=4096)
    binary_path: str | None = Field(default=None, max_length=4096)
    host: str = Field(default=DEFAULT_LLAMA_SERVER_HOST, min_length=1, max_length=255)
    port: int = Field(default=DEFAULT_LLAMA_SERVER_PORT, ge=1, le=65535)
    gpu_layers: int = Field(default=DEFAULT_LLAMA_SERVER_GPU_LAYERS, ge=0, le=999)
    cpu_moe: bool | None = None
    context_size: int = Field(default=DEFAULT_LLAMA_SERVER_CONTEXT, ge=128, le=1_048_576)
    cache_type_k: KvCacheQuant = DEFAULT_LLAMA_SERVER_KV_QUANT
    cache_type_v: KvCacheQuant = DEFAULT_LLAMA_SERVER_KV_QUANT
    flash_attn: FlashAttnMode = DEFAULT_LLAMA_SERVER_FLASH_ATTN
    parallel: int = Field(default=DEFAULT_LLAMA_SERVER_PARALLEL, ge=1, le=64)
    no_mmap: bool = True
    vram_budget_bytes: int = Field(
        default=DEFAULT_LLAMA_SERVER_VRAM_BUDGET_BYTES,
        ge=MIN_VRAM_RESERVE_MB * 1024**2,
    )

    @field_validator("model_path", "binary_path", mode="before")
    @classmethod
    def _coerce_path(cls, value):
        if value is None:
            return None
        if isinstance(value, Path):
            return str(value)
        if isinstance(value, str):
            stripped = value.strip()
            return stripped if stripped else None
        return value

    @field_validator("host")
    @classmethod
    def _validate_host(cls, value: str) -> str:
        host = value.strip()
        if not host or any(char in host for char in "/*@?# \t\r\n"):
            raise ValueError("llama-server host must be a valid hostname or IP address")
        return host

    @property
    def base_url(self) -> str:
        formatted = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{formatted}:{self.port}"

    @property
    def endpoint_url(self) -> str:
        return f"{self.base_url}/v1"

    def resolved_binary(self) -> Path:
        return resolve_llama_server_binary(self.binary_path)

    def resolved_cpu_moe(self) -> bool:
        return should_enable_cpu_moe(
            self.model_path,
            vram_budget_bytes=self.vram_budget_bytes,
            cpu_moe=self.cpu_moe,
        )

    def to_server_args(self) -> list[str]:
        """Build deterministic ``llama-server`` CLI arguments for MoE/8 GB VRAM operation."""
        args = [
            "-m",
            str(Path(self.model_path).expanduser()),
            "-ngl",
            str(self.gpu_layers),
        ]
        if self.resolved_cpu_moe():
            args.append("--cpu-moe")
        args += [
            "-c",
            str(self.context_size),
            "-ctk",
            self.cache_type_k,
            "-ctv",
            self.cache_type_v,
            "-fa",
            self.flash_attn,
            "-np",
            str(self.parallel),
        ]
        if self.no_mmap:
            args.append("--no-mmap")
        args += [
            "--host",
            self.host,
            "--port",
            str(self.port),
        ]
        return args

    def build_command(self) -> list[str]:
        """Return the full argv list ``[binary, *args]`` for launching ``llama-server``."""
        return [str(self.resolved_binary()), *self.to_server_args()]

    def to_runtime_config(self) -> dict:
        """Return a serializable runtime configuration dictionary."""
        return {
            "backend": "llama-server",
            "endpoint_url": self.endpoint_url,
            "binary_path": str(self.resolved_binary()),
            "model_path": str(Path(self.model_path).expanduser()),
            "host": self.host,
            "port": self.port,
            "gpu_layers": self.gpu_layers,
            "cpu_moe": self.resolved_cpu_moe(),
            "context_size": self.context_size,
            "cache_type_k": self.cache_type_k,
            "cache_type_v": self.cache_type_v,
            "flash_attn": self.flash_attn,
            "parallel": self.parallel,
            "no_mmap": self.no_mmap,
            "read_timeout_seconds": None,
            "command": self.build_command(),
        }


class LlamaServerStatus(WireModel):
    """Read-only status payload for the managed local ``llama-server`` engine."""

    configured: bool
    running: bool
    available: bool
    endpoint_url: str
    version: str | None = None
    model_path: str | None = None
    binary_path: str | None = None
    cpu_moe: bool | None = None
    context_size: int | None = None
    cache_type_k: str | None = None
    cache_type_v: str | None = None
    command: list[str] = Field(default_factory=list)


class LlamaServerEngine:
    """Managed local ``llama-server`` engine over OpenAI-compatible HTTP (``/v1``)."""

    id = "llama-server"

    def __init__(
        self,
        config: LlamaServerConfig | None = None,
        *,
        url: str | None = None,
        client: httpx.AsyncClient | None = None,
        timeout: float | None = None,
        startup_timeout: float = 180.0,
    ):
        self.config: LlamaServerConfig | None = config
        target_url = (
            url
            if url is not None
            else config.endpoint_url
            if config is not None
            else DEFAULT_LLAMA_SERVER_URL
        )
        self.base_url, self.endpoint_url = normalize_strata_base_url(target_url)
        self._injected_client = client is not None
        self.client = client or llama_server_client_for(self.base_url, read_timeout=timeout)
        self._read_timeout = timeout
        self.startup_timeout = startup_timeout
        self.process: asyncio.subprocess.Process | None = None
        self._active_config: LlamaServerConfig | None = None
        self._streams: set[httpx.Response] = set()
        self._lock = asyncio.Lock()
        self._log = None
        self._last_startup_log: str = ""
        self.version: str | None = None

    @property
    def is_running(self) -> bool:
        return self.process is not None and self.process.returncode is None

    def build_command(self, config: LlamaServerConfig | None = None) -> list[str]:
        cfg = config or self.config
        if cfg is None:
            raise TextError("model_required", 422)
        return cfg.build_command()

    def _guarded_command(self, executable: Path, *arguments: str) -> list[str]:
        bootstrap = (
            [sys.executable, "--engine-guard"]
            if getattr(sys, "frozen", False)
            else [sys.executable, "-m", "omnicore.text.process_guard"]
        )
        return [
            *bootstrap,
            str(os.getpid()),
            str(executable),
            *arguments,
        ]

    async def start(self, config: LlamaServerConfig | None = None) -> BackendInfo:
        """Start (or reuse) the managed ``llama-server`` subprocess and wait for readiness."""
        async with self._lock:
            cfg = config or self.config
            if cfg is None:
                raise TextError("model_required", 422)
            if self.is_running and self._active_config == cfg:
                info = await self.probe()
                if info.available:
                    return info

            await self._terminate_process()
            executable = cfg.resolved_binary()
            if not executable.is_file() or not os.access(executable, os.X_OK):
                raise TextError("engine_unavailable", 503)

            self.config = cfg
            new_base, new_endpoint = normalize_strata_base_url(cfg.endpoint_url)
            if not self._injected_client and new_base != self.base_url:
                await self.client.aclose()
                self.base_url, self.endpoint_url = new_base, new_endpoint
                self.client = llama_server_client_for(
                    self.base_url, read_timeout=self._read_timeout
                )
            else:
                self.base_url, self.endpoint_url = new_base, new_endpoint

            args = cfg.to_server_args()
            try:
                self._last_startup_log = ""
                self._log = tempfile.TemporaryFile()
                self.process = await asyncio.create_subprocess_exec(
                    *self._guarded_command(executable, *args),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=self._log,
                    start_new_session=True,
                )
                async with asyncio.timeout(self.startup_timeout):
                    while self.process.returncode is None:
                        try:
                            response = await self.client.get("/health", timeout=1)
                            if response.status_code == 200:
                                self._active_config = cfg
                                self.version = (
                                    response.headers.get("server") or "llama-server-v1"
                                )
                                return BackendInfo(
                                    id=self.id,
                                    version=self.version,
                                    available=True,
                                    capabilities=[Capability.TEXT],
                                )
                        except httpx.HTTPError:
                            pass
                        await asyncio.sleep(0.1)
                self._log.seek(0, 2)
                size = self._log.tell()
                self._log.seek(max(0, size - 32768))
                raw_log = self._log.read()
                self._last_startup_log = raw_log.decode("utf-8", errors="replace")
                if is_unsupported_architecture_log(raw_log):
                    code, status = "unsupported_architecture", 422
                elif is_cuda_oom_log(raw_log):
                    code, status = "out_of_memory", 503
                else:
                    code, status = "model_load_failed", 502
                await self._terminate_process()
                raise TextError(code, status)
            except (OSError, TimeoutError):
                await self._terminate_process()
                raise TextError("model_load_failed", 502) from None
            except BaseException:
                await self._terminate_process()
                raise

    async def probe(self) -> BackendInfo:
        try:
            response = await self.client.get("/health", timeout=2)
            if response.status_code == 404:
                response = await self.client.get("/v1/models", timeout=2)
            response.raise_for_status()
            version = response.headers.get("server")
            if not version:
                try:
                    payload = response.json()
                    if isinstance(payload, dict) and payload.get("version"):
                        version = str(payload["version"])
                except ValueError:
                    pass
            self.version = version or "llama-server-v1"
            return BackendInfo(
                id=self.id,
                version=self.version,
                available=True,
                capabilities=[Capability.TEXT],
            )
        except (httpx.HTTPError, ValueError, KeyError):
            return BackendInfo(id=self.id, available=False)

    async def status(self) -> LlamaServerStatus:
        info = await self.probe()
        cfg = self._active_config or self.config
        return LlamaServerStatus(
            configured=cfg is not None,
            running=self.is_running,
            available=info.available,
            endpoint_url=self.endpoint_url,
            version=info.version,
            model_path=cfg.model_path if cfg else None,
            binary_path=str(cfg.resolved_binary()) if cfg else None,
            cpu_moe=cfg.resolved_cpu_moe() if cfg else None,
            context_size=cfg.context_size if cfg else None,
            cache_type_k=cfg.cache_type_k if cfg else None,
            cache_type_v=cfg.cache_type_v if cfg else None,
            command=cfg.build_command() if cfg else [],
        )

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
        from omnicore.text.engines import engine_error, openai_chunk

        body: dict = {
            "model": model,
            "messages": [item.model_dump() for item in messages],
            "stream": True,
            "temperature": parameters.temperature,
            "top_p": parameters.top_p,
            "top_k": parameters.top_k,
            "repeat_penalty": parameters.repeat_penalty,
            "stream_options": {"include_usage": True},
            "chat_template_kwargs": {"enable_thinking": parameters.thinking},
            "reasoning_format": "deepseek",
            **({"reasoning_effort": "none"} if not parameters.thinking else {}),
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

    async def cancel(self) -> None:
        for response in list(self._streams):
            await response.aclose()

    async def unload(self, model: str | None = None) -> None:
        """Cancel active streams without tearing down the persistent managed server."""
        await self.cancel()

    async def _terminate_process(self) -> None:
        await self.cancel()
        process, self.process = self.process, None
        self._active_config = None
        if process and process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
        if self._log:
            self._log.close()
            self._log = None

    async def stop_process(self) -> None:
        """Stop the managed ``llama-server`` subprocess while keeping the HTTP client open."""
        async with self._lock:
            await self._terminate_process()

    async def resources(self) -> ResourceUsage:
        ram = None
        if self.is_running and self.process is not None:
            with suppress(OSError, ValueError):
                for line in Path(f"/proc/{self.process.pid}/status").read_text().splitlines():
                    if line.startswith("VmRSS:"):
                        ram = int(line.split()[1]) * 1024
            vram = await nvidia.process_memory(self.process.pid)
            return ResourceUsage(ram_bytes=ram, vram_bytes=vram)
        return ResourceUsage()

    async def stop(self) -> None:
        await self.stop_process()
        await self.client.aclose()
