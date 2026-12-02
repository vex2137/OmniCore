"""Safe discovery, import, and removal for local diffusion models (.safetensors, .gguf, .ckpt)."""

from __future__ import annotations

import os
import uuid
from contextlib import suppress
from pathlib import Path

from omnicore.image.store import ImageStore
from omnicore.image.types import ImageError, ImageModelRecord
from omnicore.text.files import FilePolicy
from omnicore.text.store import timestamp

SUPPORTED_IMAGE_FORMATS = {
    ".safetensors": "safetensors",
    ".gguf": "gguf",
    ".ckpt": "ckpt",
}


def infer_architecture(filename: str) -> str:
    lower = filename.casefold()
    if "flux" in lower:
        return "flux"
    if "sd3.5" in lower or "sd3_5" in lower or "sd3" in lower:
        return "sd3"
    if "sdxl" in lower or "xl" in lower or "pony" in lower or "illustrious" in lower:
        return "sdxl"
    if "sd15" in lower or "sd1.5" in lower or "v1-5" in lower or "dreamshaper" in lower:
        return "sd15"
    return "sd"


class ImageModelManager:
    def __init__(self, store: ImageStore, policy: FilePolicy, default_dir: Path):
        self.store = store
        self.policy = policy
        self.default_dir = default_dir

    def ensure_dir(self) -> None:
        self.default_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    def import_file(
        self,
        path: Path,
        *,
        name: str | None = None,
        architecture: str | None = None,
        refresh_existing: bool = False,
    ) -> ImageModelRecord:
        validated = self.policy.validate(path)
        fmt = SUPPORTED_IMAGE_FORMATS.get(validated.suffix.lower())
        if not fmt:
            raise ImageError("unsupported_image_model_format", 422)

        with self.policy.open(validated) as stream:
            info = os.fstat(stream.fileno())
            size_bytes = info.st_size
            identity = (info.st_dev, info.st_ino)
            mtime_ns = info.st_mtime_ns

        existing = self.store.model_by_location(str(validated))
        if existing and not refresh_existing:
            if (
                existing.size_bytes == size_bytes
                and existing.metadata.get("file_mtime_ns") == mtime_ns
            ):
                return existing

        model_id = existing.id if existing else uuid.uuid4().hex
        arch = architecture or (
            existing.architecture if existing else infer_architecture(validated.name)
        )
        display_name = name or (existing.name if existing else validated.stem)
        record = ImageModelRecord(
            id=model_id,
            name=display_name[:256],
            format=fmt,
            architecture=arch[:64],
            size_bytes=size_bytes,
            location=str(validated),
            vae_path=existing.vae_path if existing else None,
            metadata={
                **(existing.metadata if existing else {}),
                "file_mtime_ns": mtime_ns,
                "filename": validated.name,
            },
            created_at=existing.created_at if existing else timestamp(),
        )
        return self.store.save_model(record, identity=identity)

    def scan(self, *, import_all_roots: bool = False) -> list[ImageModelRecord]:
        self.ensure_dir()
        roots = self.policy.roots if import_all_roots else (self.default_dir.absolute(),)
        for root in roots:
            if not root.is_dir() or root.is_symlink():
                continue
            for entry in sorted(root.iterdir()):
                if entry.is_symlink() or not entry.is_file():
                    continue
                if entry.suffix.lower() not in SUPPORTED_IMAGE_FORMATS:
                    continue
                with suppress(Exception):
                    self.import_file(entry, refresh_existing=False)
        return self.store.models()

    def validated_reference(self, model_id: str) -> tuple[ImageModelRecord, Path]:
        record = self.store.model(model_id)
        path = self.policy.validate(Path(record.location), registered=True)
        with self.policy.open(path, registered=True) as stream:
            info = os.fstat(stream.fileno())
            expected = self.store.model_identity(model_id)
            if expected != (None, None) and (info.st_dev, info.st_ino) != expected:
                raise ImageError("model_file_changed", 409)
            if info.st_size != record.size_bytes:
                raise ImageError("model_file_changed", 409)
        return record, path

    def remove(self, model_id: str, *, delete_file: bool = False) -> None:
        record = self.store.model(model_id)
        if delete_file:
            dev, ino = self.store.model_identity(model_id)
            if dev is not None and ino is not None:
                self.policy.remove(Path(record.location), dev, ino)
        self.store.delete_model(model_id)
