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
    if any(tok in lower for tok in ("flux2", "flux.2", "flux-2", "flux_2", "klein")):
        return "flux2"
    if any(tok in lower for tok in ("z-image", "z_image", "zimage")):
        return "z-image"
    if "flux" in lower:
        return "flux"
    if "sd3.5" in lower or "sd3_5" in lower or "sd3" in lower:
        return "sd3"
    if "sdxl" in lower or "xl" in lower or "pony" in lower or "illustrious" in lower:
        return "sdxl"
    if "sd15" in lower or "sd1.5" in lower or "v1-5" in lower or "dreamshaper" in lower:
        return "sd15"
    return "sd"


def classify_component(filename: str) -> str:
    """Classify diffusion checkpoint vs companion encoder/VAE files in model subfolders."""
    lower = filename.casefold()
    stem = Path(lower).stem
    if any(tok in lower for tok in ("t5xxl", "t5-xxl", "t5_xxl", "umt5")):
        return "t5xxl"
    if any(tok in lower for tok in ("clip_l", "clip-l", "clipl", "clip_g", "clip-g")):
        return "clip_l"
    llm_tokens = ("qwen", "llama", "mistral", "gemma", "text_encoder", "text-encoder")
    if any(tok in lower for tok in llm_tokens):
        return "llm"
    if stem == "ae" or stem.endswith(("_ae", "-ae")) or "vae" in lower or "taesd" in lower:
        if not any(tok in lower for tok in ("sdxl", "sd15", "flux1", "flux-1", "flux2", "z-image")):
            return "vae"
        if "vae" in lower or stem.endswith(("_ae", "-ae")):
            return "vae"
    return "diffusion"


def _is_split_architecture(arch: str, fmt: str) -> bool:
    if arch in {"flux2", "z-image"}:
        return True
    return fmt == "gguf" and arch in {"flux", "sd3"}


class ImageModelManager:
    def __init__(self, store: ImageStore, policy: FilePolicy, default_dir: Path):
        self.store = store
        self.policy = policy
        self.default_dir = default_dir
        self._base_roots = tuple(dict.fromkeys(p.absolute() for p in (*policy.roots, default_dir)))

    def sync_policy_roots(self) -> None:
        """Rebuild FilePolicy.roots from base roots plus persisted user scan directories."""
        ordered: list[Path] = []
        seen: set[Path] = set()
        for root in (*self._base_roots, *(Path(p) for p in self.store.scan_dirs())):
            abs_root = root.absolute()
            if abs_root not in seen:
                seen.add(abs_root)
                ordered.append(abs_root)
        self.policy.roots = tuple(ordered)

    def ensure_dir(self) -> None:
        self.default_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.sync_policy_roots()

    def scan_directories(self) -> dict[str, object]:
        self.sync_policy_roots()
        base_set = {p.absolute() for p in self._base_roots}
        dirs = [str(p) for p in self.policy.roots]
        removable = [str(p) for p in self.policy.roots if p.absolute() not in base_set]
        return {
            "directories": dirs,
            "default_directory": str(self.default_dir.absolute()),
            "removable": removable,
        }

    def _validate_user_directory(self, path: Path) -> Path:
        raw = path.expanduser()
        if not raw.is_absolute() or ".." in raw.parts or raw.is_symlink():
            raise ImageError("invalid_path", 403)
        resolved = raw.resolve()
        if not resolved.is_dir():
            raise ImageError("invalid_path", 422)
        home = Path.home().resolve()
        allowed_ancestors = (
            home,
            self.default_dir.parent.resolve(),
            *(p.resolve() for p in self._base_roots),
        )
        if not any(resolved == root or resolved.is_relative_to(root) for root in allowed_ancestors):
            raise ImageError("invalid_path", 403)
        return resolved

    def add_scan_directory(self, path: Path) -> dict[str, object]:
        validated = self._validate_user_directory(path)
        self.store.add_scan_dir(str(validated), timestamp())
        self.sync_policy_roots()
        return self.scan_directories()

    def remove_scan_directory(self, path: Path) -> dict[str, object]:
        target = str(path.expanduser().absolute())
        base_set = {str(p.absolute()) for p in self._base_roots}
        if target in base_set:
            raise ImageError("invalid_path", 403)
        self.store.remove_scan_dir(target)
        self.sync_policy_roots()
        return self.scan_directories()

    def _validate_optional_component(self, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        validated = self.policy.validate(Path(cleaned))
        with self.policy.open(validated):
            pass
        return str(validated)

    def import_file(
        self,
        path: Path,
        *,
        name: str | None = None,
        architecture: str | None = None,
        vae_path: str | None = None,
        llm_path: str | None = None,
        t5xxl_path: str | None = None,
        clip_l_path: str | None = None,
        use_diffusion_model: bool | None = None,
        refresh_existing: bool = False,
    ) -> ImageModelRecord:
        self.sync_policy_roots()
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
        if (
            existing
            and not refresh_existing
            and vae_path is None
            and llm_path is None
            and t5xxl_path is None
            and clip_l_path is None
            and use_diffusion_model is None
            and existing.size_bytes == size_bytes
            and existing.metadata.get("file_mtime_ns") == mtime_ns
        ):
            return existing

        model_id = existing.id if existing else uuid.uuid4().hex
        arch = architecture or (
            existing.architecture
            if existing
            else infer_architecture(f"{validated.parent.name} {validated.name}")
        )
        display_name = name or (existing.name if existing else validated.stem)
        resolved_vae = (
            self._validate_optional_component(vae_path)
            if vae_path is not None
            else (existing.vae_path if existing else None)
        )
        resolved_llm = (
            self._validate_optional_component(llm_path)
            if llm_path is not None
            else (existing.llm_path if existing else None)
        )
        resolved_t5 = (
            self._validate_optional_component(t5xxl_path)
            if t5xxl_path is not None
            else (existing.t5xxl_path if existing else None)
        )
        resolved_clip = (
            self._validate_optional_component(clip_l_path)
            if clip_l_path is not None
            else (existing.clip_l_path if existing else None)
        )
        has_companions = bool(resolved_llm or resolved_t5 or resolved_clip)
        resolved_split = (
            use_diffusion_model
            if use_diffusion_model is not None
            else (has_companions or _is_split_architecture(arch, fmt))
        )
        record = ImageModelRecord(
            id=model_id,
            name=display_name[:256],
            format=fmt,
            architecture=arch[:64],
            size_bytes=size_bytes,
            location=str(validated),
            vae_path=resolved_vae,
            llm_path=resolved_llm,
            t5xxl_path=resolved_t5,
            clip_l_path=resolved_clip,
            use_diffusion_model=resolved_split,
            metadata={
                **(existing.metadata if existing else {}),
                "file_mtime_ns": mtime_ns,
                "filename": validated.name,
            },
            created_at=existing.created_at if existing else timestamp(),
        )
        return self.store.save_model(record, identity=identity)

    def update_model(
        self,
        model_id: str,
        *,
        name: str | None = None,
        architecture: str | None = None,
        vae_path: str | None = None,
        llm_path: str | None = None,
        t5xxl_path: str | None = None,
        clip_l_path: str | None = None,
        use_diffusion_model: bool | None = None,
        fields_set: set[str] | None = None,
    ) -> ImageModelRecord:
        self.sync_policy_roots()
        existing = self.store.model(model_id)
        provided = fields_set or set()
        resolved_vae = (
            self._validate_optional_component(vae_path)
            if "vae_path" in provided
            else existing.vae_path
        )
        resolved_llm = (
            self._validate_optional_component(llm_path)
            if "llm_path" in provided
            else existing.llm_path
        )
        resolved_t5 = (
            self._validate_optional_component(t5xxl_path)
            if "t5xxl_path" in provided
            else existing.t5xxl_path
        )
        resolved_clip = (
            self._validate_optional_component(clip_l_path)
            if "clip_l_path" in provided
            else existing.clip_l_path
        )
        next_arch = (architecture or existing.architecture)[:64]
        has_companions = bool(resolved_llm or resolved_t5 or resolved_clip)
        next_split = (
            use_diffusion_model
            if "use_diffusion_model" in provided and use_diffusion_model is not None
            else (
                has_companions
                or existing.use_diffusion_model
                or _is_split_architecture(next_arch, existing.format)
            )
        )
        updated = existing.model_copy(
            update={
                "name": (name or existing.name)[:256],
                "architecture": next_arch,
                "vae_path": resolved_vae,
                "llm_path": resolved_llm,
                "t5xxl_path": resolved_t5,
                "clip_l_path": resolved_clip,
                "use_diffusion_model": next_split,
            }
        )
        dev, ino = self.store.model_identity(model_id)
        id_pair = (dev, ino) if dev is not None and ino is not None else None
        return self.store.save_model(updated, identity=id_pair)

    def _scan_directory(self, directory: Path, *, pair_companions: bool) -> None:
        files = [
            entry
            for entry in sorted(directory.iterdir())
            if not entry.is_symlink()
            and entry.is_file()
            and entry.suffix.lower() in SUPPORTED_IMAGE_FORMATS
        ]
        if not files:
            return
        diffusion_files: list[Path] = []
        companions: dict[str, Path] = {}
        for entry in files:
            role = classify_component(entry.name)
            if role == "diffusion":
                diffusion_files.append(entry)
            elif role not in companions:
                companions[role] = entry
        for entry in diffusion_files:
            kwargs: dict[str, object] = {"refresh_existing": False}
            if pair_companions and companions:
                existing = self.store.model_by_location(str(entry.absolute()))
                has_existing_comps = existing is not None and any(
                    (
                        existing.vae_path,
                        existing.llm_path,
                        existing.t5xxl_path,
                        existing.clip_l_path,
                    )
                )
                if not has_existing_comps:
                    if "vae" in companions:
                        kwargs["vae_path"] = str(companions["vae"].absolute())
                    if "llm" in companions:
                        kwargs["llm_path"] = str(companions["llm"].absolute())
                    if "t5xxl" in companions:
                        kwargs["t5xxl_path"] = str(companions["t5xxl"].absolute())
                    if "clip_l" in companions:
                        kwargs["clip_l_path"] = str(companions["clip_l"].absolute())
            with suppress(Exception):
                self.import_file(entry, **kwargs)

    def scan(self, *, import_all_roots: bool = False) -> list[ImageModelRecord]:
        self.ensure_dir()
        roots = self.policy.roots if import_all_roots else self.policy.roots
        for root in roots:
            if not root.is_dir() or root.is_symlink():
                continue
            # Top-level files plus 1-level subfolders (e.g. flux2-klein/, z-image/)
            self._scan_directory(root, pair_companions=True)
            for sub in sorted(root.iterdir()):
                if sub.is_symlink() or not sub.is_dir() or sub.name.startswith("."):
                    continue
                self._scan_directory(sub, pair_companions=True)
        return self.store.models()

    def validated_reference(self, model_id: str) -> tuple[ImageModelRecord, Path]:
        self.sync_policy_roots()
        record = self.store.model(model_id)
        path = self.policy.validate(Path(record.location), registered=True)
        with self.policy.open(path, registered=True) as stream:
            info = os.fstat(stream.fileno())
            expected = self.store.model_identity(model_id)
            if expected != (None, None) and (info.st_dev, info.st_ino) != expected:
                raise ImageError("model_file_changed", 409)
            if info.st_size != record.size_bytes:
                raise ImageError("model_file_changed", 409)
        for comp_path in (record.vae_path, record.llm_path, record.t5xxl_path, record.clip_l_path):
            if comp_path:
                comp = self.policy.validate(Path(comp_path), registered=True)
                with self.policy.open(comp, registered=True):
                    pass
        return record, path

    def remove(self, model_id: str, *, delete_file: bool = False) -> None:
        record = self.store.model(model_id)
        if delete_file:
            dev, ino = self.store.model_identity(model_id)
            if dev is not None and ino is not None:
                self.policy.remove(Path(record.location), dev, ino)
        self.store.delete_model(model_id)
