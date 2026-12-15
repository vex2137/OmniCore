"""Strata local inference backend and 8 GB VRAM workstation presets."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import tempfile
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import Field, field_validator, model_validator

from omnicore.config import is_loopback
from omnicore.schemas import BackendInfo, Capability, ResourceUsage, WireModel
from omnicore.text import nvidia
from omnicore.text.reasoning import normalize_stream, sse_data
from omnicore.text.types import EngineModel, GenerationParameters, TextChunk, TextError, TextMessage

logger = logging.getLogger(__name__)

MIN_VRAM_RESERVE_MB = 512
DEFAULT_STRATA_URL = "http://127.0.0.1:8081/v1"
DEFAULT_STRATA_MANAGED_PORT = 8082
DEFAULT_STRATA_PROFILE_CONTEXT = 16384
DEFAULT_STRATA_CONTEXT = 65536
# Non-q4_lite Strata profiles can reach 256K; q4_lite runtime binary enforces a hard 32K cap.
MAX_STRATA_CONTEXT = 262144
MAX_STRATA_Q4_LITE_CONTEXT = 32768
HARDWARE_TARGET_PROFILE = "8GB VRAM (discrete display GPU, no iGPU) + 32GB DDR5 + NVMe"

_STRATA_IGNORED_JSON_SUFFIXES = (".choices.json", ".tune.json")

_STRATA_OOM_MARKERS = (
    "out of memory",
    "cudamalloc",
    "cuda error: out of memory",
    "vram",
    "insufficient memory",
    "insufficient gpu",
    "cannot fit",
    "exceeds available",
    "not enough memory",
    "oom",
)


def resolve_strata_binary(binary: str | Path | None = None) -> Path | None:
    """Resolve the local ``strata`` CLI executable if installed on this machine."""
    if binary is not None:
        raw = str(binary).strip()
        if raw:
            cand = Path(raw).expanduser()
            if cand.is_file() and os.access(cand, os.X_OK):
                return cand.absolute()
            found = shutil.which(raw)
            if found:
                return Path(found).absolute()
            return None
    found = shutil.which("strata")
    if found:
        return Path(found).absolute()
    for fallback in (Path("/usr/bin/strata"), Path("/opt/strata-terminal/bin/strata")):
        if fallback.is_file() and os.access(fallback, os.X_OK):
            return fallback
    return None


def _extract_max_context_from_args(args: list[str]) -> int | None:
    """Parse ``--max-context <N>`` (or ``--max-context=<N>``) from Strata CLI args."""
    for idx, arg in enumerate(args):
        if arg == "--max-context" and idx + 1 < len(args):
            with suppress(ValueError):
                val = int(args[idx + 1])
                if val >= 128:
                    return val
        elif arg.startswith("--max-context="):
            with suppress(ValueError):
                val = int(arg.split("=", 1)[1])
                if val >= 128:
                    return val
    return None


def _replace_max_context_in_args(args: list[str], max_context: int) -> list[str]:
    """Return a copy of ``args`` with ``--max-context`` updated (or appended)."""
    updated = [str(a) for a in args]
    for idx, arg in enumerate(updated):
        if arg == "--max-context" and idx + 1 < len(updated):
            updated[idx + 1] = str(max_context)
            return updated
        if arg.startswith("--max-context="):
            updated[idx] = f"--max-context={max_context}"
            return updated
    updated.extend(["--max-context", str(max_context)])
    return updated


def _default_strata_profile_dirs() -> tuple[Path, ...]:
    return (
        Path.home() / ".local" / "state" / "strata" / "launch",
        Path.home() / ".config" / "strata" / "launch-presets",
    )


def _has_symlink_component(path: Path, root: Path) -> bool:
    """Return True if ``root``, ``path``, or any intermediate component is a symlink."""
    if root.is_symlink() or path.is_symlink():
        return True
    abs_root = root.expanduser().absolute()
    abs_path = path.expanduser().absolute()
    if abs_path.is_relative_to(abs_root):
        cursor = abs_root
        for part in abs_path.relative_to(abs_root).parts:
            cursor = cursor / part
            if cursor.is_symlink():
                return True
    return False


def validate_strata_profile_path(
    profile_path: str | Path,
    *,
    allowed_dirs: tuple[Path, ...] | None = None,
    configured_profile: Path | None = None,
) -> Path:
    """Confine a Strata launch profile path strictly to trusted launch directories.

    Rejects symlinks, non-JSON files, helper metadata JSONs, and any file outside
    ``~/.local/state/strata/launch``, ``~/.config/strata/launch-presets`` (or explicit
    ``allowed_dirs``), unless it matches the exact server-configured ``configured_profile``.
    """
    raw_str = str(profile_path).strip()
    if not raw_str or "\x00" in raw_str:
        raise TextError("invalid_path", 403, detail="Invalid Strata launch profile path.")
    candidate = Path(raw_str).expanduser()
    if not candidate.is_absolute():
        raise TextError("invalid_path", 403, detail="Strata launch profile path must be absolute.")
    if candidate.is_symlink():
        raise TextError("invalid_path", 403, detail="Refusing symlink Strata launch profile.")
    if candidate.suffix.lower() != ".json" or candidate.name.lower().endswith(
        _STRATA_IGNORED_JSON_SUFFIXES
    ):
        raise TextError(
            "invalid_path", 403, detail="Strata profile must be a launch .json profile."
        )
    if not candidate.is_file():
        raise TextError("model_required", 422, detail="No valid Strata launch profile found.")

    resolved = candidate.resolve()

    if configured_profile is not None:
        cfg_path = configured_profile.expanduser()
        if not cfg_path.is_symlink() and cfg_path.is_file() and resolved == cfg_path.resolve():
            return resolved

    roots = allowed_dirs if allowed_dirs is not None else _default_strata_profile_dirs()
    for root in roots:
        if not root.is_dir() or root.is_symlink():
            continue
        if _has_symlink_component(candidate, root):
            continue
        resolved_root = root.resolve()
        if resolved.is_relative_to(resolved_root):
            return resolved

    raise TextError(
        "invalid_path",
        403,
        detail="Strata profile path must reside in a trusted Strata launch directory.",
    )


def update_strata_profile_max_context(
    profile_path: Path,
    max_context: int,
    *,
    allowed_dirs: tuple[Path, ...] | None = None,
    configured_profile: Path | None = None,
) -> int:
    """Atomically update ``--max-context`` in a Strata launch JSON profile.

    Returns the previous configured ``--max-context`` (or ``DEFAULT_STRATA_PROFILE_CONTEXT``).
    """
    if max_context < 512 or max_context > 262_144:
        raise TextError(
            "context_limit_exceeded",
            422,
            detail=f"Strata max_context must be between 512 and 262144 (got {max_context}).",
        )
    if profile_path.is_symlink() or not profile_path.is_file():
        raise TextError("invalid_path", 403, detail="Invalid Strata launch profile path.")
    if allowed_dirs is not None or configured_profile is not None:
        profile_path = validate_strata_profile_path(
            profile_path,
            allowed_dirs=allowed_dirs,
            configured_profile=configured_profile,
        )
    try:
        data = json.loads(profile_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise TextError(
            "model_load_failed", 422, detail=f"Cannot read Strata profile: {exc}"
        ) from None
    if not isinstance(data, dict):
        raise TextError("model_load_failed", 422, detail="Strata profile JSON must be an object.")

    raw_args = [str(a) for a in (data.get("args") or [])]
    previous = _extract_max_context_from_args(raw_args) or DEFAULT_STRATA_PROFILE_CONTEXT
    data["args"] = _replace_max_context_in_args(raw_args, max_context)
    for mirror_key in ("args_written", "args_derived"):
        if isinstance(data.get(mirror_key), list):
            data[mirror_key] = _replace_max_context_in_args(
                [str(a) for a in data[mirror_key]], max_context
            )

    payload = json.dumps(data, indent=1) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{profile_path.name}.", suffix=".tmp", dir=str(profile_path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, profile_path)
    except Exception:
        with suppress(OSError):
            os.unlink(tmp_name)
        raise
    return previous


def _is_strata_oom_log(log_text: str) -> bool:
    low = (log_text or "").lower()
    return any(marker in low for marker in _STRATA_OOM_MARKERS)


def _is_q4_lite_profile(arch: str, exe: str) -> bool:
    combined = f"{arch} {exe}".lower()
    return "q4_lite" in combined or "q4-lite" in combined


def _strata_profile_info(path: Path) -> dict[str, str | int | None] | None:
    """Validate a Strata run config JSON and verify its referenced model file exists."""
    try:
        if not path.is_file() or path.is_symlink():
            return None
        if path.name.lower().endswith(_STRATA_IGNORED_JSON_SUFFIXES):
            return None
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            return None
        model_name = str(data.get("model_name") or path.stem).strip()
        args = [str(a) for a in (data.get("args") or [])]
        native_path: Path | None = None
        for idx, arg in enumerate(args):
            if arg == "--native" and idx + 1 < len(args):
                native_path = Path(args[idx + 1]).expanduser()
        if native_path is not None and not native_path.is_file():
            return None
        parsed_ctx = _extract_max_context_from_args(args) or DEFAULT_STRATA_PROFILE_CONTEXT
        arch = str(data.get("arch") or "")
        exe = str(data.get("exe") or "")
        max_ctx = (
            MAX_STRATA_Q4_LITE_CONTEXT
            if _is_q4_lite_profile(arch, exe)
            else max(MAX_STRATA_CONTEXT, parsed_ctx)
        )
        return {
            "path": str(path.absolute()),
            "id": path.stem,
            "model_name": model_name,
            "context_size": parsed_ctx,
            "context_length": parsed_ctx,
            "max_context_length": max_ctx,
            "arch": arch,
        }
    except Exception:
        return None


def discover_strata_profiles(search_dirs: tuple[Path, ...] | None = None) -> list[dict]:
    """Discover valid local Strata launch configs whose weight files exist on disk."""
    dirs = search_dirs or _default_strata_profile_dirs()
    found: list[tuple[int, float, dict]] = []
    seen: set[str] = set()
    for directory in dirs:
        if not directory.is_dir():
            continue
        with suppress(OSError):
            for entry in sorted(directory.glob("*.json")):
                if entry.name.lower().endswith(_STRATA_IGNORED_JSON_SUFFIXES):
                    continue
                resolved = str(entry.absolute())
                if resolved in seen:
                    continue
                info = _strata_profile_info(entry)
                if info is None:
                    continue
                seen.add(resolved)
                # Prefer qwen4 profiles first, then most recently modified.
                name_low = f"{info['id']} {info['model_name']} {info.get('arch', '')}".lower()
                priority = 0 if "qwen4" in name_low else 1
                mtime = 0.0
                with suppress(OSError):
                    mtime = entry.stat().st_mtime
                found.append((priority, -mtime, info))
    found.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in found]


class StrataStatus(WireModel):
    """Runtime status snapshot for a managed local Strata server."""

    engine: str = "strata"
    installed: bool = False
    configured: bool = False
    running: bool = False
    available: bool = False
    endpoint_url: str = f"http://127.0.0.1:{DEFAULT_STRATA_MANAGED_PORT}/v1"
    pid: int | None = None
    version: str | None = None
    binary_path: str | None = None
    profile_path: str | None = None
    model_name: str | None = None
    model_id: str | None = None
    context_size: int | None = None
    context_length: int | None = None
    max_context_length: int | None = None
    requested_context_length: int | None = None
    context_clamped: bool = False
    available_profiles: list[dict] = Field(default_factory=list)
    last_error_code: str | None = None
    last_error_detail: str | None = None
    stderr_tail: list[str] = Field(default_factory=list)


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
        max_context_length=MAX_STRATA_CONTEXT,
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
        max_context_length=MAX_STRATA_CONTEXT,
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


def _collect_pgid_pids(pgid: int) -> list[int]:
    """Return PIDs currently belonging to process group ``pgid`` on Linux."""
    pids: list[int] = []
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return pids
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        with suppress(OSError, ProcessLookupError):
            if os.getpgid(pid) == pgid:
                pids.append(pid)
    return pids


def _find_orphan_strata_pids(port: int, exclude_pids: set[int] | None = None) -> list[int]:
    """Find user-owned Strata server/engine processes that could still be holding VRAM."""
    excluded = set(exclude_pids or ())
    excluded.add(os.getpid())
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return []
    my_uid = os.getuid() if hasattr(os, "getuid") else None
    found: list[int] = []
    port_str = str(port)
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid in excluded:
            continue
        with suppress(OSError, ValueError):
            if my_uid is not None and entry.stat().st_uid != my_uid:
                continue
            raw_cmd = (entry / "cmdline").read_bytes()
            if not raw_cmd:
                continue
            argv = [
                part.decode("utf-8", errors="ignore") for part in raw_cmd.split(b"\x00") if part
            ]
            if not argv:
                continue
            exe = argv[0]
            exe_name = Path(exe).name.lower()
            is_strata_serve = exe_name == "strata" and "serve" in argv[1:]
            is_strata_runtime = (
                "/.local/share/strata/" in exe
                or exe_name in {"strata-engine", "strata-server"}
                or (exe_name == "strata" and port_str in argv[1:])
            )
            if is_strata_serve or is_strata_runtime:
                found.append(pid)
    return found


async def _terminate_pids_gracefully(pids: list[int], timeout: float = 2.0) -> list[int]:
    """Send SIGTERM, wait up to ``timeout`` seconds, then SIGKILL any surviving PIDs."""
    alive: list[int] = []
    for pid in dict.fromkeys(pids):
        if pid <= 1 or pid == os.getpid():
            continue
        with suppress(ProcessLookupError, PermissionError, OSError):
            os.kill(pid, signal.SIGTERM)
            alive.append(pid)
    if not alive:
        return []
    deadline = asyncio.get_running_loop().time() + max(0.1, float(timeout))
    remaining = list(alive)
    while remaining and asyncio.get_running_loop().time() < deadline:
        still: list[int] = []
        for pid in remaining:
            try:
                os.kill(pid, 0)
                still.append(pid)
            except ProcessLookupError:
                continue
            except PermissionError:
                still.append(pid)
            except OSError:
                continue
        remaining = still
        if remaining:
            await asyncio.sleep(0.1)
    for pid in remaining:
        with suppress(ProcessLookupError, PermissionError, OSError):
            os.kill(pid, signal.SIGKILL)
    if remaining:
        kill_deadline = asyncio.get_running_loop().time() + 1.5
        while remaining and asyncio.get_running_loop().time() < kill_deadline:
            still = []
            for pid in remaining:
                try:
                    os.kill(pid, 0)
                    still.append(pid)
                except OSError:
                    continue
            remaining = still
            if remaining:
                await asyncio.sleep(0.05)
    return alive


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
        binary: str | Path | None = None,
        profile_path: str | Path | None = None,
        allowed_profile_dirs: tuple[Path, ...] | None = None,
        host: str | None = None,
        port: int | None = None,
        startup_timeout: float = 180.0,
        kill_orphans: bool | None = None,
    ):
        self.base_url, self.endpoint_url = normalize_strata_base_url(url)
        parsed = urlsplit(self.base_url)
        self.host = host or parsed.hostname or "127.0.0.1"
        self.port = port or parsed.port or DEFAULT_STRATA_MANAGED_PORT
        self._injected_client = client is not None
        self._kill_orphans = kill_orphans
        self.client = client or strata_client_for(self.base_url, read_timeout=timeout)
        self._read_timeout = timeout
        self.api_style = api_style
        self.preset: StrataPresetConfig | None = (
            build_strata_preset(preset) if isinstance(preset, str) else preset
        )
        self.binary: Path | None = (
            Path(binary).expanduser() if binary is not None else resolve_strata_binary()
        )
        self.profile_path: Path | None = (
            Path(profile_path).expanduser() if profile_path is not None else None
        )
        self._configured_profile: Path | None = self.profile_path
        self._allowed_profile_dirs: tuple[Path, ...] | None = allowed_profile_dirs
        self.startup_timeout = startup_timeout
        self.process: asyncio.subprocess.Process | None = None
        self._active_profile: Path | None = None
        self._log = None
        self._last_startup_log: str = ""
        self._lock = asyncio.Lock()
        self._streams: set[httpx.Response] = set()
        self.version: str | None = None
        self.model: str | None = None
        self.active_model_id: str | None = None
        self.context_size: int | None = None
        self.last_requested_context: int | None = None
        self.context_clamped: bool = False
        self.execution_device: str | None = None
        self.last_error_code: str | None = None
        self.last_error_detail: str | None = None

    @property
    def is_running(self) -> bool:
        return self.process is not None and self.process.returncode is None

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
        raw = self._read_stderr_tail(16384)
        text = raw.decode("utf-8", errors="replace") if raw else self._last_startup_log
        if not text:
            return []
        lines = [line.rstrip() for line in text.splitlines() if line.strip()]
        return lines[-max_lines:]

    async def _terminate_process(self) -> list[int]:
        proc = self.process
        self.process = None
        self._active_profile = None
        self.model = None
        self.active_model_id = None
        self.context_size = None
        self.execution_device = None
        self.last_requested_context = None
        self.context_clamped = False
        terminated_pids: list[int] = []
        if proc is not None:
            pgid: int | None = None
            with suppress(ProcessLookupError, OSError):
                pgid = os.getpgid(proc.pid)
            if pgid is not None:
                terminated_pids.extend(_collect_pgid_pids(pgid))
            if isinstance(proc.pid, int) and proc.pid not in terminated_pids:
                terminated_pids.append(proc.pid)
            if proc.returncode is None:
                signaled = False
                if pgid is not None:
                    with suppress(ProcessLookupError, OSError):
                        os.killpg(pgid, signal.SIGTERM)
                        signaled = True
                if not signaled:
                    with suppress(ProcessLookupError, OSError):
                        proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except TimeoutError:
                    killed = False
                    if pgid is not None:
                        with suppress(ProcessLookupError, OSError):
                            os.killpg(pgid, signal.SIGKILL)
                            killed = True
                    if not killed:
                        with suppress(ProcessLookupError, OSError):
                            proc.kill()
                    with suppress(TimeoutError, OSError):
                        await asyncio.wait_for(proc.wait(), timeout=3.0)
            else:
                with suppress(Exception):
                    await proc.wait()
        should_kill_orphans = (
            self._kill_orphans
            if self._kill_orphans is not None
            else (not self._injected_client and "PYTEST_CURRENT_TEST" not in os.environ)
        )
        if should_kill_orphans:
            # Also clean up any detached child or previously orphaned Strata workers on this host.
            orphan_pids = _find_orphan_strata_pids(self.port)
            if orphan_pids:
                terminated_pids.extend(await _terminate_pids_gracefully(orphan_pids, timeout=2.0))
        if self._log is not None:
            with suppress(OSError):
                self._log.close()
            self._log = None
        return list(dict.fromkeys(terminated_pids))

    async def start_process(
        self,
        profile_path: str | Path | None = None,
        *,
        max_context: int | None = None,
    ) -> BackendInfo:
        """Start (or reload) a managed local ``strata serve`` subprocess on loopback.

        When ``max_context`` is supplied and differs from the launch profile's
        ``--max-context``, updates the profile JSON atomically and restarts Strata.
        If startup fails due to VRAM/OOM, rolls back ``--max-context`` automatically.
        """
        async with self._lock:
            executable = self.binary or resolve_strata_binary()
            if executable is None or not executable.is_file() or not os.access(executable, os.X_OK):
                detail = "Strata CLI binary is not installed or not executable."
                self.last_error_code, self.last_error_detail = "engine_unavailable", detail
                raise TextError("engine_unavailable", 503, detail=detail)

            chosen_profile: Path | None = None
            if profile_path is not None:
                chosen_profile = Path(profile_path).expanduser().absolute()
            elif self.profile_path is not None:
                chosen_profile = self.profile_path.expanduser().absolute()
            else:
                profiles = discover_strata_profiles(self._allowed_profile_dirs)
                if profiles:
                    chosen_profile = Path(profiles[0]["path"])
            if chosen_profile is None:
                detail = "No valid Strata launch profile found on disk."
                self.last_error_code, self.last_error_detail = "model_required", detail
                raise TextError("model_required", 422, detail=detail)
            try:
                chosen_profile = validate_strata_profile_path(
                    chosen_profile,
                    allowed_dirs=self._allowed_profile_dirs,
                    configured_profile=self._configured_profile,
                )
            except TextError as exc:
                self.last_error_code, self.last_error_detail = exc.code, exc.detail
                raise

            profile_info = _strata_profile_info(chosen_profile)
            if profile_info is None:
                detail = f"Invalid Strata profile or missing model files: {chosen_profile.name}"
                self.last_error_code, self.last_error_detail = "model_load_failed", detail
                raise TextError("model_load_failed", 422, detail=detail)

            profile_ctx = int(profile_info.get("context_length") or DEFAULT_STRATA_PROFILE_CONTEXT)
            target_ctx = int(max_context) if max_context is not None else profile_ctx
            previous_ctx: int | None = None
            context_updated = False
            if max_context is not None and target_ctx != profile_ctx:
                previous_ctx = update_strata_profile_max_context(
                    chosen_profile,
                    target_ctx,
                    allowed_dirs=self._allowed_profile_dirs,
                    configured_profile=self._configured_profile,
                )
                context_updated = True
                profile_info = _strata_profile_info(chosen_profile) or profile_info

            if (
                not context_updated
                and self.is_running
                and self._active_profile == chosen_profile
                and self.context_size == target_ctx
            ):
                info = await self.probe()
                if info.available:
                    return info

            await self._terminate_process()
            self.profile_path = chosen_profile
            cmd = [
                str(executable),
                "serve",
                "--profile",
                str(chosen_profile),
                "--host",
                self.host,
                "--port",
                str(self.port),
                "--quiet",
            ]
            try:
                self._last_startup_log = ""
                self._log = tempfile.TemporaryFile()
                self.process = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=self._log,
                    stderr=self._log,
                    start_new_session=True,
                )
                async with asyncio.timeout(self.startup_timeout):
                    while self.process.returncode is None:
                        try:
                            resp = await self.client.get("/v1/models", timeout=2)
                            if resp.status_code == 200:
                                self._active_profile = chosen_profile
                                self.model = str(profile_info["model_name"])
                                live_ctx = target_ctx
                                with suppress(Exception):
                                    payload = resp.json()
                                    items = (
                                        payload.get("data")
                                        if isinstance(payload, dict)
                                        and isinstance(payload.get("data"), list)
                                        else []
                                    )
                                    if items and isinstance(items[0], dict):
                                        reported = (
                                            items[0].get("context_length")
                                            or items[0].get("max_model_len")
                                            or (items[0].get("limit") or {}).get("context")
                                        )
                                        if (
                                            isinstance(reported, int)
                                            and not isinstance(reported, bool)
                                            and reported >= 128
                                        ):
                                            live_ctx = reported
                                self.context_size = live_ctx
                                self.last_requested_context = target_ctx
                                self.context_clamped = bool(
                                    max_context is not None and live_ctx < target_ctx
                                )
                                if self.context_clamped:
                                    with suppress(Exception):
                                        update_strata_profile_max_context(chosen_profile, live_ctx)
                                self.execution_device = "CUDA0"
                                self.version = resp.headers.get("x-strata-version") or "strata-v1"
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
                        await asyncio.sleep(0.35)
                raw_log = self._read_stderr_tail()
                self._last_startup_log = raw_log.decode("utf-8", errors="replace")
                tail = " | ".join(self.recent_stderr_lines(4)) or "strata serve exited early"
                await self._terminate_process()
                if context_updated and previous_ctx is not None:
                    with suppress(Exception):
                        update_strata_profile_max_context(chosen_profile, previous_ctx)
                if _is_strata_oom_log(self._last_startup_log):
                    detail = (
                        f"Insufficient VRAM for Strata context length {target_ctx}. "
                        f"Try a lower n_ctx (e.g. 16384 or 32768). ({tail[:180]})"
                    )
                    self.last_error_code, self.last_error_detail = "out_of_memory", detail
                    raise TextError("out_of_memory", 503, detail=detail)
                self.last_error_code, self.last_error_detail = "model_load_failed", tail[:320]
                raise TextError("model_load_failed", 502, detail=self.last_error_detail)
            except TimeoutError:
                raw_log = self._read_stderr_tail()
                self._last_startup_log = raw_log.decode("utf-8", errors="replace")
                await self._terminate_process()
                if context_updated and previous_ctx is not None:
                    with suppress(Exception):
                        update_strata_profile_max_context(chosen_profile, previous_ctx)
                detail = f"Strata startup timed out after {int(self.startup_timeout)}s"
                self.last_error_code, self.last_error_detail = "model_load_failed", detail
                raise TextError("model_load_failed", 502, detail=detail) from None
            except OSError as exc:
                await self._terminate_process()
                if context_updated and previous_ctx is not None:
                    with suppress(Exception):
                        update_strata_profile_max_context(chosen_profile, previous_ctx)
                detail = f"Failed to spawn strata serve: {exc}"
                self.last_error_code, self.last_error_detail = "engine_unavailable", detail
                raise TextError("engine_unavailable", 503, detail=detail) from None
            except TextError:
                raise
            except BaseException:
                await self._terminate_process()
                raise

    async def stop_process(self) -> list[int]:
        """Stop the managed local Strata subprocess (and orphan workers) without closing HTTP."""
        await self.cancel()
        async with self._lock:
            return await self._terminate_process()

    async def status(self) -> StrataStatus:
        executable = self.binary or resolve_strata_binary()
        profiles = discover_strata_profiles()
        info = await self.probe()
        active_prof = self._active_profile or self.profile_path
        if active_prof is None and profiles:
            active_prof = Path(profiles[0]["path"])
        prof_info = _strata_profile_info(active_prof) if active_prof is not None else None
        model_name = self.model or (str(prof_info["model_name"]) if prof_info else None)
        profile_ctx = (
            int(prof_info["context_length"])
            if prof_info and prof_info.get("context_length")
            else None
        )
        # When running, prefer live loaded context; when stopped, always read fresh profile JSON.
        ctx = self.context_size if (self.is_running and self.context_size) else profile_ctx
        if ctx is None and self.is_running:
            ctx = DEFAULT_STRATA_PROFILE_CONTEXT
        if prof_info and prof_info.get("max_context_length"):
            max_ctx = int(prof_info["max_context_length"])
        else:
            max_ctx = max(MAX_STRATA_CONTEXT, ctx) if ctx is not None else MAX_STRATA_CONTEXT
        return StrataStatus(
            engine=self.id,
            installed=executable is not None,
            configured=active_prof is not None or self._injected_client,
            running=self.is_running,
            available=info.available,
            endpoint_url=self.endpoint_url,
            pid=self.process.pid if self.is_running and self.process is not None else None,
            version=info.version,
            binary_path=str(executable) if executable else None,
            profile_path=str(active_prof) if active_prof else None,
            model_name=model_name,
            model_id=self.active_model_id,
            context_size=ctx,
            context_length=ctx,
            max_context_length=max_ctx,
            requested_context_length=self.last_requested_context if self.is_running else None,
            context_clamped=bool(self.context_clamped) if self.is_running else False,
            available_profiles=profiles,
            last_error_code=self.last_error_code,
            last_error_detail=self.last_error_detail,
            stderr_tail=self.recent_stderr_lines(15),
        )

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

        effective_thinking = (
            parameters.enable_thinking
            if parameters.enable_thinking is not None
            else parameters.thinking
        )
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
        if effective_thinking is False:
            body["chat_template_kwargs"] = {"enable_thinking": False}
            body["reasoning_effort"] = "none"
        elif effective_thinking is True:
            body["chat_template_kwargs"] = {"enable_thinking": True}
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
        if not self.is_running or self.process is None:
            return ResourceUsage()
        vram_bytes = 0
        with suppress(Exception):
            pgid = os.getpgid(self.process.pid)
            rows = await nvidia.query(
                ["--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"]
            )
            for row in rows:
                if len(row) != 2:
                    continue
                with suppress(ValueError, OSError):
                    if os.getpgid(int(row[0])) == pgid:
                        vram_bytes += int(row[1]) * 1024**2
        return ResourceUsage(vram_bytes=vram_bytes)

    async def stop(self) -> None:
        await self.stop_process()
        await self.client.aclose()
