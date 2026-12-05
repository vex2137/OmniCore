"""Automatic GGUF layer offload estimation and CUDA OOM retry helpers."""

from __future__ import annotations

import math
import re
from contextlib import suppress
from pathlib import Path

from omnicore.text.gguf import read_gguf, total_gguf_size_bytes

OFFLOAD_MODES = ("auto", "max", "manual", "cpu")
MAX_OOM_RETRIES = 3

_OOM_PATTERNS = (
    "out of memory",
    "insufficient memory",
    "cudamalloc failed",
    "cudaerrormemoryallocation",
    "failed to allocate cuda",
    "ggml_backend_cuda_buffer_type_alloc_buffer",
)

_UNSUPPORTED_ARCH_PATTERNS = (
    "unknown model architecture",
    "unsupported model architecture",
    "arch not supported",
    "unknown architecture",
    "error loading model: unknown",
)

_INVALID_ARG_PATTERNS = (
    "invalid argument",
    "unknown argument",
    "error while handling argument",
    "unrecognized option",
    "unknown option",
)

_CUDA_CRASH_PATTERNS = (
    "an illegal memory access",
    "illegal memory access",
    "cudaerrorillegaladdress",
    "ggml_backend_cuda_synchronize",
)

_DIAGNOSTIC_SIGNAL_PATTERNS = (
    *_OOM_PATTERNS,
    *_CUDA_CRASH_PATTERNS,
    *_UNSUPPORTED_ARCH_PATTERNS,
    *_INVALID_ARG_PATTERNS,
    "failed to load model",
    "failed to open",
    "no such file",
    "cannot open",
    "cuda error",
    "ggml_cuda",
    "error:",
    "fatal:",
)

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def resolve_offload_mode(parameters) -> str:
    """Resolve explicit or legacy offload mode from generation parameters."""
    explicit = getattr(parameters, "gpu_offload_mode", None)
    if explicit in OFFLOAD_MODES:
        return explicit
    device = getattr(parameters, "device", "cpu")
    layers = getattr(parameters, "gpu_layers", 0)
    if device == "cpu":
        return "cpu"
    if device == "auto":
        return "auto"
    if layers >= 999:
        return "max"
    return "manual"


def _meta_int(inner: dict, architecture: str | None, suffix: str) -> int | None:
    if architecture:
        val = inner.get(f"{architecture}.{suffix}")
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return val
    for key, val in inner.items():
        if (
            isinstance(key, str)
            and key.endswith(f".{suffix}")
            and isinstance(val, int)
            and not isinstance(val, bool)
            and val > 0
        ):
            return val
    return None


def _meta_int_list(inner: dict, architecture: str | None, suffix: str) -> list[int] | None:
    candidates = []
    if architecture:
        candidates.append(inner.get(f"{architecture}.{suffix}"))
    for key, val in inner.items():
        if isinstance(key, str) and key.endswith(f".{suffix}"):
            candidates.append(val)
    for val in candidates:
        if (
            isinstance(val, list)
            and val
            and all(isinstance(item, int) and not isinstance(item, bool) for item in val)
        ):
            return val
    return None


def _kv_layer_counts(layout: dict) -> tuple[int, int]:
    """Return (attention_kv_layers, recurrent_ssm_layers) for standard or hybrid models."""
    block_count = layout.get("block_count") or 32
    kv_attn = layout.get("kv_attention_layers")
    if isinstance(kv_attn, int) and not isinstance(kv_attn, bool) and kv_attn >= 0:
        kv_layers = min(block_count, kv_attn)
        return kv_layers, max(0, block_count - kv_layers)
    interval = layout.get("full_attention_interval")
    if isinstance(interval, int) and not isinstance(interval, bool) and interval >= 2:
        kv_layers = max(1, block_count // interval)
    else:
        kv_layers = block_count
    ssm_layers = max(0, block_count - kv_layers)
    return kv_layers, ssm_layers


def estimate_kv_bytes_per_token(layout: dict) -> int:
    """Estimate FP16 KV cache bytes per context token across attention layers."""
    head_kv = layout.get("head_count_kv")
    if head_kv:
        kv_layers, _ = _kv_layer_counts(layout)
        key_len = layout.get("key_length") or 128
        val_len = layout.get("value_length") or key_len
        bytes_per_token_per_layer = head_kv * (key_len + val_len) * 2
        return max(1024, kv_layers * bytes_per_token_per_layer)
    size_bytes = layout.get("file_size_bytes") or 0
    return max(64 * 1024, int(size_bytes / 16384))


def estimate_ssm_state_bytes(layout: dict) -> int:
    """Estimate fixed recurrent state VRAM for hybrid SSM/DeltaNet/shortconv layers."""
    if not layout.get("head_count_kv"):
        return 0
    _, ssm_layers = _kv_layer_counts(layout)
    if layout.get("shortconv_l_cache") is not None or layout.get("kv_attention_layers") is not None:
        return ssm_layers * 256 * 1024
    return ssm_layers * 4 * 1024**2


def layout_from_metadata(meta: dict, arch: str | None, size_bytes: int) -> dict:
    """Build a uniform GGUF layout dictionary from parsed header metadata."""
    kv_list = _meta_int_list(meta, arch, "attention.head_count_kv")
    kv_attention_layers: int | None = None
    if kv_list is not None:
        positive = [v for v in kv_list if v > 0]
        kv_attention_layers = len(positive)
        head_count_kv = max(1, round(sum(positive) / len(positive))) if positive else 0
    else:
        head_count_kv = _meta_int(meta, arch, "attention.head_count_kv") or _meta_int(
            meta, arch, "attention.head_count"
        )
    return {
        "file_size_bytes": size_bytes,
        "architecture": arch,
        "block_count": _meta_int(meta, arch, "block_count"),
        "full_attention_interval": _meta_int(meta, arch, "full_attention_interval"),
        "kv_attention_layers": kv_attention_layers,
        "head_count_kv": head_count_kv,
        "key_length": _meta_int(meta, arch, "attention.key_length") or 128,
        "value_length": _meta_int(meta, arch, "attention.value_length")
        or _meta_int(meta, arch, "attention.key_length")
        or 128,
        "sliding_window": _meta_int(meta, arch, "attention.sliding_window"),
        "shortconv_l_cache": _meta_int(meta, arch, "shortconv.l_cache"),
        "embedding_length": _meta_int(meta, arch, "embedding_length"),
    }


def inspect_gguf_layout(path: Path) -> dict | None:
    """Read GGUF header layout hints safely without loading tensor weights."""
    try:
        if not path.is_file():
            return None
        size_bytes = total_gguf_size_bytes(path)
        if path.stat().st_size < 64:
            return None
        with path.open("rb") as stream:
            info = read_gguf(stream)
    except Exception:
        return None
    meta = info.get("metadata", {}) if isinstance(info, dict) else {}
    if not isinstance(meta, dict):
        meta = {}
    arch = info.get("architecture") if isinstance(info, dict) else None
    return layout_from_metadata(meta, arch, size_bytes)


def estimate_kv_cache_bytes(layout: dict, context_size: int) -> int:
    """Estimate FP16 KV cache VRAM footprint for the configured context size."""
    return max(1, context_size * estimate_kv_bytes_per_token(layout)) + estimate_ssm_state_bytes(
        layout
    )


def estimate_auto_gpu_layers(
    path: Path,
    context_size: int,
    fallback_layers: int,
    free_vram_bytes: int | None,
    layout: dict | None = None,
) -> tuple[int, int | None, str]:
    """Estimate safe GPU layer count from VRAM budget, weights, KV cache, and overhead."""
    info = layout if layout is not None else inspect_gguf_layout(path)
    if not info or not info.get("file_size_bytes"):
        return max(1, fallback_layers or 99), None, "fallback_default"
    total_layers = info.get("block_count")
    total_with_output = total_layers + 1 if total_layers else None
    if free_vram_bytes is None or free_vram_bytes <= 0:
        if total_with_output:
            chosen = (
                min(fallback_layers, total_with_output) if fallback_layers else total_with_output
            )
            return max(1, chosen), total_with_output, "vram_unknown"
        return max(1, fallback_layers or 99), None, "vram_unknown"

    overhead = max(512 * 1024**2, int(free_vram_bytes * 0.10))
    compute_buffer = 256 * 1024**2
    vram_budget = max(0, free_vram_bytes - overhead - compute_buffer)
    kv_total = estimate_kv_cache_bytes(info, context_size)
    weights_bytes = info["file_size_bytes"]

    if not total_layers:
        full_cost = int(weights_bytes * 1.05) + kv_total
        if full_cost <= vram_budget:
            return max(1, fallback_layers or 99), None, "fits_in_vram"
        ratio = max(0.05, min(0.95, vram_budget / max(1, full_cost)))
        est = max(1, int((fallback_layers or 32) * ratio))
        return est, None, "vram_partial_offload"

    full_cost = int(weights_bytes * 1.03) + kv_total
    if full_cost <= vram_budget:
        return total_with_output, total_with_output, "fits_in_vram"

    per_layer_weights = weights_bytes / (total_layers + 1)
    per_layer_kv = kv_total / max(1, total_layers)
    per_layer_cost = max(1.0, per_layer_weights + per_layer_kv)
    fit = math.floor(vram_budget / per_layer_cost)
    chosen = max(1, min(total_layers, fit))
    return chosen, total_with_output, "vram_partial_offload"


def parse_startup_layers(log_text: str) -> tuple[int | None, int | None]:
    """Parse (offloaded_layers, total_layers) from llama-server startup logs."""
    if not log_text:
        return None, None
    offload = re.search(r"offloaded\s+(\d+)/(\d+)\s+layers", log_text)
    if offload:
        return int(offload[1]), int(offload[2])
    n_layer = re.search(r"n_layer\s*=\s*(\d+)", log_text)
    if n_layer:
        with suppress(ValueError):
            return None, int(n_layer[1])
    repeating = re.search(r"offloading\s+(\d+)\s+repeating layers", log_text)
    if repeating:
        return int(repeating[1]), None
    return None, None


def is_cuda_oom_log(log: bytes | str) -> bool:
    """Detect CUDA/VRAM out-of-memory failures from engine stderr logs."""
    if isinstance(log, (bytes, bytearray)):
        text = log.decode("utf-8", errors="replace")
    else:
        text = str(log)
    lowered = text.casefold()
    return any(pattern in lowered for pattern in _OOM_PATTERNS)


def is_cuda_illegal_memory_access_log(log: bytes | str) -> bool:
    """Detect CUDA illegal memory access / kernel crash failures in stderr logs."""
    if isinstance(log, (bytes, bytearray)):
        text = log.decode("utf-8", errors="replace")
    else:
        text = str(log)
    lowered = text.casefold()
    return any(pattern in lowered for pattern in _CUDA_CRASH_PATTERNS)


def is_unsupported_architecture_log(log: bytes | str) -> bool:
    """Detect unsupported GGUF architecture errors from llama-server startup logs."""
    if isinstance(log, (bytes, bytearray)):
        text = log.decode("utf-8", errors="replace")
    else:
        text = str(log)
    lowered = text.casefold()
    return any(pattern in lowered for pattern in _UNSUPPORTED_ARCH_PATTERNS)


def is_invalid_argument_log(log: bytes | str) -> bool:
    """Detect CLI flag / argument errors from llama-server startup logs."""
    if isinstance(log, (bytes, bytearray)):
        text = log.decode("utf-8", errors="replace")
    else:
        text = str(log)
    lowered = text.casefold()
    return any(pattern in lowered for pattern in _INVALID_ARG_PATTERNS)


def extract_error_diagnostic(log: bytes | str, *, max_chars: int = 320) -> str | None:
    """Extract a concise, actionable diagnostic snippet from engine stderr output."""
    if isinstance(log, (bytes, bytearray)):
        text = log.decode("utf-8", errors="replace")
    else:
        text = str(log or "")
    cleaned = _ANSI_ESCAPE_RE.sub("", text)
    lines = [" ".join(line.split()) for line in cleaned.splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return None
    highlighted: list[str] = []
    for line in lines:
        lowered = line.casefold()
        if any(pattern in lowered for pattern in _DIAGNOSTIC_SIGNAL_PATTERNS):
            if line not in highlighted:
                highlighted.append(line)
    chosen = highlighted[-3:] if highlighted else lines[-3:]
    summary = " | ".join(chosen)
    if len(summary) > max_chars:
        summary = summary[: max_chars - 3].rstrip() + "..."
    return summary


def next_stepdown_layers(current_layers: int, detected_total: int | None) -> int | None:
    """Compute strictly smaller positive GPU layer count for bounded OOM retry."""
    if current_layers <= 1:
        return None
    if detected_total and 0 < detected_total < current_layers:
        return max(1, int(detected_total * 0.80))
    step = max(1, (current_layers + 4) // 5)
    nxt = current_layers - step
    return max(1, nxt) if nxt < current_layers else current_layers - 1
