"""Typed models, presets, and error definitions for local Image Generation."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator

from omnicore.schemas import BackendInfo, WireModel
from omnicore.text.types import TextError

IMAGE_TERMINAL = {"completed", "cancelled", "failed", "interrupted"}

SamplerName = Literal[
    "euler",
    "euler_a",
    "heun",
    "dpm2",
    "dpm++2s_a",
    "dpm++2m",
    "dpm++2mv2",
    "ipndm",
    "ipndm_v",
    "lcm",
    "ddim_trailing",
    "tcd",
]

SAMPLERS: tuple[str, ...] = (
    "euler_a",
    "euler",
    "dpm++2m",
    "dpm++2mv2",
    "dpm++2s_a",
    "heun",
    "dpm2",
    "lcm",
    "ddim_trailing",
    "tcd",
    "ipndm",
    "ipndm_v",
)


class ResolutionPreset(WireModel):
    id: str
    label: str
    width: int
    height: int
    vram_tier: Literal["low", "balanced", "8gb_max"]
    recommended_steps: int = 20
    recommended_vae_tiling: bool = False


# Safe presets tuned for 8 GB VRAM (RTX 4060).
RESOLUTION_PRESETS: tuple[ResolutionPreset, ...] = (
    ResolutionPreset(
        id="sd15_square",
        label="512 × 512 (Fast / SD 1.5)",
        width=512,
        height=512,
        vram_tier="low",
        recommended_steps=20,
        recommended_vae_tiling=False,
    ),
    ResolutionPreset(
        id="sd15_portrait",
        label="512 × 768 (Portrait)",
        width=512,
        height=768,
        vram_tier="low",
        recommended_steps=22,
        recommended_vae_tiling=False,
    ),
    ResolutionPreset(
        id="sd15_landscape",
        label="768 × 512 (Landscape)",
        width=768,
        height=512,
        vram_tier="low",
        recommended_steps=22,
        recommended_vae_tiling=False,
    ),
    ResolutionPreset(
        id="balanced_square",
        label="768 × 768 (Balanced)",
        width=768,
        height=768,
        vram_tier="balanced",
        recommended_steps=24,
        recommended_vae_tiling=True,
    ),
    ResolutionPreset(
        id="sdxl_square",
        label="1024 × 1024 (SDXL / Flux)",
        width=1024,
        height=1024,
        vram_tier="8gb_max",
        recommended_steps=25,
        recommended_vae_tiling=True,
    ),
    ResolutionPreset(
        id="sdxl_portrait",
        label="832 × 1216 (SDXL Portrait)",
        width=832,
        height=1216,
        vram_tier="8gb_max",
        recommended_steps=25,
        recommended_vae_tiling=True,
    ),
    ResolutionPreset(
        id="sdxl_landscape",
        label="1216 × 832 (SDXL Landscape)",
        width=1216,
        height=832,
        vram_tier="8gb_max",
        recommended_steps=25,
        recommended_vae_tiling=True,
    ),
)


class ImageError(TextError):
    """Structured image generation error inheriting TextError for uniform FastAPI handling."""


class ImageModelRecord(WireModel):
    id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    format: Literal["gguf", "safetensors", "ckpt"]
    architecture: str = Field(default="unknown", max_length=64)
    size_bytes: int = Field(ge=0)
    location: str = Field(min_length=1, max_length=4096)
    vae_path: str | None = Field(default=None, max_length=4096)
    llm_path: str | None = Field(default=None, max_length=4096)
    t5xxl_path: str | None = Field(default=None, max_length=4096)
    clip_l_path: str | None = Field(default=None, max_length=4096)
    use_diffusion_model: bool = False
    metadata: dict = Field(default_factory=dict)
    created_at: str


class ImageModelImport(WireModel):
    path: str = Field(min_length=1, max_length=4096)
    name: str | None = Field(default=None, max_length=256)
    architecture: str | None = Field(default=None, max_length=64)
    vae_path: str | None = Field(default=None, max_length=4096)
    llm_path: str | None = Field(default=None, max_length=4096)
    t5xxl_path: str | None = Field(default=None, max_length=4096)
    clip_l_path: str | None = Field(default=None, max_length=4096)
    use_diffusion_model: bool | None = None
    refresh_existing: bool = False


class ImageModelUpdate(WireModel):
    name: str | None = Field(default=None, min_length=1, max_length=256)
    architecture: str | None = Field(default=None, min_length=1, max_length=64)
    vae_path: str | None = Field(default=None, max_length=4096)
    llm_path: str | None = Field(default=None, max_length=4096)
    t5xxl_path: str | None = Field(default=None, max_length=4096)
    clip_l_path: str | None = Field(default=None, max_length=4096)
    use_diffusion_model: bool | None = None


class ImageDirectoryRequest(WireModel):
    path: str = Field(min_length=1, max_length=4096)


class ImageDirectoriesResponse(WireModel):
    directories: list[str]
    default_directory: str
    removable: list[str]


class ImageParameters(WireModel):
    prompt: str = Field(min_length=1, max_length=4000)
    negative_prompt: str = Field(default="", max_length=4000)
    width: int = Field(default=512, ge=64, le=2048)
    height: int = Field(default=512, ge=64, le=2048)
    steps: int = Field(default=20, ge=1, le=150)
    cfg_scale: float = Field(default=7.0, ge=1.0, le=30.0)
    seed: int = Field(default=-1, ge=-1, le=2**31 - 1)
    sampler: SamplerName = "euler_a"
    vae_tiling: bool = True
    clip_on_cpu: bool = False
    offload_to_cpu: bool = False
    device: Literal["auto", "cuda", "cpu"] = "auto"

    @field_validator("width", "height")
    @classmethod
    def multiple_of_8(cls, value: int) -> int:
        if value % 8 != 0:
            raise ValueError("Width and height must be multiples of 8")
        return value


class ImageGenerationRequest(ImageParameters):
    model_id: str = Field(min_length=1, max_length=128)


class ImageRecord(WireModel):
    id: str
    job_id: str
    filename: str
    url: str
    prompt: str
    negative_prompt: str = ""
    model_id: str
    model_name: str
    width: int
    height: int
    steps: int
    cfg_scale: float
    seed: int
    sampler: SamplerName
    device: str | None = None
    generation_seconds: float | None = Field(default=None, ge=0)
    model_load_seconds: float | None = Field(default=None, ge=0)
    peak_vram_bytes: int | None = Field(default=None, ge=0)
    vram_freed_before_bytes: int | None = Field(default=None, ge=0)
    file_size_bytes: int = Field(default=0, ge=0)
    created_at: str


class ImageGenerationRecord(WireModel):
    id: str
    model_id: str
    model_name: str | None = None
    state: Literal[
        "queued",
        "switching_vram",
        "loading_model",
        "running",
        "decoding",
        "completed",
        "cancelled",
        "failed",
        "interrupted",
    ] = "queued"
    parameters: ImageParameters
    resolved_seed: int | None = None
    current_step: int = Field(default=0, ge=0)
    total_steps: int = Field(default=0, ge=0)
    progress: float = Field(default=0.0, ge=0.0, le=1.0)
    elapsed_seconds: float = Field(default=0.0, ge=0.0)
    generation_seconds: float | None = Field(default=None, ge=0.0)
    model_load_seconds: float | None = Field(default=None, ge=0.0)
    peak_vram_bytes: int | None = Field(default=None, ge=0)
    vram_freed_before_bytes: int | None = Field(default=None, ge=0)
    execution_device: str | None = None
    image_id: str | None = None
    image_url: str | None = None
    sequence: int = 0
    error_code: str | None = None
    created_at: str
    updated_at: str


class ImageEngineCandidate(WireModel):
    path: str
    mode: Literal["cli", "server"]
    available: bool
    version: str | None = None
    cuda_supported: bool = False
    error_code: str | None = None


class ImageEngineDiagnostic(WireModel):
    execution_mode: Literal["one_shot_cli"] | None = None
    persistent_server_ready: bool = False
    info: BackendInfo
    executable: str | None = None
    mode: Literal["cli", "server"] | None = None
    cuda_supported: bool = False
    candidates: list[ImageEngineCandidate] = Field(default_factory=list)
    samplers: list[str] = Field(default_factory=lambda: list(SAMPLERS))
    presets: list[ResolutionPreset] = Field(default_factory=lambda: list(RESOLUTION_PRESETS))


class ImageStats(WireModel):
    total_images: int = 0
    total_jobs: int = 0
    completed_jobs: int = 0
    cancelled_jobs: int = 0
    failed_jobs: int = 0
    average_generation_seconds: float | None = None
    last_generation_seconds: float | None = None
    peak_vram_bytes: int | None = None
    last_peak_vram_bytes: int | None = None
    active_job_id: str | None = None
    queue_depth: int = 0
