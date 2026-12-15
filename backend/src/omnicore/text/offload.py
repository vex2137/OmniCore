"""Automatic GGUF layer offload estimation and CUDA OOM retry helpers."""

from __future__ import annotations

import math
import os
import re
from contextlib import suppress
from pathlib import Path

from omnicore.text.gguf import _safe_read_gguf_info, total_gguf_size_bytes

OFFLOAD_MODES = ("auto", "max", "manual", "cpu")
MAX_OOM_RETRIES = 3

_KV_BYTES_PER_ELEM: dict[str, float] = {
    "f32": 4.0,
    "f16": 2.0,
    "bf16": 2.0,
    "q8_0": 1.0625,
    "q5_1": 0.75,
    "q5_0": 0.6875,
    "q4_1": 0.625,
    "q4_0": 0.5625,
    "iq4_nl": 0.5625,
}


def recommended_batch_sizes(context_size: int, *, is_moe: bool = False) -> tuple[int, int]:
    """Return bounded ``(batch_size, ubatch_size)`` for chunked long-context prefill."""
    if context_size > 131_072:
        return 512, 128
    if context_size >= 65_536:
        return 1024, (128 if is_moe else 256)
    return 2048, (256 if is_moe else 512)


def resolve_rope_yarn_params(
    context_size: int,
    native_ctx: int | None,
    *,
    rope_scaling: str | None = None,
    rope_scale: float | None = None,
    rope_freq_base: float | None = None,
    yarn_orig_ctx: int | None = None,
) -> tuple[str | None, float | None, float | None, int | None]:
    """Resolve ``(rope_scaling, rope_scale, rope_freq_base, yarn_orig_ctx)`` for llama-server.

    Automatically activates YaRN when ``context_size > native_ctx`` and ``rope_scaling`` is
    ``None`` or ``"auto"``, preventing attention degradation past a model's training window.
    """
    mode = (rope_scaling or "").strip().lower() or None
    if mode == "none":
        return None, None, rope_freq_base, None

    valid_native = native_ctx if (isinstance(native_ctx, int) and native_ctx >= 512) else None
    if mode in (None, "auto"):
        if valid_native is not None and context_size > valid_native:
            orig = yarn_orig_ctx or valid_native
            scale = rope_scale if rope_scale is not None else round(context_size / orig, 4)
            return "yarn", scale, rope_freq_base, orig
        if rope_scale is not None and rope_scale > 1.0:
            orig = yarn_orig_ctx or valid_native
            return "yarn", rope_scale, rope_freq_base, orig
        return None, None, rope_freq_base, None

    if mode == "yarn":
        orig = yarn_orig_ctx or valid_native
        scale = rope_scale
        if scale is None and orig is not None and context_size > orig:
            scale = round(context_size / orig, 4)
        return "yarn", scale, rope_freq_base, orig

    if mode == "linear":
        scale = rope_scale
        if scale is None and valid_native is not None and context_size > valid_native:
            scale = round(context_size / valid_native, 4)
        return "linear", scale, rope_freq_base, None

    return None, None, rope_freq_base, None


def _parse_cpu_id_list(spec: str) -> list[int]:
    ids: list[int] = []
    for part in spec.strip().split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
            if hi >= lo >= 0:
                ids.extend(range(lo, hi + 1))
        else:
            ids.append(int(part))
    return sorted(set(ids))


def detect_p_core_topology() -> tuple[int, int, list[int] | None]:
    """Detect hybrid CPU P-core topology: ``(physical_p_cores, logical_p_cores, p_core_cpu_ids)``.

    On Intel hybrid CPUs (e.g. i5-14400F: ``cpu_core/cpus = 0-11``, ``cpu_atom/cpus = 12-15``):
    - ``physical_p_cores = 6`` (ideal for decode ``-t 6``)
    - ``logical_p_cores = 12`` (ideal for prefill/batch ``-tb 12``)
    - ``p_core_cpu_ids = [0..11]`` (for ``os.sched_setaffinity`` pinning off E-cores)

    On non-hybrid CPUs returns ``(physical_cores, physical_cores, None)``.
    """
    with suppress(OSError, ValueError):
        pcore_file = Path("/sys/devices/cpu_core/cpus")
        if pcore_file.is_file():
            cpu_ids = _parse_cpu_id_list(pcore_file.read_text(encoding="utf-8"))
            if cpu_ids:
                siblings_file = Path(
                    f"/sys/devices/system/cpu/cpu{cpu_ids[0]}/topology/thread_siblings_list"
                )
                smt = 1
                if siblings_file.is_file():
                    smt = max(1, len(_parse_cpu_id_list(siblings_file.read_text(encoding="utf-8"))))
                physical = max(1, len(cpu_ids) // smt)
                logical = len(cpu_ids)
                atom_file = Path("/sys/devices/cpu_atom/cpus")
                has_ecores = atom_file.is_file() and bool(
                    _parse_cpu_id_list(atom_file.read_text(encoding="utf-8"))
                )
                return physical, logical, (cpu_ids if has_ecores else None)
    # Non-hybrid Linux: count unique physical core IDs.
    with suppress(OSError, ValueError):
        pairs: set[tuple[str, str]] = set()
        for cpu_dir in Path("/sys/devices/system/cpu").glob("cpu[0-9]*"):
            phys = cpu_dir / "topology/physical_package_id"
            core = cpu_dir / "topology/core_id"
            if phys.is_file() and core.is_file():
                pairs.add((phys.read_text().strip(), core.read_text().strip()))
        if pairs:
            physical = max(1, min(len(pairs), 16))
            return physical, physical, None
    fallback = max(1, min((os.cpu_count() or 4) // 2, 16))
    return fallback, fallback, None


def detect_p_core_count() -> int:
    """Return physical performance core (P-core) count for CPU-offloaded MoE execution."""
    return detect_p_core_topology()[0]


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


def estimate_kv_bytes_per_token(
    layout: dict,
    *,
    cache_type_k: str = "f16",
    cache_type_v: str = "f16",
) -> int:
    """Estimate KV cache bytes per context token across attention layers."""
    bpe_k = _KV_BYTES_PER_ELEM.get(cache_type_k, 2.0)
    bpe_v = _KV_BYTES_PER_ELEM.get(cache_type_v, 2.0)
    head_kv = layout.get("head_count_kv")
    if head_kv:
        kv_layers, _ = _kv_layer_counts(layout)
        key_len = layout.get("key_length") or 128
        val_len = layout.get("value_length") or key_len
        bytes_per_token_per_layer = head_kv * (key_len * bpe_k + val_len * bpe_v)
        return max(1024, int(math.ceil(kv_layers * bytes_per_token_per_layer)))
    size_bytes = layout.get("file_size_bytes") or 0
    scale = (bpe_k + bpe_v) / 4.0
    return max(32 * 1024, int(size_bytes / 16384 * scale))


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
        "context_length": _meta_int(meta, arch, "context_length"),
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
        "embedding_length_per_layer_input": _meta_int(
            meta, arch, "embedding_length_per_layer_input"
        ),
        "expert_count": _meta_int(meta, arch, "expert_count"),
        "expert_used_count": _meta_int(meta, arch, "expert_used_count"),
        "nextn_predict_layers": _meta_int(meta, arch, "nextn_predict_layers"),
    }


def inspect_gguf_layout(path: Path) -> dict | None:
    """Read GGUF header layout hints safely without loading tensor weights."""
    try:
        if not path.is_file():
            return None
        size_bytes = total_gguf_size_bytes(path)
        shard1_size = path.stat().st_size
        if shard1_size < 64:
            return None
        info = _safe_read_gguf_info(path)
        if not info:
            return None
    except Exception:
        return None
    meta = info.get("metadata", {}) if isinstance(info, dict) else {}
    if not isinstance(meta, dict):
        meta = {}
    arch = info.get("architecture") if isinstance(info, dict) else None
    layout = layout_from_metadata(meta, arch, size_bytes)
    layout["shard1_size_bytes"] = shard1_size
    return layout


def estimate_kv_cache_bytes(
    layout: dict,
    context_size: int,
    *,
    cache_type_k: str = "f16",
    cache_type_v: str = "f16",
) -> int:
    """Estimate KV cache VRAM footprint for the configured context size and KV quant."""
    return max(
        1,
        context_size
        * estimate_kv_bytes_per_token(layout, cache_type_k=cache_type_k, cache_type_v=cache_type_v),
    ) + estimate_ssm_state_bytes(layout)


def estimate_moe_cpu_layers(
    layout: dict | None,
    *,
    free_vram_bytes: int | None,
    context_size: int = 8192,
    cache_type_k: str = "q8_0",
    cache_type_v: str = "q8_0",
    kv_offload: bool = True,
    mmproj_size_bytes: int = 0,
    draft_size_bytes: int = 0,
    spec_type: str | None = None,
) -> tuple[int | None, str]:
    """Estimate ``--n-cpu-moe N`` for a MoE model on VRAM-constrained GPUs.

    Returns ``(n_cpu_moe, reason)``:
    - ``(0, "fits_in_vram")`` when all MoE layers fit in VRAM.
    - ``(N, "moe_partial_gpu_offload")`` with ``1 <= N < block_count`` to keep
      attention, shared experts, KV cache, mmproj, draft model, and the top
      ``block_count - N`` MoE layers on CUDA while leaving safe VRAM headroom.
    - ``(None, "cpu_moe_all")`` when VRAM only fits non-expert tensors (use ``--cpu-moe``).
    """
    if not layout or not layout.get("block_count"):
        return None, "cpu_moe_all"
    block_count = int(layout["block_count"])
    if block_count <= 1:
        return None, "cpu_moe_all"
    if free_vram_bytes is None or free_vram_bytes <= 0:
        return None, "cpu_moe_all"

    # Qwen4 Engram stores per-layer token embeddings in shard 2 (~10.7 GiB, mmap'd on CPU/SSD).
    # Use shard 1 size as the active model weight footprint when Engram is present.
    total_size = int(layout.get("file_size_bytes") or 0)
    shard1_size = int(layout.get("shard1_size_bytes") or total_size)
    has_engram = bool(layout.get("embedding_length_per_layer_input"))
    active_weights = shard1_size if (has_engram and 0 < shard1_size < total_size) else total_size
    if active_weights < 64 * 1024**2:
        return None, "cpu_moe_all"

    # Calibrated CUDA/activation safety buffer (~480 MiB) — free_vram already excludes desktop apps.
    vram_reserve = 480 * 1024**2
    kv_bytes = (
        estimate_kv_cache_bytes(
            layout, context_size, cache_type_k=cache_type_k, cache_type_v=cache_type_v
        )
        if kv_offload
        else estimate_ssm_state_bytes(layout)
    )
    # Non-expert resident tensors (token_embd, output, norms, attention/SSM, shared experts)
    # represent ~8.5% of active MoE GGUF weights (measured on RTX 4060 with Qwen4-35B-A3B IQ3_S:
    # ~1.58 GiB total non-expert + 16k q8_0 KV + compute, ~410 MiB per MoE layer -> n_cpu_moe=28).
    non_expert_bytes = int(active_weights * 0.085)
    expert_total_bytes = max(1, active_weights - non_expert_bytes)
    per_layer_moe = max(1, int(expert_total_bytes / block_count))

    mmproj_vram = int(mmproj_size_bytes * 1.12) if mmproj_size_bytes > 0 else 0
    draft_vram = int(draft_size_bytes * 1.45) if draft_size_bytes > 0 else 0
    # Built-in MTP activates extra CUDA graph/KV/compute buffers (~650 MiB).
    mtp_overhead = 650 * 1024**2 if spec_type == "draft-mtp" and draft_size_bytes == 0 else 0

    base_vram = non_expert_bytes + kv_bytes + mmproj_vram + draft_vram + mtp_overhead + vram_reserve
    remaining = free_vram_bytes - base_vram
    if remaining <= 0:
        return None, "cpu_moe_all"

    gpu_moe_layers = min(block_count, int(remaining // per_layer_moe))
    if gpu_moe_layers >= block_count:
        return 0, "fits_in_vram"
    if gpu_moe_layers <= 0:
        return None, "cpu_moe_all"
    return max(0, block_count - gpu_moe_layers), "moe_partial_gpu_offload"


def estimate_auto_gpu_layers(
    path: Path,
    context_size: int,
    fallback_layers: int,
    free_vram_bytes: int | None,
    layout: dict | None = None,
    *,
    cache_type_k: str = "f16",
    cache_type_v: str = "f16",
    kv_offload: bool = True,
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
    kv_total = (
        estimate_kv_cache_bytes(
            info, context_size, cache_type_k=cache_type_k, cache_type_v=cache_type_v
        )
        if kv_offload
        else estimate_ssm_state_bytes(info)
    )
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
