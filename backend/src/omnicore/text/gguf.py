"""Bounded GGUF v2/v3 reader. Structural validation is not an inference test."""

import hashlib
import math
import os
import re
import struct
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
        path.parent / f"{prefix}-{idx:05d}-of-{total:05d}{suffix}"
        for idx in range(1, total + 1)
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
            for _ in range(count):
                string(False)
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
                "general.file_type",
                "general.license",
                "general.alignment",
                "general.quantization_version",
                "tokenizer.chat_template",
                "split.count",
                "split.no",
                "split.tensors.count",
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
                    ".expert_count",
                    ".expert_used_count",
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
