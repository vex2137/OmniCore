"""Managed local llama-server engine (OpenAI-compatible /v1 API) optimized for MoE GGUF models."""

from __future__ import annotations

import asyncio
import json
import logging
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
from omnicore.text.gguf import (
    discover_companion_draft,
    discover_companion_mmproj,
    discover_companion_small_draft,
    infer_draft_spec_type,
    read_gguf,
    total_gguf_size_bytes,
)
from omnicore.text.offload import (
    detect_p_core_topology,
    estimate_kv_cache_bytes,
    estimate_moe_cpu_layers,
    extract_error_diagnostic,
    inspect_gguf_layout,
    is_cuda_illegal_memory_access_log,
    is_cuda_oom_log,
    is_invalid_argument_log,
    is_unsupported_architecture_log,
    parse_startup_layers,
    recommended_batch_sizes,
    resolve_offload_mode,
    resolve_rope_yarn_params,
)
from omnicore.text.reasoning import normalize_stream, sse_data
from omnicore.text.strata import MIN_VRAM_RESERVE_MB, normalize_strata_base_url
from omnicore.text.types import EngineModel, GenerationParameters, TextChunk, TextError, TextMessage

logger = logging.getLogger(__name__)

DEFAULT_LLAMA_SERVER_HOST = "127.0.0.1"
DEFAULT_LLAMA_SERVER_PORT = 8081
DEFAULT_LLAMA_SERVER_URL = f"http://{DEFAULT_LLAMA_SERVER_HOST}:{DEFAULT_LLAMA_SERVER_PORT}/v1"
DEFAULT_LLAMA_SERVER_GPU_LAYERS = 99
DEFAULT_LLAMA_SERVER_CONTEXT = 16384
DEFAULT_LLAMA_SERVER_KV_QUANT: Literal["f16", "q8_0", "q4_0", "q4_1", "q5_0", "q5_1", "iq4_nl"] = (
    "q4_0"
)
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
_TOTAL_PARAMS_B_PATTERN = re.compile(r"(?:^|[-_.])(?<!a)(\d+(?:\.\d+)?)b(?:$|[-_.])", re.IGNORECASE)
_EXPERT_MULT_PARAMS_PATTERN = re.compile(
    r"(?:^|[-_.])(\d+)x(\d+(?:\.\d+)?)b(?:$|[-_.])", re.IGNORECASE
)

KvCacheQuant = Literal["f16", "q8_0", "q4_0", "q4_1", "q5_0", "q5_1", "iq4_nl"]
FlashAttnMode = Literal["on", "off", "auto"]
RopeScalingMode = Literal["auto", "none", "linear", "yarn"]
SpecType = Literal[
    "none",
    "auto",
    "draft-mtp",
    "draft-dflash",
    "draft-dflash2",
    "draft-simple",
    "ngram-simple",
    "ngram-mod",
]
DEFAULT_MOE_UBATCH_SIZE = 256
DEFAULT_NGRAM_MIN_TOKENS = 4
DEFAULT_NGRAM_MAX_TOKENS = 16
DEFAULT_NGRAM_MATCH_LENGTH = 24


def default_enable_mmproj_for_model(
    model_path: str | Path,
    *,
    layout: dict | None = None,
    free_vram_bytes: int | None = None,
    vram_budget_bytes: int = DEFAULT_LLAMA_SERVER_VRAM_BUDGET_BYTES,
) -> bool:
    """Return default ``enable_mmproj`` for a model when not explicitly toggled.

    - Large MoE models (> 6 GiB active weights) on <= 8.5 GiB VRAM GPUs default to ``False``
      (Fast / No-mmproj mode) so the ~1.3 GiB vision encoder does not crowd out MoE GPU layers.
    - Smaller dense VLMs (<= 9B / < 10 GiB) default to ``True``.
    """
    is_moe = is_moe_model(model_path)
    est_size = _estimate_model_size_bytes(model_path)
    if layout is not None and layout.get("shard1_size_bytes"):
        shard1 = int(layout["shard1_size_bytes"])
        if shard1 >= _MIN_REAL_GGUF_SIZE_BYTES:
            est_size = shard1
    budget = free_vram_bytes if (free_vram_bytes and free_vram_bytes > 0) else vram_budget_bytes
    if is_moe and budget <= int(8.5 * 1024**3):
        if est_size is None or est_size > 6 * 1024**3:
            return False
    return True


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
    """Return real file size on disk (summing multipart shards), or filename estimate."""
    path = Path(model_path).expanduser()
    with suppress(OSError):
        if path.is_file():
            size = total_gguf_size_bytes(path)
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


def safe_default_context_size(
    model_path: str | Path,
    *,
    vram_budget_bytes: int = DEFAULT_LLAMA_SERVER_VRAM_BUDGET_BYTES,
    free_vram_bytes: int | None = None,
) -> int:
    """Choose a VRAM-safe default context length for <=8 GB GPUs."""
    if free_vram_bytes is not None and free_vram_bytes < 5 * 1024**3:
        return 8192
    if vram_budget_bytes <= DEFAULT_LLAMA_SERVER_VRAM_BUDGET_BYTES and is_moe_model(model_path):
        return 16384
    return DEFAULT_LLAMA_SERVER_CONTEXT


def llama_server_client_for(url: str, *, read_timeout: float | None = None) -> httpx.AsyncClient:
    """Create an AsyncClient for llama-server with read timeout disabled by default."""
    base, _ = normalize_strata_base_url(url)
    parsed = urlsplit(base)
    return httpx.AsyncClient(
        base_url=base,
        timeout=httpx.Timeout(connect=10.0, read=read_timeout, write=30.0, pool=10.0),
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
    n_cpu_moe: int | None = Field(default=None, ge=0, le=512)
    override_tensors: list[str] = Field(default_factory=list)
    context_size: int = Field(default=DEFAULT_LLAMA_SERVER_CONTEXT, ge=128, le=1_048_576)
    batch_size: int | None = Field(default=None, ge=64, le=8192)
    ubatch_size: int | None = Field(default=None, ge=32, le=8192)
    cache_type_k: KvCacheQuant = DEFAULT_LLAMA_SERVER_KV_QUANT
    cache_type_v: KvCacheQuant = DEFAULT_LLAMA_SERVER_KV_QUANT
    kv_offload: bool | None = None
    rope_scaling: RopeScalingMode | None = None
    rope_scale: float | None = Field(default=None, gt=0.0, le=32.0)
    rope_freq_base: float | None = Field(default=None, gt=0.0)
    yarn_orig_ctx: int | None = Field(default=None, ge=512, le=1_048_576)
    flash_attn: FlashAttnMode = DEFAULT_LLAMA_SERVER_FLASH_ATTN
    flash_attention: bool | None = None
    threads: int | None = Field(default=None, ge=1, le=256)
    threads_batch: int | None = Field(default=None, ge=1, le=256)
    parallel: int = Field(default=DEFAULT_LLAMA_SERVER_PARALLEL, ge=1, le=64)
    no_mmap: bool = True
    enable_mmproj: bool | None = None
    mmproj_path: str | None = Field(default=None, max_length=4096)
    mmproj_offload: bool | None = None
    draft_model_path: str | None = Field(default=None, max_length=4096)
    spec_type: SpecType | None = None
    draft_gpu_layers: int | None = Field(default=None, ge=0, le=999)
    draft_max_tokens: int | None = Field(default=None, ge=1, le=64)
    ngram_min_tokens: int | None = Field(default=None, ge=1, le=128)
    ngram_max_tokens: int | None = Field(default=None, ge=1, le=256)
    ngram_match_length: int | None = Field(default=None, ge=1, le=256)
    draft_cache_type_k: KvCacheQuant | None = None
    draft_cache_type_v: KvCacheQuant | None = None
    vram_budget_bytes: int = Field(
        default=DEFAULT_LLAMA_SERVER_VRAM_BUDGET_BYTES,
        ge=MIN_VRAM_RESERVE_MB * 1024**2,
    )

    @field_validator("model_path", "binary_path", "mmproj_path", "draft_model_path", mode="before")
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

    def resolved_flash_attn(self) -> FlashAttnMode:
        if self.flash_attention is True:
            return "on"
        if self.flash_attention is False:
            return "off"
        if self.flash_attn != "on":
            return self.flash_attn
        if self.cache_type_v != "f16" or self.context_size >= 32768:
            return "on"
        return self.flash_attn

    def resolved_spec_type(self) -> str | None:
        if self.spec_type == "none":
            return None
        if self.spec_type and self.spec_type != "auto":
            return self.spec_type
        if self.draft_model_path:
            return infer_draft_spec_type(Path(self.draft_model_path).expanduser())
        return None

    def to_server_args(self) -> list[str]:
        """Build deterministic ``llama-server`` CLI arguments for MoE/8 GB VRAM operation."""
        args = [
            "-m",
            str(Path(self.model_path).expanduser()),
            "-ngl",
            str(self.gpu_layers),
        ]
        if self.override_tensors:
            for override in self.override_tensors:
                cleaned = override.strip()
                if cleaned:
                    args += ["-ot", cleaned]
        elif self.n_cpu_moe is not None:
            if self.n_cpu_moe > 0:
                args += ["--n-cpu-moe", str(self.n_cpu_moe)]
        elif self.resolved_cpu_moe():
            args.append("--cpu-moe")
        args += [
            "-c",
            str(self.context_size),
            "-ctk",
            self.cache_type_k,
            "-ctv",
            self.cache_type_v,
            "-fa",
            self.resolved_flash_attn(),
            "-np",
            str(self.parallel),
        ]
        if self.kv_offload is False:
            args.append("--no-kv-offload")
        if self.batch_size is not None:
            args += ["-b", str(self.batch_size)]
        if self.ubatch_size is not None:
            args += ["-ub", str(self.ubatch_size)]
        if self.rope_scaling in ("linear", "yarn"):
            args += ["--rope-scaling", self.rope_scaling]
        if self.rope_scale is not None:
            args += ["--rope-scale", f"{self.rope_scale:g}"]
        if self.rope_freq_base is not None:
            args += ["--rope-freq-base", f"{self.rope_freq_base:g}"]
        if self.yarn_orig_ctx is not None and self.rope_scaling == "yarn":
            args += ["--yarn-orig-ctx", str(self.yarn_orig_ctx)]
        if self.threads is not None:
            args += ["-t", str(self.threads)]
        if self.threads_batch is not None:
            args += ["-tb", str(self.threads_batch)]
        if self.no_mmap:
            args += ["--load-mode", "none"]
        if self.mmproj_path and self.enable_mmproj is not False:
            args += ["--mmproj", str(Path(self.mmproj_path).expanduser())]
            if self.mmproj_offload is False:
                args.append("--no-mmproj-offload")
        spec = self.resolved_spec_type()
        if spec:
            args += ["--spec-type", spec]
            if spec == "ngram-mod":
                if self.ngram_min_tokens is not None:
                    args += ["--spec-ngram-mod-n-min", str(self.ngram_min_tokens)]
                if self.ngram_max_tokens is not None:
                    args += ["--spec-ngram-mod-n-max", str(self.ngram_max_tokens)]
                if self.ngram_match_length is not None:
                    args += ["--spec-ngram-mod-n-match", str(self.ngram_match_length)]
            if self.draft_model_path:
                args += ["-md", str(Path(self.draft_model_path).expanduser())]
                if self.draft_gpu_layers is not None:
                    args += ["--spec-draft-ngl", str(self.draft_gpu_layers)]
                if self.draft_cache_type_k is not None:
                    args += ["-ctkd", self.draft_cache_type_k]
                if self.draft_cache_type_v is not None:
                    args += ["-ctvd", self.draft_cache_type_v]
            if self.draft_max_tokens is not None and not spec.startswith("ngram-"):
                args += ["--spec-draft-n-max", str(self.draft_max_tokens)]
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
            "cpu_moe": self.resolved_cpu_moe() if self.n_cpu_moe is None else self.n_cpu_moe > 0,
            "n_cpu_moe": self.n_cpu_moe,
            "context_size": self.context_size,
            "batch_size": self.batch_size,
            "ubatch_size": self.ubatch_size,
            "threads": self.threads,
            "threads_batch": self.threads_batch,
            "cache_type_k": self.cache_type_k,
            "cache_type_v": self.cache_type_v,
            "kv_offload": self.kv_offload,
            "rope_scaling": self.rope_scaling,
            "rope_scale": self.rope_scale,
            "rope_freq_base": self.rope_freq_base,
            "yarn_orig_ctx": self.yarn_orig_ctx,
            "flash_attn": self.resolved_flash_attn(),
            "parallel": self.parallel,
            "no_mmap": self.no_mmap,
            "enable_mmproj": bool(self.mmproj_path and self.enable_mmproj is not False),
            "mmproj_path": (
                str(Path(self.mmproj_path).expanduser())
                if (self.mmproj_path and self.enable_mmproj is not False)
                else None
            ),
            "vision_enabled": bool(self.mmproj_path and self.enable_mmproj is not False),
            "spec_type": self.resolved_spec_type(),
            "draft_model_path": (
                str(Path(self.draft_model_path).expanduser()) if self.draft_model_path else None
            ),
            "read_timeout_seconds": None,
            "command": self.build_command(),
        }


class LlamaServerStatus(WireModel):
    """Read-only status payload for the managed local ``llama-server`` engine."""

    engine: str = "llama-server"
    configured: bool
    running: bool
    available: bool
    endpoint_url: str
    pid: int | None = None
    version: str | None = None
    model_path: str | None = None
    binary_path: str | None = None
    gpu_layers: int | None = None
    cpu_moe: bool | None = None
    n_cpu_moe: int | None = None
    context_size: int | None = None
    batch_size: int | None = None
    ubatch_size: int | None = None
    threads: int | None = None
    threads_batch: int | None = None
    cache_type_k: str | None = None
    cache_type_v: str | None = None
    kv_offload: bool | None = None
    rope_scaling: str | None = None
    rope_scale: float | None = None
    rope_freq_base: float | None = None
    yarn_orig_ctx: int | None = None
    enable_mmproj: bool = False
    mmproj_path: str | None = None
    vision_enabled: bool = False
    spec_type: str | None = None
    draft_model_path: str | None = None
    last_error_code: str | None = None
    last_error_detail: str | None = None
    stderr_tail: list[str] = Field(default_factory=list)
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
        defaults=None,
        model_policy=None,
    ):
        self.config: LlamaServerConfig | None = config
        self._explicit_base_config: LlamaServerConfig | None = config
        self._defaults = defaults
        self._model_policy = model_policy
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
        self.model: str | None = None
        self.execution_device: str | None = None
        self.offloaded_layers: int | None = None
        self.total_layers: int | None = None
        self.offload_mode: str | None = None
        self.offload_reason: str | None = None
        self.fallback_reason: str | None = None
        self.last_error_code: str | None = None
        self.last_error_detail: str | None = None
        self._poisoned: bool = False

    @property
    def is_running(self) -> bool:
        return self.process is not None and self.process.returncode is None

    def build_command(self, config: LlamaServerConfig | None = None) -> list[str]:
        cfg = config or self.config
        if cfg is None:
            raise TextError("model_required", 422)
        return cfg.build_command()

    async def _available_vram_bytes(self) -> int | None:
        with suppress(Exception):
            gpu_list = await nvidia.devices()
            if not gpu_list:
                return None
            entry = gpu_list[0]
            free = entry.get("free_bytes")
            total = entry.get("total_bytes")
            if isinstance(free, int) and free >= 0:
                if self.is_running:
                    own_res = await self.resources()
                    own_vram = own_res.vram_bytes or 0
                    if own_vram > 0:
                        free += own_vram
                        if isinstance(total, int) and total > 0:
                            free = min(total, free)
                if free > 0:
                    return free
            if isinstance(total, int) and total > 0:
                return int(total * 0.85)
        return None

    def _validate_auxiliary_model_path(
        self,
        raw_path: str,
        *,
        model_path: Path,
        from_request: bool,
    ) -> tuple[str, int]:
        """Validate an auxiliary GGUF path (mmproj or draft model) against FilePolicy & symlinks."""
        cleaned = raw_path.strip()
        if not cleaned or "\x00" in cleaned:
            raise TextError("invalid_path", 403, detail="Invalid auxiliary model path.")
        cand = Path(cleaned).expanduser()
        if cand.is_symlink() or ".." in cand.parts:
            raise TextError("invalid_path", 403, detail="Refusing symlink auxiliary model path.")
        if from_request:
            if self._model_policy is not None:
                with self._model_policy.open(cand, registered=True) as stream:
                    size = os.fstat(stream.fileno()).st_size
                return str(cand.resolve()), size
            if not cand.is_file():
                raise TextError("invalid_path", 403, detail="Auxiliary model file not found.")
            resolved = cand.resolve()
            model_dir = model_path.expanduser().resolve().parent
            if not resolved.is_relative_to(model_dir):
                raise TextError(
                    "model_directory_unauthorized",
                    403,
                    detail="Auxiliary model must reside inside an authorized model directory.",
                )
            with suppress(OSError):
                return str(resolved), resolved.stat().st_size
            return str(resolved), 0
        if not cand.is_file():
            raise TextError("invalid_path", 403, detail="Configured auxiliary model not found.")
        size = 0
        with suppress(OSError):
            size = cand.stat().st_size
        return str(cand), size

    def build_config_for_load(
        self,
        path: Path,
        parameters: GenerationParameters,
        *,
        free_vram_bytes: int | None = None,
    ) -> LlamaServerConfig:
        """Build a ``LlamaServerConfig`` from a local GGUF path and UI generation parameters."""
        defaults = self._defaults
        base_cfg = self.config
        explicit_base = self._explicit_base_config
        binary = None
        if defaults is not None:
            binary = defaults.llama_server_binary or defaults.llama_server
        if binary is None and base_cfg is not None:
            binary = base_cfg.binary_path
        host = (
            defaults.llama_server_host
            if defaults is not None
            else base_cfg.host
            if base_cfg is not None
            else DEFAULT_LLAMA_SERVER_HOST
        )
        port = (
            defaults.llama_server_port
            if defaults is not None
            else base_cfg.port
            if base_cfg is not None
            else DEFAULT_LLAMA_SERVER_PORT
        )
        flash_attn = (
            "on"
            if parameters.flash_attention is True
            else "off"
            if parameters.flash_attention is False
            else defaults.llama_server_flash_attn
            if defaults is not None
            else base_cfg.resolved_flash_attn()
            if base_cfg is not None
            else DEFAULT_LLAMA_SERVER_FLASH_ATTN
        )
        parallel = (
            defaults.llama_server_parallel
            if defaults is not None
            else base_cfg.parallel
            if base_cfg is not None
            else DEFAULT_LLAMA_SERVER_PARALLEL
        )
        no_mmap = (
            defaults.llama_server_no_mmap
            if defaults is not None
            else base_cfg.no_mmap
            if base_cfg is not None
            else True
        )
        default_cpu_moe = (
            defaults.llama_server_cpu_moe
            if defaults is not None
            else base_cfg.cpu_moe
            if base_cfg is not None
            else None
        )

        layout = inspect_gguf_layout(path) if path.is_file() else None
        is_moe = is_moe_model(path)
        has_engram = bool(layout and layout.get("embedding_length_per_layer_input"))
        # Models with SSD-offloadable Engram tables (e.g., Qwen4-35B-A3B 10.7 GiB shard 2)
        # must use mmap rather than --load-mode none so 32 GiB RAM hosts never thrash/OOM.
        if has_engram and no_mmap:
            no_mmap = False

        # Resolve Vision projector (mmproj) toggle:
        # - Large MoE models on <= 8.5 GiB VRAM default to Off/Fast (saving ~1.3 GiB VRAM).
        # - Smaller dense VLMs (<= 9B) default to On when companion mmproj exists.
        explicit_enable_mmproj = (
            parameters.enable_mmproj
            if parameters.enable_mmproj is not None
            else defaults.llama_server_enable_mmproj
            if defaults is not None and defaults.llama_server_enable_mmproj is not None
            else explicit_base.enable_mmproj
            if explicit_base is not None and explicit_base.enable_mmproj is not None
            else None
        )
        if explicit_enable_mmproj is not None:
            effective_enable_mmproj = bool(explicit_enable_mmproj)
        elif parameters.mmproj_path:
            effective_enable_mmproj = True
        else:
            effective_enable_mmproj = default_enable_mmproj_for_model(
                path, layout=layout, free_vram_bytes=free_vram_bytes
            )

        mmproj_path: str | None = None
        mmproj_size = 0
        if effective_enable_mmproj:
            mmproj_from_request = bool(parameters.mmproj_path)
            mmproj_raw = (
                parameters.mmproj_path
                or (
                    str(defaults.llama_server_mmproj)
                    if defaults is not None and defaults.llama_server_mmproj is not None
                    else None
                )
                or (explicit_base.mmproj_path if explicit_base is not None else None)
            )
            if not mmproj_raw and path.is_file():
                discovered_mm = discover_companion_mmproj(path)
                if discovered_mm is not None:
                    mmproj_raw = str(discovered_mm)
            if mmproj_raw:
                if mmproj_from_request:
                    mmproj_path, mmproj_size = self._validate_auxiliary_model_path(
                        mmproj_raw, model_path=path, from_request=True
                    )
                else:
                    cand_mm = Path(mmproj_raw).expanduser()
                    if not cand_mm.is_symlink() and cand_mm.is_file():
                        mmproj_path = str(cand_mm)
                        with suppress(OSError):
                            mmproj_size = cand_mm.stat().st_size

        mmproj_offload = (
            parameters.mmproj_offload
            if parameters.mmproj_offload is not None
            else defaults.llama_server_mmproj_offload
            if defaults is not None
            else base_cfg.mmproj_offload
            if base_cfg is not None
            else None
        )

        mode = resolve_offload_mode(parameters)
        is_cpu_only = mode == "cpu" or parameters.device == "cpu"

        # Resolve speculative decoding:
        # - For MoE models, "auto" selects zero-VRAM N-gram (Code) boost (ngram-mod) instead of
        #   DFlash-2; DFlash-2, Built-in MTP, and Draft 0.8B remain explicitly selectable.
        raw_spec = (
            parameters.spec_type
            if parameters.spec_type is not None
            else defaults.llama_server_spec_type
            if defaults is not None and defaults.llama_server_spec_type is not None
            else explicit_base.spec_type
            if explicit_base is not None and explicit_base.spec_type is not None
            else "auto"
        )
        # On pure CPU mode, skip inherited "auto" speculative decoding unless requested.
        if is_cpu_only and parameters.spec_type is None and not parameters.draft_model_path:
            raw_spec = "none"
        spec_type: SpecType | None = raw_spec  # type: ignore[assignment]
        draft_from_request = bool(parameters.draft_model_path)
        draft_raw = (
            parameters.draft_model_path
            or (
                str(defaults.llama_server_draft_model)
                if defaults is not None and defaults.llama_server_draft_model is not None
                else None
            )
            or (explicit_base.draft_model_path if explicit_base is not None else None)
        )
        draft_model_path: str | None = None
        draft_size = 0
        if spec_type == "none":
            draft_model_path = None
        else:
            if draft_raw:
                if draft_from_request:
                    draft_model_path, draft_size = self._validate_auxiliary_model_path(
                        draft_raw, model_path=path, from_request=True
                    )
                    cand_draft = Path(draft_model_path)
                else:
                    cand_draft = Path(draft_raw).expanduser()
                    if not cand_draft.is_symlink() and cand_draft.is_file():
                        draft_model_path = str(cand_draft)
                        with suppress(OSError):
                            draft_size = cand_draft.stat().st_size
                    else:
                        draft_model_path = None
                if draft_model_path and (not spec_type or spec_type == "auto"):
                    spec_type = infer_draft_spec_type(cand_draft)  # type: ignore[assignment]
            elif spec_type == "auto" and path.is_file():
                if is_moe:
                    spec_type = "ngram-mod"
                elif layout and (layout.get("nextn_predict_layers") or 0) > 0:
                    spec_type = "draft-mtp"
                else:
                    spec_type = None
            elif spec_type in {"draft-dflash2", "draft-dflash"} and path.is_file():
                companion = discover_companion_draft(path)
                if companion is not None and companion[1] in {"draft-dflash2", "draft-dflash"}:
                    draft_model_path = str(companion[0])
                    spec_type = companion[1]  # type: ignore[assignment]
                    with suppress(OSError):
                        draft_size = companion[0].stat().st_size
                else:
                    logger.warning(
                        "Requested %s for %s, but no matching companion DFlash GGUF was found; "
                        "falling back to standard decoding.",
                        spec_type,
                        path.name,
                    )
                    spec_type = None
            elif spec_type == "draft-mtp" and path.is_file():
                has_builtin_mtp = bool(layout and (layout.get("nextn_predict_layers") or 0) > 0)
                if not has_builtin_mtp:
                    companion = discover_companion_draft(path)
                    if companion is not None and companion[1] == "draft-mtp":
                        draft_model_path = str(companion[0])
                        with suppress(OSError):
                            draft_size = companion[0].stat().st_size
                    else:
                        logger.warning(
                            "Requested draft-mtp for %s, but model has no built-in MTP or "
                            "companion MTP head; falling back to standard decoding.",
                            path.name,
                        )
                        spec_type = None
            elif spec_type == "draft-simple" and path.is_file():
                small_draft = discover_companion_small_draft(path)
                if small_draft is not None:
                    draft_model_path = str(small_draft)
                    with suppress(OSError):
                        draft_size = small_draft.stat().st_size
                else:
                    logger.warning(
                        "Requested draft-simple for %s without draft_model_path and no small "
                        "draft GGUF found; falling back to standard decoding.",
                        path.name,
                    )
                    spec_type = None

        p_phys, p_logical, _ = detect_p_core_topology()
        cache_type_k = parameters.cache_type_k
        cache_type_v = parameters.cache_type_v
        kv_offload: bool | None = (
            parameters.kv_offload
            if parameters.kv_offload is not None
            else defaults.llama_server_kv_offload
            if defaults is not None and defaults.llama_server_kv_offload is not None
            else explicit_base.kv_offload
            if explicit_base is not None and explicit_base.kv_offload is not None
            else None
        )
        explicit_batch_size = (
            parameters.batch_size
            if parameters.batch_size is not None
            else defaults.llama_server_batch_size
            if defaults is not None and defaults.llama_server_batch_size is not None
            else base_cfg.batch_size
            if base_cfg is not None and base_cfg.batch_size is not None
            else None
        )
        explicit_ubatch_size = (
            parameters.ubatch_size
            if parameters.ubatch_size is not None
            else defaults.llama_server_ubatch_size
            if defaults is not None and defaults.llama_server_ubatch_size is not None
            else base_cfg.ubatch_size
            if base_cfg is not None and base_cfg.ubatch_size is not None
            else None
        )

        # Resolve automatic RoPE / YaRN scaling when extending beyond native training context.
        raw_rope_scaling = (
            parameters.rope_scaling
            if parameters.rope_scaling is not None
            else defaults.llama_server_rope_scaling
            if defaults is not None and defaults.llama_server_rope_scaling is not None
            else explicit_base.rope_scaling
            if explicit_base is not None and explicit_base.rope_scaling is not None
            else None
        )
        raw_rope_scale = (
            parameters.rope_scale
            if parameters.rope_scale is not None
            else defaults.llama_server_rope_scale
            if defaults is not None and defaults.llama_server_rope_scale is not None
            else explicit_base.rope_scale
            if explicit_base is not None and explicit_base.rope_scale is not None
            else None
        )
        raw_rope_freq_base = (
            parameters.rope_freq_base
            if parameters.rope_freq_base is not None
            else defaults.llama_server_rope_freq_base
            if defaults is not None and defaults.llama_server_rope_freq_base is not None
            else explicit_base.rope_freq_base
            if explicit_base is not None and explicit_base.rope_freq_base is not None
            else None
        )
        raw_yarn_orig_ctx = (
            parameters.yarn_orig_ctx
            if parameters.yarn_orig_ctx is not None
            else defaults.llama_server_yarn_orig_ctx
            if defaults is not None and defaults.llama_server_yarn_orig_ctx is not None
            else explicit_base.yarn_orig_ctx
            if explicit_base is not None and explicit_base.yarn_orig_ctx is not None
            else None
        )
        native_ctx = layout.get("context_length") if layout else None
        rope_scaling, rope_scale, rope_freq_base, yarn_orig_ctx = resolve_rope_yarn_params(
            parameters.context_size,
            native_ctx,
            rope_scaling=raw_rope_scaling,
            rope_scale=raw_rope_scale,
            rope_freq_base=raw_rope_freq_base,
            yarn_orig_ctx=raw_yarn_orig_ctx,
        )

        if is_cpu_only:
            gpu_layers = 0
            cpu_moe: bool | None = False
            n_cpu_moe: int | None = None
            draft_gpu_layers = 0 if draft_model_path else None
            rec_batch, rec_ubatch = recommended_batch_sizes(parameters.context_size, is_moe=is_moe)
            batch_size = (
                explicit_batch_size
                if explicit_batch_size is not None
                else (rec_batch if parameters.context_size >= 65_536 else None)
            )
            ubatch_size = (
                explicit_ubatch_size
                if explicit_ubatch_size is not None
                else (rec_ubatch if parameters.context_size >= 65_536 else None)
            )
            threads = parameters.threads or (
                defaults.llama_server_threads if defaults is not None else None
            )
            threads_batch = parameters.threads_batch or (
                defaults.llama_server_threads_batch if defaults is not None else None
            )
        else:
            gpu_layers = (
                DEFAULT_LLAMA_SERVER_GPU_LAYERS
                if mode in ("auto", "max") and parameters.gpu_layers <= 0
                else parameters.gpu_layers
            )
            cpu_moe = default_cpu_moe
            tight_gpu = free_vram_bytes is None or free_vram_bytes <= 12 * 1024**3
            tight_8gb_gpu = (
                free_vram_bytes is not None and free_vram_bytes <= int(8.5 * 1024**3)
            ) or (
                free_vram_bytes is None
                and (
                    base_cfg.vram_budget_bytes
                    if base_cfg is not None
                    else DEFAULT_LLAMA_SERVER_VRAM_BUDGET_BYTES
                )
                <= int(8.5 * 1024**3)
            )

            # Avoid VRAM-heavy separate draft models at >=128K on <=8 GB VRAM GPUs
            # unless the caller explicitly forced a draft spec_type.
            if (
                parameters.context_size >= 131_072
                and tight_8gb_gpu
                and draft_model_path is not None
                and parameters.spec_type in {None, "auto"}
            ):
                logger.info(
                    "Disabling VRAM-resident draft model %s at n_ctx=%d on <=8 GB GPU; "
                    "using %s instead.",
                    draft_model_path,
                    parameters.context_size,
                    "ngram-mod" if is_moe else "standard decoding",
                )
                draft_model_path = None
                draft_size = 0
                spec_type = "ngram-mod" if is_moe else None

            # Auto KV quantization on <=12 GB GPUs when caller left default f16:
            # - At >=64K context, use q4_0 (72% KV savings, requires -fa on).
            # - For MoE models <64K, keep q8_0 balance.
            if cache_type_k == "f16" and cache_type_v == "f16" and tight_gpu:
                if parameters.context_size >= 65_536:
                    cache_type_k = "q4_0"
                    cache_type_v = "q4_0"
                elif is_moe and layout is not None:
                    cache_type_k = "q8_0"
                    cache_type_v = "q8_0"

            # Force Flash Attention on for >=32K contexts or any quantized V cache
            # unless the caller explicitly opted out (flash_attention=False).
            if (parameters.context_size >= 32_768 or cache_type_v != "f16") and (
                parameters.flash_attention is not False
            ):
                flash_attn = "on"

            # Auto-offload KV cache to system RAM (--no-kv-offload) when GPU KV alone
            # would consume >45% of free VRAM (e.g., dense models at 128K-256K on 8 GB GPU).
            if (
                kv_offload is None
                and layout is not None
                and free_vram_bytes is not None
                and free_vram_bytes > 0
            ):
                est_kv = estimate_kv_cache_bytes(
                    layout,
                    parameters.context_size,
                    cache_type_k=cache_type_k,
                    cache_type_v=cache_type_v,
                )
                if est_kv > int(free_vram_bytes * 0.45):
                    kv_offload = False

            draft_gpu_layers = (
                parameters.draft_gpu_layers
                if parameters.draft_gpu_layers is not None
                else defaults.llama_server_draft_gpu_layers
                if defaults is not None and defaults.llama_server_draft_gpu_layers is not None
                else base_cfg.draft_gpu_layers
                if base_cfg is not None and base_cfg.draft_gpu_layers is not None
                else (99 if draft_model_path else None)
            )
            n_cpu_moe = (
                parameters.n_cpu_moe
                if parameters.n_cpu_moe is not None
                else defaults.llama_server_n_cpu_moe
                if defaults is not None and defaults.llama_server_n_cpu_moe is not None
                else explicit_base.n_cpu_moe
                if explicit_base is not None and explicit_base.n_cpu_moe is not None
                else None
            )
            if n_cpu_moe is None and is_moe and cpu_moe is not False and layout is not None:
                vram_for_est = free_vram_bytes
                if vram_for_est is not None and vram_for_est > 0:
                    est_ncmoe, _ = estimate_moe_cpu_layers(
                        layout,
                        free_vram_bytes=vram_for_est,
                        context_size=parameters.context_size,
                        cache_type_k=cache_type_k,
                        cache_type_v=cache_type_v,
                        kv_offload=kv_offload is not False,
                        mmproj_size_bytes=(
                            mmproj_size
                            if (effective_enable_mmproj and mmproj_offload is not False)
                            else 0
                        ),
                        draft_size_bytes=draft_size if (draft_gpu_layers or 0) > 0 else 0,
                        spec_type=spec_type if spec_type not in {None, "none"} else None,
                    )
                    n_cpu_moe = est_ncmoe

            rec_batch, rec_ubatch = recommended_batch_sizes(parameters.context_size, is_moe=is_moe)
            batch_size = (
                explicit_batch_size
                if explicit_batch_size is not None
                else (rec_batch if parameters.context_size >= 65_536 else None)
            )
            ubatch_size = (
                explicit_ubatch_size
                if explicit_ubatch_size is not None
                else (
                    rec_ubatch
                    if parameters.context_size >= 65_536
                    else (DEFAULT_MOE_UBATCH_SIZE if is_moe and path.is_file() else None)
                )
            )
            if batch_size is not None and ubatch_size is not None and ubatch_size > batch_size:
                ubatch_size = batch_size
            threads = (
                parameters.threads
                if parameters.threads is not None
                else defaults.llama_server_threads
                if defaults is not None and defaults.llama_server_threads is not None
                else base_cfg.threads
                if base_cfg is not None and base_cfg.threads is not None
                else (p_phys if is_moe and path.is_file() else None)
            )
            threads_batch = (
                parameters.threads_batch
                if parameters.threads_batch is not None
                else defaults.llama_server_threads_batch
                if defaults is not None and defaults.llama_server_threads_batch is not None
                else base_cfg.threads_batch
                if base_cfg is not None and base_cfg.threads_batch is not None
                else (p_logical if is_moe and path.is_file() and p_logical > p_phys else None)
            )

        draft_max_tokens = (
            parameters.draft_max_tokens
            if parameters.draft_max_tokens is not None
            else defaults.llama_server_draft_max_tokens
            if defaults is not None and defaults.llama_server_draft_max_tokens is not None
            else base_cfg.draft_max_tokens
            if base_cfg is not None and base_cfg.draft_max_tokens is not None
            else (
                5
                if spec_type == "draft-simple" and draft_model_path
                else 3
                if spec_type == "draft-mtp"
                else None
            )
        )
        ngram_min = DEFAULT_NGRAM_MIN_TOKENS if spec_type == "ngram-mod" else None
        ngram_max = DEFAULT_NGRAM_MAX_TOKENS if spec_type == "ngram-mod" else None
        ngram_match = DEFAULT_NGRAM_MATCH_LENGTH if spec_type == "ngram-mod" else None

        return LlamaServerConfig(
            model_path=str(path),
            binary_path=str(binary) if binary is not None else None,
            host=host,
            port=port,
            gpu_layers=gpu_layers,
            cpu_moe=cpu_moe,
            n_cpu_moe=n_cpu_moe,
            context_size=parameters.context_size,
            batch_size=batch_size,
            ubatch_size=ubatch_size,
            cache_type_k=cache_type_k,
            cache_type_v=cache_type_v,
            kv_offload=kv_offload,
            rope_scaling=rope_scaling,
            rope_scale=rope_scale,
            rope_freq_base=rope_freq_base,
            yarn_orig_ctx=yarn_orig_ctx,
            flash_attn=flash_attn,
            threads=threads,
            threads_batch=threads_batch,
            parallel=parallel,
            no_mmap=no_mmap,
            enable_mmproj=effective_enable_mmproj,
            mmproj_path=mmproj_path,
            mmproj_offload=mmproj_offload,
            draft_model_path=draft_model_path,
            spec_type=spec_type,
            draft_gpu_layers=draft_gpu_layers,
            draft_max_tokens=draft_max_tokens,
            ngram_min_tokens=ngram_min,
            ngram_max_tokens=ngram_max,
            ngram_match_length=ngram_match,
        )

    async def load(
        self, path: Path, parameters: GenerationParameters, file_descriptor=None
    ) -> BackendInfo:
        """Load or reload a local GGUF model in the managed ``llama-server`` process."""
        mode = resolve_offload_mode(parameters)
        free_vram = None
        if mode != "cpu" and parameters.device != "cpu":
            free_vram = await self._available_vram_bytes()
        cfg = self.build_config_for_load(path, parameters, free_vram_bytes=free_vram)
        layout = inspect_gguf_layout(path) if path.is_file() else None
        block_count = int(layout["block_count"]) if layout and layout.get("block_count") else None

        # Bounded CUDA OOM stepdown & unsupported-flag fallback on tight VRAM GPUs / older binaries.
        oom_step = 0
        while True:
            try:
                info = await self.start(cfg)
                break
            except TextError as exc:
                if (
                    exc.code == "model_load_failed"
                    and cfg.resolved_spec_type() == "ngram-mod"
                    and is_invalid_argument_log(self._last_startup_log)
                ):
                    logger.warning(
                        "llama-server does not support ngram-mod flags; falling back to "
                        "standard decoding."
                    )
                    cfg = cfg.model_copy(
                        update={
                            "spec_type": "none",
                            "ngram_min_tokens": None,
                            "ngram_max_tokens": None,
                            "ngram_match_length": None,
                        }
                    )
                    continue
                if exc.code != "out_of_memory" or cfg.gpu_layers == 0 or oom_step >= 7:
                    raise
                oom_step += 1
                if cfg.n_cpu_moe is not None:
                    if block_count and cfg.n_cpu_moe + 2 < block_count:
                        cfg = cfg.model_copy(update={"n_cpu_moe": cfg.n_cpu_moe + 2})
                    else:
                        cfg = cfg.model_copy(update={"n_cpu_moe": None, "cpu_moe": True})
                    logger.warning(
                        "llama-server CUDA OOM (step %d); stepping down MoE GPU offload "
                        "-> n_cpu_moe=%s cpu_moe=%s",
                        oom_step,
                        cfg.n_cpu_moe,
                        cfg.cpu_moe,
                    )
                    continue
                if cfg.mmproj_path and cfg.mmproj_offload is not False:
                    cfg = cfg.model_copy(update={"mmproj_offload": False})
                    logger.warning(
                        "llama-server CUDA OOM (step %d); disabling mmproj GPU offload", oom_step
                    )
                    continue
                if cfg.cache_type_k == "f16" or cfg.cache_type_v == "f16":
                    cfg = cfg.model_copy(
                        update={
                            "cache_type_k": "q8_0",
                            "cache_type_v": "q8_0",
                            "flash_attn": "on",
                        }
                    )
                    logger.warning(
                        "llama-server CUDA OOM (step %d); quantizing KV cache to q8_0 (-fa on)",
                        oom_step,
                    )
                    continue
                if cfg.cache_type_k not in {"q4_0", "iq4_nl"} or cfg.cache_type_v not in {
                    "q4_0",
                    "iq4_nl",
                }:
                    cfg = cfg.model_copy(
                        update={
                            "cache_type_k": "q4_0",
                            "cache_type_v": "q4_0",
                            "flash_attn": "on",
                        }
                    )
                    logger.warning(
                        "llama-server CUDA OOM (step %d); quantizing KV cache to q4_0 (-fa on)",
                        oom_step,
                    )
                    continue
                if cfg.kv_offload is not False:
                    smaller_ubatch = min(cfg.ubatch_size or 128, 128)
                    smaller_batch = min(cfg.batch_size or 512, 512)
                    cfg = cfg.model_copy(
                        update={
                            "kv_offload": False,
                            "ubatch_size": smaller_ubatch,
                            "batch_size": max(smaller_ubatch, smaller_batch),
                        }
                    )
                    logger.warning(
                        "llama-server CUDA OOM (step %d); offloading KV cache to CPU RAM "
                        "(--no-kv-offload -b %d -ub %d)",
                        oom_step,
                        cfg.batch_size,
                        cfg.ubatch_size,
                    )
                    continue
                if cfg.draft_model_path and cfg.draft_gpu_layers != 0:
                    cfg = cfg.model_copy(update={"draft_gpu_layers": 0})
                    logger.warning(
                        "llama-server CUDA OOM (step %d); moving draft model to CPU", oom_step
                    )
                    continue
                if cfg.resolved_spec_type() is not None:
                    cfg = cfg.model_copy(
                        update={
                            "spec_type": "none",
                            "draft_model_path": None,
                            "draft_gpu_layers": None,
                        }
                    )
                    logger.warning(
                        "llama-server CUDA OOM (step %d); falling back to standard decoding "
                        "(disabling speculative decoding)",
                        oom_step,
                    )
                    continue
                raise

        self.model = str(path)
        self.offload_mode = mode
        if cfg.gpu_layers == 0:
            self.execution_device = "cpu"
            self.offload_reason = "cpu_mode"
        else:
            self.execution_device = "CUDA0"
            if cfg.n_cpu_moe is not None and cfg.n_cpu_moe > 0:
                self.offload_reason = f"n_cpu_moe={cfg.n_cpu_moe}"
            elif cfg.resolved_cpu_moe():
                self.offload_reason = "cpu_moe"
            else:
                self.offload_reason = "gpu_offload"
        return info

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

    def _read_stderr_tail(self, max_bytes: int = 32768) -> bytes:
        if not self._log:
            return b""
        with suppress(OSError):
            self._log.seek(0, 2)
            size = self._log.tell()
            self._log.seek(max(0, size - max_bytes))
            return self._log.read()
        return b""

    def recent_stderr_lines(self, max_lines: int = 15) -> list[str]:
        """Return the last non-empty stderr lines from the running or last process."""
        raw = self._read_stderr_tail(16384)
        text = raw.decode("utf-8", errors="replace") if raw else self._last_startup_log
        if not text:
            return []
        lines = [line.rstrip() for line in text.splitlines() if line.strip()]
        return lines[-max_lines:]

    def _record_error(self, code: str, detail: str | None) -> None:
        self.last_error_code = code
        self.last_error_detail = detail

    async def start(self, config: LlamaServerConfig | None = None) -> BackendInfo:
        """Start (or reuse) the managed ``llama-server`` subprocess and wait for readiness."""
        async with self._lock:
            cfg = config or self.config
            if cfg is None:
                raise TextError("model_required", 422)
            if self.is_running and not self._poisoned and self._active_config == cfg:
                info = await self.probe()
                if info.available:
                    return info

            await self._terminate_process()
            self._poisoned = False
            executable = cfg.resolved_binary()
            if not executable.is_file() or not os.access(executable, os.X_OK):
                detail = f"llama-server binary not found or not executable: {executable}"
                self._record_error("engine_unavailable", detail)
                logger.error(detail)
                raise TextError("engine_unavailable", 503, detail=detail)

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
            _, _, p_core_cpus = detect_p_core_topology()

            def _pin_p_cores() -> None:
                if p_core_cpus and hasattr(os, "sched_setaffinity"):
                    with suppress(OSError, ValueError):
                        os.sched_setaffinity(0, set(p_core_cpus))

            preexec = _pin_p_cores if (p_core_cpus and hasattr(os, "sched_setaffinity")) else None
            try:
                self._last_startup_log = ""
                self._log = tempfile.TemporaryFile()
                self.process = await asyncio.create_subprocess_exec(
                    *self._guarded_command(executable, *args),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=self._log,
                    start_new_session=True,
                    preexec_fn=preexec,
                )
                async with asyncio.timeout(self.startup_timeout):
                    while self.process.returncode is None:
                        try:
                            response = await self.client.get("/health", timeout=1)
                            if response.status_code == 200:
                                self._active_config = cfg
                                self.model = cfg.model_path
                                startup_log = os.pread(self._log.fileno(), 131072, 0).decode(
                                    "utf-8", errors="replace"
                                )
                                self._last_startup_log = startup_log
                                parsed_off, parsed_total = parse_startup_layers(startup_log)
                                self.offloaded_layers = parsed_off
                                self.total_layers = parsed_total
                                self.execution_device = "cpu" if cfg.gpu_layers == 0 else "CUDA0"
                                self.offload_reason = (
                                    "cpu_moe"
                                    if cfg.resolved_cpu_moe()
                                    else ("cpu_mode" if cfg.gpu_layers == 0 else "gpu_offload")
                                )
                                self.version = response.headers.get("server") or "llama-server-v1"
                                self.last_error_code = None
                                self.last_error_detail = None
                                return BackendInfo(
                                    id=self.id,
                                    version=self.version,
                                    available=True,
                                    capabilities=[Capability.TEXT],
                                )
                        except httpx.HTTPError:
                            pass
                        await asyncio.sleep(0.1)
                raw_log = self._read_stderr_tail()
                self._last_startup_log = raw_log.decode("utf-8", errors="replace")
                detail = extract_error_diagnostic(self._last_startup_log)
                tail_lines = "\n".join(self._last_startup_log.splitlines()[-20:])
                logger.error(
                    "llama-server exited early (code=%s) for %s:\n%s",
                    self.process.returncode if self.process else None,
                    cfg.model_path,
                    tail_lines or "(no stderr output)",
                )
                if is_unsupported_architecture_log(raw_log):
                    code, status = "unsupported_architecture", 422
                elif is_cuda_oom_log(raw_log):
                    code, status = "out_of_memory", 503
                elif is_invalid_argument_log(raw_log):
                    code, status = "model_load_failed", 502
                else:
                    code, status = "model_load_failed", 502
                self._record_error(code, detail)
                await self._terminate_process()
                raise TextError(code, status, detail=detail)
            except TimeoutError:
                raw_log = self._read_stderr_tail()
                self._last_startup_log = raw_log.decode("utf-8", errors="replace")
                snippet = extract_error_diagnostic(self._last_startup_log)
                tail_lines = "\n".join(self._last_startup_log.splitlines()[-20:])
                logger.error(
                    "llama-server timed out after %.1fs loading %s:\n%s",
                    self.startup_timeout,
                    cfg.model_path,
                    tail_lines or "(no stderr output)",
                )
                await self._terminate_process()
                detail = f"Startup timed out after {int(self.startup_timeout)}s"
                if snippet:
                    detail = f"{detail}: {snippet}"
                self._record_error("model_load_failed", detail)
                raise TextError("model_load_failed", 502, detail=detail) from None
            except OSError as exc:
                await self._terminate_process()
                detail = f"Failed to spawn llama-server: {exc}"
                self._record_error("model_load_failed", detail)
                logger.error(detail)
                raise TextError("model_load_failed", 502, detail=detail) from None
            except TextError:
                raise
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
        pid = self.process.pid if self.is_running and self.process is not None else None
        return LlamaServerStatus(
            engine=self.id,
            configured=cfg is not None,
            running=self.is_running,
            available=info.available,
            endpoint_url=self.endpoint_url,
            pid=pid,
            version=info.version,
            model_path=cfg.model_path if cfg else None,
            binary_path=str(cfg.resolved_binary()) if cfg else None,
            gpu_layers=cfg.gpu_layers if cfg else None,
            cpu_moe=(
                (cfg.n_cpu_moe > 0 if cfg.n_cpu_moe is not None else cfg.resolved_cpu_moe())
                if cfg
                else None
            ),
            n_cpu_moe=cfg.n_cpu_moe if cfg else None,
            context_size=cfg.context_size if cfg else None,
            batch_size=cfg.batch_size if cfg else None,
            ubatch_size=cfg.ubatch_size if cfg else None,
            threads=cfg.threads if cfg else None,
            threads_batch=cfg.threads_batch if cfg else None,
            cache_type_k=cfg.cache_type_k if cfg else None,
            cache_type_v=cfg.cache_type_v if cfg else None,
            kv_offload=cfg.kv_offload if cfg else None,
            rope_scaling=cfg.rope_scaling if cfg else None,
            rope_scale=cfg.rope_scale if cfg else None,
            rope_freq_base=cfg.rope_freq_base if cfg else None,
            yarn_orig_ctx=cfg.yarn_orig_ctx if cfg else None,
            enable_mmproj=bool(cfg and cfg.mmproj_path and cfg.enable_mmproj is not False),
            mmproj_path=(cfg.mmproj_path if (cfg and cfg.enable_mmproj is not False) else None),
            vision_enabled=bool(cfg and cfg.mmproj_path and cfg.enable_mmproj is not False),
            spec_type=cfg.resolved_spec_type() if cfg else None,
            draft_model_path=cfg.draft_model_path if cfg else None,
            last_error_code=self.last_error_code,
            last_error_detail=self.last_error_detail,
            stderr_tail=self.recent_stderr_lines(15),
            command=cfg.build_command() if cfg else [],
        )

    async def capabilities(self, model: str) -> list[str]:
        caps = ["text-generation", "tool-calling"]
        cfg = self._active_config or self.config
        if cfg is not None and cfg.mmproj_path and cfg.enable_mmproj is not False:
            caps.append("vision-input")
        return caps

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

        effective_thinking = (
            parameters.enable_thinking
            if parameters.enable_thinking is not None
            else parameters.thinking
        )
        has_images = any(bool(item.images) for item in messages)
        formatted_messages = []
        for item in messages:
            if item.images:
                parts: list[dict] = []
                if item.content:
                    parts.append({"type": "text", "text": item.content})
                for data_url in item.images:
                    parts.append({"type": "image_url", "image_url": {"url": data_url}})
                formatted_messages.append({"role": item.role, "content": parts})
            else:
                formatted_messages.append({"role": item.role, "content": item.content})
        body: dict = {
            "model": model,
            "messages": formatted_messages,
            "stream": True,
            "temperature": parameters.temperature,
            "top_p": parameters.top_p,
            "top_k": parameters.top_k,
            "repeat_penalty": parameters.repeat_penalty,
            "stream_options": {"include_usage": True},
            "chat_template_kwargs": {"enable_thinking": bool(effective_thinking)},
            "reasoning_format": "deepseek",
            **({"reasoning_effort": "none"} if not effective_thinking else {}),
        }
        if parameters.min_p is not None:
            body["min_p"] = parameters.min_p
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
                        detail = "llama-server stream closed before completion"
                        self._record_error("engine_stream_interrupted", detail)
                        raise TextError("engine_stream_interrupted", 502, detail=detail)
                finally:
                    self._streams.discard(response)
        except httpx.TimeoutException as exc:
            detail = f"{type(exc).__name__}: {exc or 'request timed out'}"
            self._record_error("engine_timeout", detail)
            logger.error("llama-server stream timeout: %s", detail)
            raise TextError("engine_timeout", 504, detail=detail) from None
        except httpx.HTTPStatusError as exc:
            mapped = engine_error(exc)
            snippet = " ".join((exc.response.text or "").split())[:240]
            lower_snip = snippet.casefold()
            if has_images and (
                exc.response.status_code in {400, 422, 500, 501}
                and any(
                    kw in lower_snip
                    for kw in (
                        "mmproj",
                        "multimodal",
                        "vision",
                        "image",
                        "clip",
                        "projector",
                        "content",
                        "not supported",
                    )
                )
            ):
                mm_detail = (
                    "Załadowany model nie obsługuje obrazów/wideo "
                    "(llama-server bez --mmproj). Załaduj model wizyjny z projektorem mmproj "
                    "lub usuń załączniki graficzne."
                )
                self._record_error("multimodal_unsupported", mm_detail)
                logger.warning("llama-server multimodal unsupported: %s", snippet)
                raise TextError("multimodal_unsupported", 422, detail=mm_detail) from None
            detail = (
                f"HTTP {exc.response.status_code}: {snippet}"
                if snippet
                else f"HTTP {exc.response.status_code}"
            )
            self._record_error(mapped.code, detail)
            logger.error("llama-server HTTP error (%s): %s", mapped.code, detail)
            raise TextError(mapped.code, mapped.status, detail=detail) from None
        except (ValueError, KeyError) as exc:
            detail = f"{type(exc).__name__}: {exc}"
            self._record_error("engine_invalid_response", detail)
            logger.error("llama-server invalid stream payload: %s", detail)
            raise TextError("engine_invalid_response", 502, detail=detail) from None
        except httpx.HTTPError as exc:
            exc_detail = f"{type(exc).__name__}: {exc}"
            recent_stderr = self._read_stderr_tail()
            if is_cuda_illegal_memory_access_log(recent_stderr):
                stderr_hint = extract_error_diagnostic(recent_stderr)
                cuda_detail = (
                    "CUDA kernel crashed (illegal memory access in llama-server; "
                    "often caused on 8 GB GPUs by extreme n_ctx + f16 KV cache + Flash Attention — "
                    "try q4_0 KV cache, lower n_ctx, or disabling Flash Attention). "
                    "Process marked for clean restart."
                )
                if stderr_hint:
                    cuda_detail = f"{cuda_detail} [{stderr_hint}]"
                self._poisoned = True
                self._record_error("engine_stream_interrupted", cuda_detail)
                logger.error("llama-server CUDA illegal memory access detected: %s", cuda_detail)
                await self._terminate_process()
                raise TextError("engine_stream_interrupted", 502, detail=cuda_detail) from None
            if self.is_running:
                self._record_error("engine_stream_interrupted", exc_detail)
                logger.error(
                    "llama-server stream error while process (pid=%s) is alive: %s",
                    self.process.pid if self.process else None,
                    exc_detail,
                )
                raise TextError("engine_stream_interrupted", 502, detail=exc_detail) from None
            stderr_hint = extract_error_diagnostic(recent_stderr)
            detail = f"{exc_detail} ({stderr_hint})" if stderr_hint else exc_detail
            self._record_error("engine_unavailable", detail)
            logger.error("llama-server unavailable during stream: %s", detail)
            raise TextError("engine_unavailable", 503, detail=detail) from None

    async def cancel(self) -> None:
        for response in list(self._streams):
            await response.aclose()

    async def unload(self, model: str | None = None) -> None:
        """Cancel active streams without tearing down the persistent managed server."""
        await self.cancel()

    async def _terminate_process(self) -> list[int]:
        await self.cancel()
        process, self.process = self.process, None
        self._active_config = None
        self.model = None
        self.execution_device = None
        self.offloaded_layers = None
        self.total_layers = None
        self.offload_mode = None
        self.offload_reason = None
        terminated_pids: list[int] = []
        if process is not None:
            pgid: int | None = None
            with suppress(ProcessLookupError, OSError):
                pgid = os.getpgid(process.pid)
            if pgid is not None:
                proc_root = Path("/proc")
                if proc_root.is_dir():
                    for entry in proc_root.iterdir():
                        if not entry.name.isdigit():
                            continue
                        pid = int(entry.name)
                        with suppress(OSError, ProcessLookupError):
                            if os.getpgid(pid) == pgid:
                                terminated_pids.append(pid)
            if isinstance(process.pid, int) and process.pid not in terminated_pids:
                terminated_pids.append(process.pid)
            if process.returncode is None:
                signaled = False
                if pgid is not None:
                    with suppress(ProcessLookupError, OSError):
                        os.killpg(pgid, signal.SIGTERM)
                        signaled = True
                if not signaled:
                    with suppress(ProcessLookupError, OSError):
                        process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=2.0)
                except TimeoutError:
                    killed = False
                    if pgid is not None:
                        with suppress(ProcessLookupError, OSError):
                            os.killpg(pgid, signal.SIGKILL)
                            killed = True
                    if not killed:
                        with suppress(ProcessLookupError, OSError):
                            process.kill()
                    with suppress(TimeoutError, OSError):
                        await asyncio.wait_for(process.wait(), timeout=3.0)
            else:
                with suppress(Exception):
                    await process.wait()
        if self._log:
            with suppress(OSError):
                self._log.close()
            self._log = None
        return list(dict.fromkeys(terminated_pids))

    async def stop_process(self) -> list[int]:
        """Stop the managed ``llama-server`` subprocess while keeping the HTTP client open."""
        async with self._lock:
            return await self._terminate_process()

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
