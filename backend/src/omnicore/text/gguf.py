"""Bounded GGUF v2/v3 reader. Structural validation is not an inference test."""

import hashlib
import math
import os
import re
import struct
from functools import lru_cache
from pathlib import Path

from omnicore.text.types import TextError

MAX_METADATA_BYTES = 64 * 1024 * 1024
_MULTIPART_GGUF_RE = re.compile(
    r"^(?P<prefix>.+)-(?P<part>\d{5})-of-(?P<total>\d{5})\.gguf$", re.IGNORECASE
)


def parse_multipart_gguf(filename: str) -> tuple[str, int, int] | None:
    """Parse ``<prefix>-00001-of-00002.gguf`` into ``(prefix, part_1based, total)``."""
    match = _MULTIPART_GGUF_RE.match(filename)
    if not match:
        return None
    part = int(match.group("part"))
    total = int(match.group("total"))
    if total <= 1 or not (1 <= part <= total):
        return None
    return match.group("prefix"), part, total


def multipart_shard_paths(path: Path) -> list[Path] | None:
    """Return expected shard paths ``00001..total`` when ``path`` is shard 1, else ``None``."""
    parsed = parse_multipart_gguf(path.name)
    if parsed is None:
        return None
    prefix, part, total = parsed
    if part != 1:
        return None
    suffix = path.suffix
    return [
        path.parent / f"{prefix}-{idx:05d}-of-{total:05d}{suffix}" for idx in range(1, total + 1)
    ]


def total_gguf_size_bytes(path: Path) -> int:
    """Return total byte size across all shards for a complete multipart GGUF, else file size."""
    shards = multipart_shard_paths(path)
    if shards is not None:
        total = 0
        complete = True
        for shard in shards:
            if shard.is_symlink() or not shard.is_file():
                complete = False
                break
            total += shard.stat().st_size
        if complete:
            return total
    return path.stat().st_size


QUANTIZATION = {
    0: "F32",
    1: "F16",
    2: "Q4_0",
    3: "Q4_1",
    7: "Q8_0",
    8: "Q5_0",
    9: "Q5_1",
    10: "Q2_K",
    11: "Q3_K_S",
    12: "Q3_K_M",
    13: "Q3_K_L",
    14: "Q4_K_S",
    15: "Q4_K_M",
    16: "Q5_K_S",
    17: "Q5_K_M",
    18: "Q6_K",
}


def gguf_digest(stream) -> str:
    """Fast deterministic sample digest without reading multi-GB files completely."""
    size = os.fstat(stream.fileno()).st_size
    hasher = hashlib.sha256()
    hasher.update(struct.pack("<Q", size))
    chunk = 65536
    offsets = (0, max(0, size // 2 - chunk // 2), max(0, size - chunk))
    for pos in offsets:
        stream.seek(pos)
        hasher.update(stream.read(chunk))
    stream.seek(0)
    return hasher.hexdigest()


def read_gguf(stream) -> dict:
    stream_name = getattr(stream, "name", None)
    parsed_name = (
        parse_multipart_gguf(Path(stream_name).name)
        if isinstance(stream_name, (str, os.PathLike))
        else None
    )
    if parsed_name is not None and parsed_name[1] != 1:
        raise TextError("multipart_gguf_unsupported", 422)
    size = os.fstat(stream.fileno()).st_size
    endian = "<"

    def bounded(count):
        if count < 0 or stream.tell() + count > size or stream.tell() + count > MAX_METADATA_BYTES:
            raise TextError("invalid_gguf", 422)

    def read(count):
        bounded(count)
        result = stream.read(count)
        if len(result) != count:
            raise TextError("invalid_gguf", 422)
        return result

    def scalar(fmt):
        return struct.unpack(endian + fmt, read(struct.calcsize(fmt)))[0]

    def string(keep=True):
        length = scalar("Q")
        bounded(length)
        if keep:
            if length > 4 * 1024 * 1024:
                raise TextError("invalid_gguf", 422)
            try:
                return read(length).decode("utf-8")
            except UnicodeDecodeError:
                raise TextError("invalid_gguf", 422) from None
        stream.seek(length, 1)

    formats = {
        0: "B",
        1: "b",
        2: "H",
        3: "h",
        4: "I",
        5: "i",
        6: "f",
        7: "?",
        10: "Q",
        11: "q",
        12: "d",
    }

    def value(kind, keep=False, depth=0):
        if kind in formats:
            return scalar(formats[kind])
        if kind == 8:
            return string(keep)
        if kind != 9 or depth > 0:
            raise TextError("invalid_gguf", 422)
        subtype, count = scalar("I"), scalar("Q")
        if count > 1_000_000 or subtype not in {*formats, 8}:
            raise TextError("invalid_gguf", 422)
        if subtype in formats:
            length = count * struct.calcsize(formats[subtype])
            bounded(length)
            if keep and 0 < count <= 512:
                items = list(struct.unpack(f"{endian}{count}{formats[subtype]}", read(length)))
                if subtype in (6, 12) and not all(math.isfinite(x) for x in items):
                    raise TextError("invalid_gguf", 422)
                return items
            stream.seek(length, 1)
        else:
            # Fast-skip large string arrays (e.g. 248k-entry tokenizer vocab/merges).
            unpack_q = struct.Struct(endian + "Q").unpack
            read_raw = stream.read
            seek_raw = stream.seek
            tell_raw = stream.tell
            limit = min(size, MAX_METADATA_BYTES)
            pos = tell_raw()
            for _ in range(count):
                if pos + 8 > limit:
                    raise TextError("invalid_gguf", 422)
                raw_len = read_raw(8)
                if len(raw_len) != 8:
                    raise TextError("invalid_gguf", 422)
                slen = unpack_q(raw_len)[0]
                pos += 8 + slen
                if pos > limit:
                    raise TextError("invalid_gguf", 422)
                if slen:
                    seek_raw(slen, 1)
        return None

    try:
        if read(4) != b"GGUF":
            raise TextError("invalid_gguf", 422)
        version_raw = read(4)
        version = struct.unpack("<I", version_raw)[0]
        if version not in {2, 3}:
            endian = ">"
            version = struct.unpack(">I", version_raw)[0]
        if version not in {2, 3}:
            raise TextError("unsupported_gguf_version", 422)
        tensors, keys = scalar("Q"), scalar("Q")
        if not 0 < tensors <= 200_000 or not 0 < keys <= 4096:
            raise TextError("invalid_gguf", 422)
        metadata = {}
        seen_keys = set()
        for _ in range(keys):
            key = string()
            if len(key) > 256 or key in seen_keys:
                raise TextError("invalid_gguf", 422)
            seen_keys.add(key)
            keep = key in {
                "general.name",
                "general.architecture",
                "general.type",
                "general.file_type",
                "general.license",
                "general.alignment",
                "general.quantization_version",
                "general.base_model.0.name",
                "tokenizer.chat_template",
                "split.count",
                "split.no",
                "split.tensors.count",
                "clip.has_vision_encoder",
                "clip.vision.projection_dim",
                "clip.projector_type",
                "dflash.block_size",
                "dflash.selector_rank",
            }
            keep |= key.endswith(
                (
                    ".context_length",
                    ".block_count",
                    ".full_attention_interval",
                    ".attention.head_count",
                    ".attention.head_count_kv",
                    ".attention.key_length",
                    ".attention.value_length",
                    ".attention.sliding_window",
                    ".shortconv.l_cache",
                    ".embedding_length",
                    ".embedding_length_per_layer_input",
                    ".expert_count",
                    ".expert_used_count",
                    ".nextn_predict_layers",
                )
            )
            item = value(scalar("I"), keep)
            if keep and isinstance(item, (str, int, float, bool, list)):
                if isinstance(item, float) and not math.isfinite(item):
                    raise TextError("invalid_gguf", 422)
                metadata[key] = item
        raw_split_count = metadata.get("split.count")
        raw_split_no = metadata.get("split.no")
        split_count = (
            raw_split_count
            if isinstance(raw_split_count, int) and not isinstance(raw_split_count, bool)
            else None
        )
        split_no = (
            raw_split_no
            if isinstance(raw_split_no, int) and not isinstance(raw_split_no, bool)
            else None
        )
        if split_no is not None and split_no > 0:
            raise TextError("multipart_gguf_unsupported", 422)
        if split_count is not None and split_count > 1:
            is_first_shard = split_no == 0 or (parsed_name is not None and parsed_name[1] == 1)
            if not is_first_shard:
                raise TextError("multipart_gguf_unsupported", 422)
        if parsed_name is not None:
            if split_count is None:
                split_count = parsed_name[2]
            if split_no is None:
                split_no = parsed_name[1] - 1
        architecture = metadata.get("general.architecture")
        if not isinstance(architecture, str) or not architecture or len(architecture) > 128:
            raise TextError("invalid_gguf", 422)
        alignment = metadata.get("general.alignment", 32)
        if (
            not isinstance(alignment, int)
            or not 1 <= alignment <= 4096
            or alignment & (alignment - 1)
        ):
            raise TextError("invalid_gguf", 422)
        offsets = []
        for _ in range(tensors):
            string(False)
            dimensions = scalar("I")
            if not 1 <= dimensions <= 4:
                raise TextError("invalid_gguf", 422)
            elements = math.prod(scalar("Q") for _ in range(dimensions))
            kind, offset = scalar("I"), scalar("Q")
            if elements <= 0 or offset % alignment:
                raise TextError("invalid_gguf", 422)
            # Exact F32/F16 bounds; unknown quantization layouts are checked by the engine loader.
            minimum_size = elements * (4 if kind == 0 else 2 if kind == 1 else 0) or 1
            offsets.append((offset, minimum_size))
        data_start = (stream.tell() + alignment - 1) // alignment * alignment
        if any(data_start + offset + length > size for offset, length in offsets):
            raise TextError("invalid_gguf", 422)
        file_type = metadata.get("general.file_type")
        digest = gguf_digest(stream)
        result = {
            "version": version,
            "tensor_count": tensors,
            "architecture": architecture,
            "name": str(metadata.get("general.name", architecture))[:256],
            "quantization": QUANTIZATION.get(
                file_type, f"file_type_{file_type}" if file_type is not None else None
            ),
            "license": str(metadata["general.license"])[:256]
            if "general.license" in metadata
            else None,
            "metadata": metadata,
            "gguf_digest": digest,
        }
        if split_count is not None and split_count > 1:
            result["split_count"] = split_count
            result["split_no"] = split_no if split_no is not None else 0
        elif split_no is not None:
            result["split_no"] = split_no
        return result
    except (struct.error, OverflowError, OSError):
        raise TextError("invalid_gguf", 422) from None


_AUXILIARY_ARCHITECTURES = frozenset({"clip", "dflash", "mtp"})
_AUXILIARY_NAME_PREFIXES = ("mmproj", "dflash-", "dflash_", "mtp-", "mtp_")
_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")
_GENERIC_MODEL_TOKENS = frozenset(
    {
        "gguf",
        "mmproj",
        "dflash",
        "mtp",
        "bf16",
        "f16",
        "f32",
        "q4",
        "q5",
        "q6",
        "q8",
        "k",
        "m",
        "s",
        "l",
        "xl",
        "ud",
        "0",
        "00001",
        "00002",
        "of",
        "instruct",
        "chat",
        "model",
    }
)


@lru_cache(maxsize=256)
def _read_gguf_cached(path_str: str, mtime_ns: int, size: int) -> dict | None:
    try:
        with Path(path_str).open("rb") as stream:
            return read_gguf(stream)
    except Exception:
        return None


def _safe_read_gguf_info(path: Path) -> dict | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        st = path.stat()
        if st.st_size < 64:
            return None
        return _read_gguf_cached(str(path.absolute()), st.st_mtime_ns, st.st_size)
    except Exception:
        return None


def is_auxiliary_gguf(path: Path, info: dict | None = None) -> bool:
    """Return True for companion non-chat GGUFs (vision projectors, DFlash/MTP draft heads)."""
    lowered = path.name.casefold()
    if lowered.startswith(_AUXILIARY_NAME_PREFIXES) or "mmproj" in lowered:
        return True
    parsed = info if info is not None else _safe_read_gguf_info(path)
    if not isinstance(parsed, dict):
        return False
    arch = str(parsed.get("architecture") or "").casefold()
    if arch in _AUXILIARY_ARCHITECTURES:
        return True
    meta = parsed.get("metadata") if isinstance(parsed.get("metadata"), dict) else {}
    gtype = str(meta.get("general.type") or "").casefold()
    return gtype in {"mmproj", "projector", "adapter"}


def _identity_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in _TOKEN_SPLIT_RE.split(text.casefold())
        if tok and len(tok) >= 2 and tok not in _GENERIC_MODEL_TOKENS
    }


def _embedding_length_from_info(info: dict | None) -> int | None:
    if not isinstance(info, dict):
        return None
    meta = info.get("metadata") if isinstance(info.get("metadata"), dict) else {}
    arch = info.get("architecture")
    if isinstance(arch, str) and arch:
        val = meta.get(f"{arch}.embedding_length")
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return val
    for key, val in meta.items():
        if (
            isinstance(key, str)
            and key.endswith(".embedding_length")
            and not key.startswith("clip.")
            and isinstance(val, int)
            and not isinstance(val, bool)
            and val > 0
        ):
            return val
    return None


def discover_companion_mmproj(model_path: Path, model_info: dict | None = None) -> Path | None:
    """Auto-discover a matching ``mmproj*.gguf`` companion in ``model_path.parent``.

    Validates ``general.architecture == 'clip'`` and ``clip.vision.projection_dim`` against
    the model's ``embedding_length`` so mismatched projectors are never accidentally attached.
    """
    parent = model_path.parent
    if not parent.is_dir() or parent.is_symlink():
        return None
    target_info = model_info if model_info is not None else _safe_read_gguf_info(model_path)
    target_dim = _embedding_length_from_info(target_info)
    target_name = str(target_info.get("name") or "") if isinstance(target_info, dict) else ""
    target_tokens = _identity_tokens(f"{model_path.stem} {target_name}")

    best: tuple[int, int, Path] | None = None
    try:
        entries = sorted(parent.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return None
    for entry in entries:
        if entry == model_path or entry.suffix.lower() != ".gguf":
            continue
        if entry.is_symlink() or not entry.is_file():
            continue
        if "mmproj" not in entry.name.casefold():
            continue
        info = _safe_read_gguf_info(entry)
        if not info or str(info.get("architecture") or "").casefold() != "clip":
            continue
        meta = info.get("metadata") if isinstance(info.get("metadata"), dict) else {}
        if meta.get("clip.has_vision_encoder") is False:
            continue
        proj_dim = meta.get("clip.vision.projection_dim")
        if (
            isinstance(target_dim, int)
            and target_dim > 0
            and isinstance(proj_dim, int)
            and proj_dim > 0
            and proj_dim != target_dim
        ):
            continue
        cand_name = str(info.get("name") or "")
        cand_tokens = _identity_tokens(f"{entry.stem} {cand_name}")
        overlap = len(target_tokens & cand_tokens)
        # Require either explicit name overlap or an unnamed generic mmproj-*.gguf
        # (e.g. mmproj-BF16.gguf / mmproj-F16.gguf placed beside a single model).
        if overlap == 0 and cand_tokens:
            continue
        # Prefer BF16/F16 over F32 on VRAM-constrained GPUs when overlap ties.
        prefer_half = 1 if any(tag in entry.name.casefold() for tag in ("bf16", "f16")) else 0
        rank = (overlap, prefer_half, entry)
        if best is None or rank[:2] > best[:2]:
            best = rank
    return best[2] if best is not None else None


def infer_draft_spec_type(draft_path: Path, draft_info: dict | None = None) -> str:
    """Infer the ``llama-server --spec-type`` value for a given draft GGUF file."""
    info = draft_info if draft_info is not None else _safe_read_gguf_info(draft_path)
    arch = str(info.get("architecture") or "").casefold() if isinstance(info, dict) else ""
    meta = (
        info.get("metadata")
        if isinstance(info, dict) and isinstance(info.get("metadata"), dict)
        else {}
    )
    name = str(info.get("name") or draft_path.stem).casefold() if isinstance(info, dict) else ""
    if arch == "dflash" or "dflash" in draft_path.name.casefold():
        if (
            isinstance(meta.get("dflash.selector_rank"), int)
            or "df2" in name
            or "dflash2" in draft_path.name.casefold()
        ):
            return "draft-dflash2"
        return "draft-dflash"
    if arch == "mtp" or draft_path.name.casefold().startswith(("mtp-", "mtp_")):
        return "draft-mtp"
    return "draft-simple"


def discover_companion_draft(
    model_path: Path, model_info: dict | None = None
) -> tuple[Path, str] | None:
    """Auto-discover a purpose-built companion DFlash/MTP draft GGUF in ``model_path.parent``."""
    parent = model_path.parent
    if not parent.is_dir() or parent.is_symlink():
        return None
    target_info = model_info if model_info is not None else _safe_read_gguf_info(model_path)
    target_dim = _embedding_length_from_info(target_info)
    target_name = str(target_info.get("name") or "") if isinstance(target_info, dict) else ""
    target_tokens = _identity_tokens(f"{model_path.stem} {target_name}")

    best: tuple[int, int, Path, str] | None = None
    try:
        entries = sorted(parent.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return None
    for entry in entries:
        if entry == model_path or entry.suffix.lower() != ".gguf":
            continue
        if entry.is_symlink() or not entry.is_file():
            continue
        lowered = entry.name.casefold()
        if not (lowered.startswith(("dflash-", "dflash_", "mtp-", "mtp_")) or "dflash" in lowered):
            continue
        info = _safe_read_gguf_info(entry)
        if not info:
            continue
        arch = str(info.get("architecture") or "").casefold()
        if arch not in {"dflash", "mtp"}:
            continue
        cand_dim = _embedding_length_from_info(info)
        if (
            isinstance(target_dim, int)
            and target_dim > 0
            and isinstance(cand_dim, int)
            and cand_dim > 0
            and cand_dim != target_dim
        ):
            continue
        meta = info.get("metadata") if isinstance(info.get("metadata"), dict) else {}
        base_name = str(meta.get("general.base_model.0.name") or "")
        cand_tokens = _identity_tokens(f"{entry.stem} {base_name}")
        overlap = len(target_tokens & cand_tokens)
        if overlap == 0:
            continue
        spec_type = infer_draft_spec_type(entry, info)
        # Prefer DFlash (small, fast, high acceptance) over standalone MTP heads.
        kind_score = 2 if spec_type in {"draft-dflash2", "draft-dflash"} else 1
        rank = (kind_score, overlap, entry, spec_type)
        if best is None or rank[:2] > best[:2]:
            best = rank
    return (best[2], best[3]) if best is not None else None


_SMALL_DRAFT_SIZE_RE = re.compile(r"(?:^|[-_.])(0\.[4-9]|1\.[0-5])b(?:$|[-_.])", re.IGNORECASE)
_FAMILY_RE = re.compile(r"(qwen|llama|mistral|gemma|deepseek|phi)", re.IGNORECASE)


def discover_companion_small_draft(model_path: Path, model_info: dict | None = None) -> Path | None:
    """Discover a small standalone same-family draft GGUF (e.g. ``Qwen3.5-0.8B``) in parent dir."""
    parent = model_path.parent
    if not parent.is_dir() or parent.is_symlink():
        return None
    target_info = model_info if model_info is not None else _safe_read_gguf_info(model_path)
    target_name = str(target_info.get("name") or "") if isinstance(target_info, dict) else ""
    fam_match = _FAMILY_RE.search(f"{model_path.stem} {target_name}")
    target_family = fam_match.group(1).casefold() if fam_match else None

    best: tuple[int, int, Path] | None = None
    try:
        entries = sorted(parent.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return None
    for entry in entries:
        if entry == model_path or entry.suffix.lower() != ".gguf":
            continue
        if entry.is_symlink() or not entry.is_file():
            continue
        lowered = entry.name.casefold()
        if lowered.startswith(_AUXILIARY_NAME_PREFIXES) or "mmproj" in lowered:
            continue
        try:
            size_bytes = entry.stat().st_size
        except OSError:
            continue
        # Only consider compact draft LLMs (<= 1.6 GiB) or filenames tagged 0.4B..1.5B.
        has_small_tag = bool(_SMALL_DRAFT_SIZE_RE.search(entry.name))
        if size_bytes > int(1.6 * 1024**3) or (not has_small_tag and size_bytes > 1024**3):
            continue
        if target_family and target_family not in lowered:
            continue
        info = _safe_read_gguf_info(entry)
        if not info or is_auxiliary_gguf(entry, info):
            continue
        prefer_q8 = 1 if "q8_0" in entry.name.casefold() else 0
        rank = (1 if has_small_tag else 0, prefer_q8, entry)
        if best is None or rank[:2] > best[:2]:
            best = rank
    return best[2] if best is not None else None
