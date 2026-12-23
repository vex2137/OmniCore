"""Conservative context selection stored alongside each model's metadata."""

import math
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from omnicore.text.artifacts import build_artifacts_system_prompt
from omnicore.text.offload import (
    estimate_kv_bytes_per_token,
    estimate_ssm_state_bytes,
    layout_from_metadata,
)
from omnicore.text.types import TextMessage

__all__ = [
    "AUTO_TIERS",
    "COMPACTION_BULKY_TOOL_MAX_CHARS",
    "COMPACTION_CODE_LINE_THRESHOLD",
    "COMPACTION_HARD_CEILING",
    "COMPACTION_MIN_OUTPUT_RESERVE",
    "COMPACTION_MIN_TAIL",
    "COMPACTION_OUTPUT_HEADROOM_RATIO",
    "COMPACTION_PRESERVE_TAIL",
    "COMPACTION_SOFT_THRESHOLD",
    "COMPACTION_STAGE2_THRESHOLD",
    "COMPACTION_SUMMARY_HEADER",
    "COMPACTION_TARGET_RATIO",
    "CONTEXT_PRESETS",
    "MAX_EXTENDED_CONTEXT",
    "CompactionResult",
    "auto_compact_conversation_messages",
    "build_artifacts_system_prompt",
    "compact_messages_with_artifacts",
    "context_settings",
    "estimate_prompt_tokens",
    "extract_artifact_mentions",
    "model_context_limit",
]

CONTEXT_PRESETS = (2048, 4096, 8192, 16384, 32768, 65536, 131072, 262144)
AUTO_TIERS = (2048, 4096, 8192, 16384, 32768, 65536, 131072)
MAX_EXTENDED_CONTEXT = 262_144
_VRAM_CACHE: tuple[float | None, int | None] = (None, None)


def model_context_limit(model):
    metadata = model.get("metadata", {}) if isinstance(model, dict) else model.metadata
    inner = metadata.get("metadata", {})
    if not isinstance(inner, dict):
        return None
    architecture = metadata.get("architecture") or inner.get("general.architecture")
    value = inner.get(f"{architecture}.context_length") if architecture else None
    if isinstance(value, int) and not isinstance(value, bool) and value >= 128:
        return value
    for key, candidate in inner.items():
        if (
            isinstance(key, str)
            and key.endswith(".context_length")
            and isinstance(candidate, int)
            and not isinstance(candidate, bool)
            and candidate >= 128
        ):
            return candidate
    top_level = metadata.get("context_length")
    if isinstance(top_level, int) and not isinstance(top_level, bool) and top_level >= 128:
        return top_level
    return None


def _system_available_memory_bytes() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, value = line.split(":", 1)
            if key == "MemAvailable":
                return int(value.strip().split()[0]) * 1024
    except (OSError, ValueError):
        pass
    return None


def _system_vram_total_bytes() -> int | None:
    """Return total primary GPU VRAM in bytes with a short cache, or None when absent."""
    global _VRAM_CACHE
    now = time.monotonic()
    cached_at, cached_val = _VRAM_CACHE
    if cached_at is not None and (now - cached_at) < 10.0:
        return cached_val
    executable = shutil.which("nvidia-smi")
    if not executable:
        _VRAM_CACHE = (now, None)
        return None
    from omnicore.text.native import native_environment

    total = None
    try:
        proc = subprocess.run(  # noqa: S603
            [executable, "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=1.5,
            env=native_environment(),
            check=False,
        )
        if proc.returncode == 0:
            values = []
            for line in proc.stdout.splitlines():
                line = line.strip()
                if line.isdigit():
                    values.append(int(line) * 1024**2)
            if values:
                total = max(values)
    except (OSError, subprocess.SubprocessError, ValueError):
        total = None
    _VRAM_CACHE = (now, total)
    return total


def _layout_from_metadata(model, size_bytes: int) -> dict:
    metadata = model.get("metadata", {}) if isinstance(model, dict) else model.metadata
    inner = metadata.get("metadata", {})
    if not isinstance(inner, dict):
        inner = {}
    arch = metadata.get("architecture") or inner.get("general.architecture")
    return layout_from_metadata(inner, arch, size_bytes)


def context_settings(
    model,
    available_memory_bytes: int | None = None,
    *,
    device: str | None = None,
    gpu_offload_mode: str | None = None,
):
    metadata = model.get("metadata", {}) if isinstance(model, dict) else model.metadata
    size_bytes = (
        model.get("size_bytes", 0) if isinstance(model, dict) else getattr(model, "size_bytes", 0)
    )
    backend = model.get("backend") if isinstance(model, dict) else getattr(model, "backend", None)
    params = (
        model.get("parameters") if isinstance(model, dict) else getattr(model, "parameters", None)
    ) or {}
    eff_device = device if device is not None else params.get("device", "auto")
    eff_mode = gpu_offload_mode if gpu_offload_mode is not None else params.get("gpu_offload_mode")
    cpu_only = backend == "ollama" or eff_mode == "cpu" or eff_device == "cpu"

    saved = metadata.get("desktop_context", {})
    if not isinstance(saved, dict):
        saved = {}
    limit = model_context_limit(model)
    maximum = min(1_000_000, limit) if limit else 1_000_000
    extended_maximum = max(maximum, MAX_EXTENDED_CONTEXT)
    cache_k = str(params.get("cache_type_k") or "f16")
    cache_v = str(params.get("cache_type_v") or "f16")
    kv_offload = params.get("kv_offload")
    rope_scaling = saved.get("rope_scaling") or params.get("rope_scaling")
    effective_maximum = extended_maximum if rope_scaling in {"auto", "linear", "yarn"} else maximum

    memory_kind: str | None = None
    mem_bytes: int | None = None
    if isinstance(available_memory_bytes, int) and available_memory_bytes > 0:
        mem_bytes = available_memory_bytes
        memory_kind = "ram" if cpu_only else "vram"
    elif size_bytes >= 10 * 1024 * 1024:
        if not cpu_only:
            vram = _system_vram_total_bytes()
            if vram and vram > 0:
                mem_bytes = vram
                memory_kind = "vram"
            elif eff_device == "auto" and eff_mode in (None, "auto"):
                mem_bytes = _system_available_memory_bytes()
                if mem_bytes:
                    memory_kind = "ram"
        else:
            mem_bytes = _system_available_memory_bytes()
            if mem_bytes:
                memory_kind = "ram"

    layout = _layout_from_metadata(model, size_bytes)
    bytes_per_token = estimate_kv_bytes_per_token(
        layout, cache_type_k=cache_k, cache_type_v=cache_v
    )
    ssm_bytes = estimate_ssm_state_bytes(layout)
    is_large_moe = bool((layout.get("expert_count") or 0) > 1 and size_bytes > 6 * 1024**3)
    kv_in_ram = kv_offload is False
    auto_reason = "safe_fallback"
    if (
        is_large_moe
        and not kv_in_ram
        and memory_kind == "vram"
        and mem_bytes is not None
        and mem_bytes <= 10 * 1024**3
    ):
        automatic = min(16384, maximum)
        auto_reason = "moe_vram_safe_default"
    elif limit is not None and size_bytes > 0 and (mem_bytes is not None or kv_in_ram):
        if kv_in_ram:
            ram_bytes = mem_bytes if memory_kind == "ram" else _system_available_memory_bytes()
            if ram_bytes is not None:
                ram_reserve = max(3 * 1024**3, int(ram_bytes * 0.15))
                ram_weights = int(size_bytes * 1.15) if cpu_only else 0
                kv_budget = ram_bytes - ram_weights - ram_reserve - ssm_bytes
                chosen = min(2048, maximum)
                for tier in AUTO_TIERS:
                    if tier <= maximum and tier * bytes_per_token <= kv_budget:
                        chosen = tier
                automatic = chosen
                auto_reason = "kv_ram_estimated"
            else:
                automatic = min(16384, maximum)
        else:
            weights_bytes = int(size_bytes * 1.15)
            safety_margin = max(512 * 1024**2, int(mem_bytes * 0.15))
            kv_budget = mem_bytes - weights_bytes - safety_margin - ssm_bytes
            chosen = min(2048, maximum)
            for tier in AUTO_TIERS:
                if tier <= maximum and tier * bytes_per_token <= kv_budget:
                    chosen = tier
            automatic = chosen
            auto_reason = "memory_estimated"
    else:
        automatic = min(2048, maximum)

    manual = saved.get("manual_tokens")
    if (
        not isinstance(manual, int)
        or isinstance(manual, bool)
        or not 128 <= manual <= effective_maximum
    ):
        manual = automatic
    mode = saved.get("mode") if saved.get("mode") in {"auto", "manual"} else "auto"
    effective = manual if mode == "manual" else automatic

    memory_warning = False
    if mode == "manual":
        if kv_in_ram:
            ram_bytes = mem_bytes if memory_kind == "ram" else _system_available_memory_bytes()
            if ram_bytes is not None:
                ram_reserve = max(2 * 1024**3, int(ram_bytes * 0.15))
                ram_weights = int(size_bytes * 1.15) if cpu_only else 0
                memory_warning = (ram_weights + ssm_bytes + effective * bytes_per_token) > (
                    ram_bytes - ram_reserve
                ) or effective > MAX_EXTENDED_CONTEXT
            elif effective > MAX_EXTENDED_CONTEXT:
                memory_warning = True
        elif mem_bytes is not None and size_bytes > 0:
            weights_bytes = int(size_bytes * 1.15)
            safety_margin = max(512 * 1024**2, int(mem_bytes * 0.15))
            memory_warning = (weights_bytes + ssm_bytes + effective * bytes_per_token) > (
                mem_bytes - safety_margin
            ) or (effective >= 65536 and cache_k == "f16" and cache_v == "f16")
        elif effective >= 32768:
            memory_warning = True

    return {
        "mode": mode,
        "manual_tokens": manual,
        "automatic_tokens": automatic,
        "effective_tokens": effective,
        "maximum": maximum,
        "extended_maximum": extended_maximum,
        "declared_limit": limit,
        "auto_reason": auto_reason,
        "memory_kind": "ram" if kv_in_ram else memory_kind,
        "memory_warning": memory_warning,
        "kv_offload": kv_offload,
        "rope_scaling": rope_scaling,
    }


_MENTION_RE = re.compile(r"@artifact:([A-Za-z0-9_./-]{1,200})")
_LARGE_FENCE_RE = re.compile(r"```(?P<lang>[a-zA-Z0-9_+#.-]*)\r?\n(?P<body>[\s\S]*?)```")
_COMPACT_CHAR_THRESHOLD = 1500
_COMPACT_LINE_THRESHOLD = 40


def extract_artifact_mentions(text: str) -> list[str]:
    """Return unique ``@artifact:<name-or-id>`` targets referenced in user text."""
    seen: list[str] = []
    for match in _MENTION_RE.finditer(text or ""):
        target = match.group(1).rstrip(".,;:!?)")
        if target and target not in seen:
            seen.append(target)
    return seen


def compact_messages_with_artifacts(
    messages: list,
    artifacts: list,
    *,
    preserve_recent_turns: int = 1,
) -> list:
    """Replace raw artifact blocks and large repeated code walls in older assistant turns."""
    from omnicore.text.artifacts import (
        _ALIAS_ARTIFACT_TAG_RE,
        _ARTIFACT_MARKER_RE,
        _CREATE_TAG_RE,
        _PATCH_TAG_RE,
        _derive_alias_filename,
        _normalize_artifact_stem,
        _parse_tag_attrs,
        _resolve_type_and_language,
        format_artifact_stub,
    )

    if not messages:
        return messages
    by_id = {art.id: art for art in artifacts}
    by_filename = {art.filename: art for art in artifacts}
    by_stem = {_normalize_artifact_stem(art.filename): art for art in artifacts}
    by_lang: dict[str, object] = {}
    for art in artifacts:
        by_lang.setdefault(art.language.lower(), art)

    assistant_indices = [idx for idx, msg in enumerate(messages) if msg.role == "assistant"]
    protected = (
        set(assistant_indices[-preserve_recent_turns:]) if preserve_recent_turns > 0 else set()
    )

    compacted = []
    for idx, msg in enumerate(messages):
        if msg.role != "assistant" or idx in protected:
            compacted.append(msg)
            continue
        text = msg.content

        def _replace_marker(match: re.Match) -> str:
            art_id = match.group("id")
            art = by_id.get(art_id)
            if art is not None:
                return format_artifact_stub(art.filename, art.id, art.version, art.line_count)
            return format_artifact_stub(
                match.group("filename"),
                art_id,
                int(match.group("version")),
                int(match.group("lines")),
            )

        def _replace_tag(match: re.Match) -> str:
            attrs = _parse_tag_attrs(match.group("attrs"))
            _, default_ext = _resolve_type_and_language(attrs)
            target_id = attrs.get("id") or ""
            derived = _derive_alias_filename(attrs, default_ext) if attrs else ""
            target_name = (
                attrs.get("filename")
                or attrs.get("name")
                or attrs.get("identifier")
                or attrs.get("title")
                or ""
            )
            art = (
                by_id.get(target_id)
                or by_filename.get(target_name)
                or by_filename.get(derived)
                or by_filename.get(target_id)
                or by_stem.get(_normalize_artifact_stem(derived or target_name))
            )
            if art is not None:
                return format_artifact_stub(art.filename, art.id, art.version, art.line_count)
            label = derived or target_name or target_id or "artifact"
            body_lines = len(match.group("body").splitlines())
            return format_artifact_stub(label, target_id or "unknown", 1, body_lines)

        text = _ARTIFACT_MARKER_RE.sub(_replace_marker, text)
        text = _CREATE_TAG_RE.sub(_replace_tag, text)
        text = _PATCH_TAG_RE.sub(_replace_tag, text)
        text = _ALIAS_ARTIFACT_TAG_RE.sub(_replace_tag, text)

        if artifacts:

            def _replace_large_fence(match: re.Match) -> str:
                body = match.group("body") or ""
                line_cnt = len(body.splitlines())
                if len(body) < _COMPACT_CHAR_THRESHOLD and line_cnt < _COMPACT_LINE_THRESHOLD:
                    return match.group(0)
                lang = (match.group("lang") or "").strip().lower()
                matched_art = by_lang.get(lang) if lang else None
                if matched_art is None and not lang and len(artifacts) == 1:
                    matched_art = artifacts[0]
                if matched_art is None:
                    return match.group(0)
                return format_artifact_stub(
                    matched_art.filename,
                    matched_art.id,
                    matched_art.version,
                    matched_art.line_count,
                )

            text = _LARGE_FENCE_RE.sub(_replace_large_fence, text)

        if text != msg.content:
            compacted.append(msg.model_copy(update={"content": text}))
        else:
            compacted.append(msg)
    return compacted


COMPACTION_SOFT_THRESHOLD = 0.60
COMPACTION_STAGE2_THRESHOLD = 0.62
COMPACTION_HARD_CEILING = 0.80
COMPACTION_TARGET_RATIO = 0.35
COMPACTION_MIN_OUTPUT_RESERVE = 4096
COMPACTION_OUTPUT_HEADROOM_RATIO = 0.85
COMPACTION_CODE_LINE_THRESHOLD = 25
COMPACTION_BULKY_TOOL_MAX_CHARS = 300
COMPACTION_PRESERVE_TAIL = 4
COMPACTION_MIN_TAIL = 2
COMPACTION_SUMMARY_HEADER = "[Kontekst rozmowy — podsumowanie wcześniejszych tur]"

_TRACEBACK_BLOCK_RE = re.compile(
    r"Traceback \(most recent call last\):[\s\S]*?"
    r"(?:\n[A-Za-z_][\w.]*(?:Error|Exception|Warning|Interrupt|Exit):[^\n]*|\Z)"
)
_STACK_FRAME_RE = re.compile(
    r"(?:^\s+File \"[^\"]+\", line \d+|^\s+at\s+\S+\s*\([^)]+:\d+|thread '[^']+' panicked at)",
    re.MULTILINE,
)
_LOG_LINE_RE = re.compile(
    r"^(?:\[?(?:INFO|WARN|WARNING|ERROR|DEBUG|TRACE|FATAL)\]?|"
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}|(?:stdout|stderr|EXIT):)",
    re.MULTILINE | re.IGNORECASE,
)
_FIX_KEYWORD_RE = re.compile(
    r"\b(?:fix(?:ed|es|ing)?|bug|error|exception|traceback|crash|patch(?:ed)?|regress(?:ion)?|"
    r"napraw\w*|błąd\w*|błęd\w*|popraw\w*|rozwiąz\w*|test\w*)\b",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_WHITESPACE_COLLAPSE_RE = re.compile(r"\s+")


@dataclass
class CompactionResult:
    """Outcome of running two-stage automatic context compaction on conversation messages."""

    messages: list[TextMessage]
    compacted: bool = False
    stage: int = 0
    before_tokens: int = 0
    after_tokens: int = 0
    context_limit: int = 0
    before_pct: int = 0
    after_pct: int = 0
    summary_text: str | None = None
    summary_upto_message_id: str | None = None
    summary_message_count: int = 0
    summary_updated: bool = False
    included_ids: tuple[str, ...] = ()


def estimate_prompt_tokens(messages: list) -> int:
    """Estimate total prompt tokens across TextMessage or dict chat messages."""
    total = 0
    for msg in messages:
        content = msg.get("content", "") if isinstance(msg, dict) else getattr(msg, "content", "")
        raw_bytes = len((content or "").encode("utf-8"))
        total += math.ceil(raw_bytes / 4) + 6
    return total


def _head_tail_truncate(text: str, max_chars: int = COMPACTION_BULKY_TOOL_MAX_CHARS) -> str:
    """Truncate bulky text to head + tail summary strictly within ``max_chars``."""
    stripped = (text or "").strip()
    if len(stripped) <= max_chars:
        return stripped
    if max_chars <= 48:
        return stripped[: max(1, max_chars - 3)].rstrip() + "..."
    # Reserve room for marker; compute exact omitted count after sizing head/tail.
    approx_marker = "\n... [truncated 999999 chars] ...\n"
    avail = max(24, max_chars - len(approx_marker))
    head_len = max(12, int(avail * 0.55))
    tail_len = max(12, avail - head_len)
    omitted = max(1, len(stripped) - head_len - tail_len)
    marker = f"\n... [truncated {omitted} chars] ...\n"
    while head_len + len(marker) + tail_len > max_chars and (head_len > 10 or tail_len > 10):
        if head_len >= tail_len and head_len > 10:
            head_len -= 1
        elif tail_len > 10:
            tail_len -= 1
        omitted = max(1, len(stripped) - head_len - tail_len)
        marker = f"\n... [truncated {omitted} chars] ...\n"
    head = stripped[:head_len].rstrip()
    tail = stripped[-tail_len:].lstrip()
    result = f"{head}{marker}{tail}"
    if len(result) > max_chars:
        result = result[: max_chars - 3].rstrip() + "..."
    return result


def _is_bulky_tool_or_trace(text: str) -> bool:
    """Detect verbose tool outputs, web search dumps, stack traces, or console logs."""
    stripped = (text or "").strip()
    if len(stripped) <= COMPACTION_BULKY_TOOL_MAX_CHARS:
        return False
    lower = stripped.lower()
    if (
        "traceback (most recent call last):" in lower
        or "untrusted tool result" in lower
        or "tool_result" in lower
        or "tool_output" in lower
        or "<tool_response>" in lower
        or "[web search" in lower
        or "web search results" in lower
        or "search results:" in lower
        or "wyniki wyszukiwania" in lower
    ):
        return True
    if _STACK_FRAME_RE.search(stripped):
        return True
    if (stripped.startswith("{") and stripped.endswith("}")) or (
        stripped.startswith("[") and stripped.endswith("]")
    ):
        if any(
            key in lower
            for key in ('"tool"', '"results"', '"entries"', '"stdout"', '"stderr"', '"content"')
        ):
            return True
    if len(_URL_RE.findall(stripped)) >= 3 and stripped.count("\n") >= 3:
        return True
    if len(_LOG_LINE_RE.findall(stripped)) >= 4:
        return True
    return False


def _build_artifact_lookups(artifacts: list) -> tuple[dict, dict, dict, dict]:
    from omnicore.text.artifacts import _normalize_artifact_stem

    by_id = {art.id: art for art in artifacts}
    by_filename = {art.filename: art for art in artifacts}
    by_stem = {_normalize_artifact_stem(art.filename): art for art in artifacts}
    by_lang: dict[str, object] = {}
    for art in artifacts:
        by_lang.setdefault(art.language.lower(), art)
    return by_id, by_filename, by_stem, by_lang


def _stage1_compact_text(text: str, artifacts: list, lookups: tuple[dict, dict, dict, dict]) -> str:
    """Deterministically stub artifacts, >25-line code blocks, and bulky tool/trace dumps."""
    from omnicore.text.artifacts import (
        _ALIAS_ARTIFACT_TAG_RE,
        _ARTIFACT_MARKER_RE,
        _CREATE_TAG_RE,
        _PATCH_TAG_RE,
        _derive_alias_filename,
        _normalize_artifact_stem,
        _parse_tag_attrs,
        _resolve_type_and_language,
        format_artifact_stub,
    )

    by_id, by_filename, by_stem, by_lang = lookups
    updated = text or ""

    def _replace_marker(match: re.Match) -> str:
        art_id = match.group("id")
        art = by_id.get(art_id)
        if art is not None:
            return format_artifact_stub(art.filename, art.id, art.version, art.line_count)
        return format_artifact_stub(
            match.group("filename"),
            art_id,
            int(match.group("version")),
            int(match.group("lines")),
        )

    def _replace_tag(match: re.Match) -> str:
        attrs = _parse_tag_attrs(match.group("attrs"))
        _, default_ext = _resolve_type_and_language(attrs)
        target_id = attrs.get("id") or ""
        derived = _derive_alias_filename(attrs, default_ext) if attrs else ""
        target_name = (
            attrs.get("filename")
            or attrs.get("name")
            or attrs.get("identifier")
            or attrs.get("title")
            or ""
        )
        art = (
            by_id.get(target_id)
            or by_filename.get(target_name)
            or by_filename.get(derived)
            or by_filename.get(target_id)
            or by_stem.get(_normalize_artifact_stem(derived or target_name))
        )
        if art is not None:
            return format_artifact_stub(art.filename, art.id, art.version, art.line_count)
        label = derived or target_name or target_id or "artifact"
        body_lines = len(match.group("body").splitlines())
        return format_artifact_stub(label, target_id or "unknown", 1, body_lines)

    updated = _ARTIFACT_MARKER_RE.sub(_replace_marker, updated)
    updated = _CREATE_TAG_RE.sub(_replace_tag, updated)
    updated = _PATCH_TAG_RE.sub(_replace_tag, updated)
    updated = _ALIAS_ARTIFACT_TAG_RE.sub(_replace_tag, updated)

    def _replace_fence(match: re.Match) -> str:
        body = match.group("body") or ""
        line_cnt = len(body.splitlines())
        if line_cnt <= COMPACTION_CODE_LINE_THRESHOLD and not (
            len(body) >= _COMPACT_CHAR_THRESHOLD and line_cnt >= 10
        ):
            return match.group(0)
        lang = (match.group("lang") or "").strip().lower()
        if artifacts:
            matched_art = by_lang.get(lang) if lang else None
            if matched_art is None and not lang and len(artifacts) == 1:
                matched_art = artifacts[0]
            if matched_art is not None:
                return format_artifact_stub(
                    matched_art.filename,
                    matched_art.id,
                    matched_art.version,
                    matched_art.line_count,
                )
        lang_label = lang or "text"
        return f"[Code omitted: {lang_label}, {line_cnt} lines]"

    updated = _LARGE_FENCE_RE.sub(_replace_fence, updated)

    def _replace_traceback(match: re.Match) -> str:
        block = match.group(0)
        if len(block) <= COMPACTION_BULKY_TOOL_MAX_CHARS:
            return block
        return _head_tail_truncate(block, COMPACTION_BULKY_TOOL_MAX_CHARS)

    updated = _TRACEBACK_BLOCK_RE.sub(_replace_traceback, updated)

    if _is_bulky_tool_or_trace(updated):
        updated = _head_tail_truncate(updated, COMPACTION_BULKY_TOOL_MAX_CHARS)

    return updated


def _single_line_excerpt(text: str, max_len: int = 140) -> str:
    """Extract a clean single-line technical excerpt stripped of fenced code blocks."""
    cleaned = _LARGE_FENCE_RE.sub(" ", text or "")
    cleaned = _WHITESPACE_COLLAPSE_RE.sub(" ", cleaned).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


def _parse_previous_summary_sections(previous_summary: str | None) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {"goals": [], "decisions": [], "fixes": []}
    if not previous_summary:
        return sections
    current: str | None = None
    for raw_line in previous_summary.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("Cele użytkownika:"):
            current = "goals"
            continue
        if line.startswith("Decyzje i architektura:"):
            current = "decisions"
            continue
        if line.startswith("Rozwiązane błędy / poprawki:"):
            current = "fixes"
            continue
        if line.startswith("Aktywne artefakty:") or line.startswith(COMPACTION_SUMMARY_HEADER):
            current = None
            continue
        if current and line.startswith("- "):
            bullet = line[2:].strip()
            if bullet and bullet not in sections[current]:
                sections[current].append(bullet)
    return sections


def _build_rolling_summary(
    older_entries: list[tuple[str, TextMessage]],
    *,
    artifacts: list | None = None,
    previous_summary: str | None = None,
    max_chars: int = 2400,
) -> str:
    """Build a dense structured technical checkpoint preserving active artifact IDs & goals."""
    prior = _parse_previous_summary_sections(previous_summary)
    goals: list[str] = list(prior["goals"])
    decisions: list[str] = list(prior["decisions"])
    fixes: list[str] = list(prior["fixes"])

    for _, msg in older_entries:
        raw = (msg.content or "").strip()
        if not raw:
            continue
        excerpt = _single_line_excerpt(raw, 140)
        if not excerpt:
            continue
        if msg.role == "user":
            if _is_bulky_tool_or_trace(raw):
                if _FIX_KEYWORD_RE.search(raw) and excerpt not in fixes:
                    fixes.append(excerpt)
            else:
                if excerpt not in goals:
                    goals.append(excerpt)
                if _FIX_KEYWORD_RE.search(raw) and excerpt not in fixes:
                    fixes.append(excerpt)
        elif msg.role == "assistant":
            if _FIX_KEYWORD_RE.search(raw) and excerpt not in fixes:
                fixes.append(excerpt)
            elif excerpt not in decisions:
                decisions.append(excerpt)

    # Keep the newest bullets so repeated rollovers stay crisp and bounded.
    goals = goals[-8:]
    decisions = decisions[-8:]
    fixes = fixes[-6:]

    artifact_lines: list[str] = []
    for art in artifacts or []:
        outline = getattr(art, "outline", "") or ""
        outline_part = f" | outline: {outline[:80]}" if outline else ""
        artifact_lines.append(
            f"- id={art.id} | {art.filename} ({art.language}, v{art.version}, "
            f"{art.line_count} lines){outline_part}"
        )

    def _render(g: list[str], a: list[str], d: list[str], f: list[str]) -> str:
        parts: list[str] = [COMPACTION_SUMMARY_HEADER]
        if g:
            parts.append("Cele użytkownika:")
            parts.extend(f"- {item}" for item in g)
        if a:
            parts.append("Aktywne artefakty:")
            parts.extend(a)
        if d:
            parts.append("Decyzje i architektura:")
            parts.extend(f"- {item}" for item in d)
        if f:
            parts.append("Rozwiązane błędy / poprawki:")
            parts.extend(f"- {item}" for item in f)
        return "\n".join(parts)

    rendered = _render(goals, artifact_lines, decisions, fixes)
    while len(rendered) > max_chars and (decisions or fixes or len(goals) > 1):
        if decisions:
            decisions.pop(0)
        elif fixes:
            fixes.pop(0)
        elif len(goals) > 1:
            goals.pop(0)
        rendered = _render(goals, artifact_lines, decisions, fixes)

    if len(rendered) > max_chars and artifact_lines:
        compact_arts = [
            f"- id={art.id} | {art.filename} (v{art.version}, {art.line_count}L)"
            for art in (artifacts or [])
        ]
        rendered = _render(goals[-1:], compact_arts, [], [])
    if len(rendered) > max_chars:
        # Never cut active artifact IDs; trim trailing text only if still oversized.
        mandatory = (
            _render([], artifact_lines, [], []) if artifact_lines else COMPACTION_SUMMARY_HEADER
        )
        if len(mandatory) < max_chars - 20:
            rem = max_chars - len(mandatory) - 2
            goal_tail = _single_line_excerpt(goals[-1], rem) if goals else ""
            rendered = f"{mandatory}\n- {goal_tail}" if goal_tail else mandatory
        else:
            rendered = mandatory[:max_chars]
    return rendered


def _assemble_prompt_messages(
    system_content: str | None,
    summary_text: str | None,
    entries: list[tuple[str, TextMessage]],
) -> list[TextMessage]:
    sys_parts = [part.strip() for part in (system_content, summary_text) if part and part.strip()]
    result: list[TextMessage] = []
    if sys_parts:
        result.append(TextMessage(role="system", content="\n\n".join(sys_parts)))
    result.extend(msg for _, msg in entries)
    return result


def auto_compact_conversation_messages(
    system_content: str | None,
    history_entries: list[tuple[str, TextMessage]],
    *,
    context_limit: int,
    artifacts: list | None = None,
    existing_summary: dict | None = None,
    min_output_reserve: int = COMPACTION_MIN_OUTPUT_RESERVE,
) -> CompactionResult:
    """Two-stage automatic context compaction for both Chat and Agent pipelines.

    - Reuses any persisted SQLite rolling summary checkpoint verbatim (preserving KV prefix cache)
      until remaining turns again cross the threshold.
    - Triggers automatically above ``COMPACTION_SOFT_THRESHOLD`` (60% of ``context_limit``) OR
      whenever ``prompt_tokens + output_reserve > context_limit * 0.85``:
      * Stage 1: zero-latency deterministic stubbing of artifact bodies, >25-line fenced code
        blocks, and bulky tool/search/traceback outputs (>300 chars) older than the last 4 turns.
      * Stage 2: when still above ``COMPACTION_STAGE2_THRESHOLD`` (62%) or the output headroom
        ceiling, collapses older turns into a dense structured technical checkpoint targeting
        ``<= COMPACTION_TARGET_RATIO`` (35%) and returns ``summary_updated=True`` so callers
        persist ``summary_upto_message_id``.
      * Hard ceiling: progressively compacts older tail turns down to the last 2 messages so
        the caller can check the final estimate without truncating the latest user request.
    """
    effective_limit = max(512, int(context_limit or 8192))
    effective_output_reserve = (
        min(int(min_output_reserve), max(256, int(effective_limit * 0.25)))
        if effective_limit < int(min_output_reserve) * 2
        else int(min_output_reserve)
    )
    output_headroom_ceiling = effective_limit * COMPACTION_OUTPUT_HEADROOM_RATIO

    def _exceeds_soft(tokens: int) -> bool:
        return (tokens / effective_limit) > COMPACTION_SOFT_THRESHOLD or (
            tokens + effective_output_reserve > output_headroom_ceiling
        )

    def _exceeds_stage2(tokens: int) -> bool:
        return (tokens / effective_limit) > COMPACTION_STAGE2_THRESHOLD or (
            tokens + effective_output_reserve > output_headroom_ceiling
        )

    art_list = list(artifacts or [])
    lookups = _build_artifact_lookups(art_list)

    active_summary_text: str | None = None
    active_summary_upto_id: str | None = None
    active_summary_count = 0
    working_entries = list(history_entries)

    if (
        existing_summary
        and existing_summary.get("context_summary")
        and existing_summary.get("summary_upto_message_id")
    ):
        target_upto = existing_summary["summary_upto_message_id"]
        match_idx = next(
            (idx for idx, (msg_id, _) in enumerate(working_entries) if msg_id == target_upto),
            None,
        )
        if match_idx is not None and match_idx < len(working_entries) - 1:
            active_summary_text = str(existing_summary["context_summary"])
            active_summary_upto_id = str(target_upto)
            active_summary_count = max(
                int(existing_summary.get("message_count") or 0),
                match_idx + 1,
            )
            working_entries = working_entries[match_idx + 1 :]

    raw_messages = _assemble_prompt_messages(system_content, active_summary_text, working_entries)
    before_tokens = estimate_prompt_tokens(raw_messages)
    before_ratio = before_tokens / effective_limit
    before_pct = round(before_ratio * 100)

    if not _exceeds_soft(before_tokens):
        if art_list and working_entries:
            stubbed = compact_messages_with_artifacts([msg for _, msg in working_entries], art_list)
            working_entries = [
                (msg_id, new_msg)
                for (msg_id, _), new_msg in zip(working_entries, stubbed, strict=True)
            ]
        final_messages = _assemble_prompt_messages(
            system_content, active_summary_text, working_entries
        )
        after_tokens = estimate_prompt_tokens(final_messages)
        after_pct = round((after_tokens / effective_limit) * 100)
        return CompactionResult(
            messages=final_messages,
            included_ids=tuple(key for key, _ in working_entries),
            compacted=False,
            stage=0,
            before_tokens=before_tokens,
            after_tokens=after_tokens,
            context_limit=effective_limit,
            before_pct=before_pct,
            after_pct=after_pct,
            summary_text=active_summary_text,
            summary_upto_message_id=active_summary_upto_id,
            summary_message_count=active_summary_count,
            summary_updated=False,
        )

    # Stage 1: zero-latency deterministic compaction on turns older than the last 4 messages.
    split_idx = max(0, len(working_entries) - COMPACTION_PRESERVE_TAIL)
    stage1_entries: list[tuple[str, TextMessage]] = []
    for idx, (msg_id, msg) in enumerate(working_entries):
        if idx < split_idx:
            new_text = _stage1_compact_text(msg.content, art_list, lookups)
            if new_text != msg.content:
                msg = msg.model_copy(update={"content": new_text})
        stage1_entries.append((msg_id, msg))

    stage1_messages = _assemble_prompt_messages(system_content, active_summary_text, stage1_entries)
    stage1_tokens = estimate_prompt_tokens(stage1_messages)
    stage1_ratio = stage1_tokens / effective_limit

    if not _exceeds_stage2(stage1_tokens):
        after_pct = round(stage1_ratio * 100)
        return CompactionResult(
            messages=stage1_messages,
            included_ids=tuple(key for key, _ in stage1_entries),
            compacted=stage1_tokens < before_tokens,
            stage=1 if stage1_tokens < before_tokens else 0,
            before_tokens=before_tokens,
            after_tokens=stage1_tokens,
            context_limit=effective_limit,
            before_pct=before_pct,
            after_pct=after_pct,
            summary_text=active_summary_text,
            summary_upto_message_id=active_summary_upto_id,
            summary_message_count=active_summary_count,
            summary_updated=False,
        )

    # Stage 2: rolling structured summary checkpoint targeting <= COMPACTION_TARGET_RATIO (35%).
    target_tokens = int(effective_limit * COMPACTION_TARGET_RATIO)
    output_safe_ceiling = max(
        target_tokens, int(output_headroom_ceiling) - effective_output_reserve
    )
    hard_ceiling_tokens = min(int(effective_limit * COMPACTION_HARD_CEILING), output_safe_ceiling)
    sys_tokens = (
        estimate_prompt_tokens([TextMessage(role="system", content=system_content)])
        if system_content
        else 0
    )

    if len(stage1_entries) > COMPACTION_PRESERVE_TAIL:
        older_entries = list(stage1_entries[:-COMPACTION_PRESERVE_TAIL])
        tail_entries = list(stage1_entries[-COMPACTION_PRESERVE_TAIL:])
    else:
        older_entries = []
        tail_entries = list(stage1_entries)

    summary_text = active_summary_text
    summary_upto_id = active_summary_upto_id
    summary_count = active_summary_count
    summary_updated = False

    def _compute_summary_budget(current_tail: list[tuple[str, TextMessage]]) -> int:
        tail_tok = estimate_prompt_tokens([m for _, m in current_tail])
        room_tok = max(80, target_tokens - sys_tokens - tail_tok)
        capped_tok = min(int(effective_limit * 0.18), room_tok)
        return max(320, capped_tok * 4)

    if older_entries:
        summary_text = _build_rolling_summary(
            older_entries,
            artifacts=art_list,
            previous_summary=active_summary_text,
            max_chars=_compute_summary_budget(tail_entries),
        )
        summary_upto_id = older_entries[-1][0]
        summary_count = active_summary_count + len(older_entries)
        summary_updated = True

    candidate_messages = _assemble_prompt_messages(system_content, summary_text, tail_entries)
    candidate_tokens = estimate_prompt_tokens(candidate_messages)

    # If preserved 4-message tail still pushes above target (35%), apply Stage 1 stubbing to
    # tail[:-2] while keeping the newest 2 messages verbatim.
    if candidate_tokens > target_tokens and len(tail_entries) > COMPACTION_MIN_TAIL:
        compact_boundary = len(tail_entries) - COMPACTION_MIN_TAIL
        refreshed_tail: list[tuple[str, TextMessage]] = []
        for idx, (msg_id, msg) in enumerate(tail_entries):
            if idx < compact_boundary:
                new_text = _stage1_compact_text(msg.content, art_list, lookups)
                if new_text != msg.content:
                    msg = msg.model_copy(update={"content": new_text})
            refreshed_tail.append((msg_id, msg))
        tail_entries = refreshed_tail
        candidate_messages = _assemble_prompt_messages(system_content, summary_text, tail_entries)
        candidate_tokens = estimate_prompt_tokens(candidate_messages)

    # Hard ceiling (80%): compact non-final tail turns and shrink tail down to last 2 messages.
    if candidate_tokens > hard_ceiling_tokens and len(tail_entries) > 1:
        refreshed_tail = []
        for idx, (msg_id, msg) in enumerate(tail_entries):
            if idx < len(tail_entries) - 1:
                new_text = _stage1_compact_text(msg.content, art_list, lookups)
                if new_text != msg.content:
                    msg = msg.model_copy(update={"content": new_text})
            refreshed_tail.append((msg_id, msg))
        tail_entries = refreshed_tail
        candidate_messages = _assemble_prompt_messages(system_content, summary_text, tail_entries)
        candidate_tokens = estimate_prompt_tokens(candidate_messages)

    while candidate_tokens > hard_ceiling_tokens and len(tail_entries) > COMPACTION_MIN_TAIL:
        dropped = tail_entries.pop(0)
        older_entries.append(dropped)
        summary_upto_id = dropped[0]
        summary_count += 1
        summary_updated = True
        summary_text = _build_rolling_summary(
            older_entries,
            artifacts=art_list,
            previous_summary=active_summary_text,
            max_chars=max(240, _compute_summary_budget(tail_entries)),
        )
        candidate_messages = _assemble_prompt_messages(system_content, summary_text, tail_entries)
        candidate_tokens = estimate_prompt_tokens(candidate_messages)

    # Final safety guard if the penultimate message alone pushes past 80%.
    if candidate_tokens > hard_ceiling_tokens and len(tail_entries) >= COMPACTION_MIN_TAIL:
        newest_id, newest_msg = tail_entries[-1]
        penult_id, penult_msg = tail_entries[0]
        fixed_tokens = estimate_prompt_tokens(
            _assemble_prompt_messages(system_content, summary_text, [(newest_id, newest_msg)])
        )
        remaining_tokens = max(60, hard_ceiling_tokens - fixed_tokens - 8)
        trimmed_penult = _head_tail_truncate(penult_msg.content, max_chars=remaining_tokens * 4)
        if trimmed_penult != penult_msg.content:
            tail_entries[0] = (penult_id, penult_msg.model_copy(update={"content": trimmed_penult}))
            candidate_messages = _assemble_prompt_messages(
                system_content, summary_text, tail_entries
            )
            candidate_tokens = estimate_prompt_tokens(candidate_messages)

    after_pct = round((candidate_tokens / effective_limit) * 100)
    did_compact = candidate_tokens < before_tokens or summary_updated
    return CompactionResult(
        messages=candidate_messages,
        included_ids=tuple(key for key, _ in tail_entries),
        compacted=did_compact,
        stage=2 if did_compact else 0,
        before_tokens=before_tokens,
        after_tokens=candidate_tokens,
        context_limit=effective_limit,
        before_pct=before_pct,
        after_pct=after_pct,
        summary_text=summary_text,
        summary_upto_message_id=summary_upto_id,
        summary_message_count=summary_count,
        summary_updated=summary_updated,
    )
