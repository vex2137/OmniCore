"""Typed schemas, 8 GB hardware presets, validation, and errors for video generation."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator, model_validator

from omnicore.schemas import BackendInfo, WireModel
from omnicore.text.types import TextError

VIDEO_TERMINAL = frozenset({"completed", "cancelled", "failed", "interrupted"})

VideoJobState = Literal[
    "queued",
    "running",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
]

VideoJobPhase = Literal[
    "queued",
    "switching_vram",
    "loading_model",
    "rendering",
    "post_processing",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
]

VideoRunnerKind = Literal["auto", "sd-cli", "ltx", "wan", "generic"]


class VideoError(TextError):
    """Structured video generation error inheriting TextError for uniform FastAPI handling."""


class VideoPreset(WireModel):
    id: str
    label: str
    width: int
    height: int
    fps: int
    num_frames: int
    duration_seconds: float
    recommended_steps: int
    vram_tier: Literal["low", "balanced", "8gb_max"]
    recommended_offload_to_cpu: bool = True
    recommended_clip_on_cpu: bool = True
    recommended_vae_tiling: bool = True


# Conservative presets tuned for 8 GB VRAM / consumer system RAM.
# All dimensions are multiples of 16 and frame counts use 4k+1 for diffusion video compatibility.
VIDEO_PRESETS: tuple[VideoPreset, ...] = (
    VideoPreset(
        id="draft_480x272",
        label="480 × 272 · 8 fps · 17f (Draft / Low VRAM)",
        width=480,
        height=272,
        fps=8,
        num_frames=17,
        duration_seconds=2.125,
        recommended_steps=16,
        vram_tier="low",
        recommended_offload_to_cpu=True,
        recommended_clip_on_cpu=True,
        recommended_vae_tiling=True,
    ),
    VideoPreset(
        id="fast_512x320",
        label="512 × 320 · 12 fps · 25f (Fast)",
        width=512,
        height=320,
        fps=12,
        num_frames=25,
        duration_seconds=2.083,
        recommended_steps=20,
        vram_tier="low",
        recommended_offload_to_cpu=True,
        recommended_clip_on_cpu=True,
        recommended_vae_tiling=True,
    ),
    VideoPreset(
        id="balanced_640x368",
        label="640 × 368 · 16 fps · 33f (Balanced)",
        width=640,
        height=368,
        fps=16,
        num_frames=33,
        duration_seconds=2.062,
        recommended_steps=24,
        vram_tier="balanced",
        recommended_offload_to_cpu=True,
        recommended_clip_on_cpu=True,
        recommended_vae_tiling=True,
    ),
    VideoPreset(
        id="quality_832x480",
        label="832 × 480 · 16 fps · 49f (8 GB High + CPU Offload)",
        width=832,
        height=480,
        fps=16,
        num_frames=49,
        duration_seconds=3.062,
        recommended_steps=28,
        vram_tier="8gb_max",
        recommended_offload_to_cpu=True,
        recommended_clip_on_cpu=True,
        recommended_vae_tiling=True,
    ),
)


class VideoParameters(WireModel):
    prompt: str = Field(min_length=1, max_length=4000)
    negative_prompt: str = Field(default="", max_length=4000)
    width: int = Field(default=512, ge=128, le=1280)
    height: int = Field(default=320, ge=128, le=1280)
    fps: int = Field(default=12, ge=1, le=60)
    num_frames: int | None = Field(default=None, ge=1, le=241)
    duration_seconds: float | None = Field(default=None, ge=0.25, le=15.0)
    steps: int = Field(default=20, ge=1, le=100)
    cfg_scale: float = Field(default=6.0, ge=1.0, le=20.0)
    seed: int = Field(default=-1, ge=-1, le=2**31 - 1)
    device: Literal["auto", "cuda", "cpu"] = "auto"
    offload_to_cpu: bool = True
    clip_on_cpu: bool = True
    vae_tiling: bool = True
    low_vram: bool = True
    max_vram_gb: float = Field(default=8.0, ge=1.0, le=128.0)
    crf: int = Field(default=23, ge=14, le=35)

    @field_validator("prompt")
    @classmethod
    def prompt_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Prompt must not be empty")
        return stripped

    @field_validator("width", "height")
    @classmethod
    def multiple_of_16(cls, value: int) -> int:
        if value % 16 != 0:
            raise ValueError("Width and height must be multiples of 16")
        return value

    @model_validator(mode="after")
    def resolve_frames_and_duration(self) -> VideoParameters:
        if self.num_frames is None and self.duration_seconds is None:
            self.num_frames = 25
            self.duration_seconds = round(self.num_frames / self.fps, 3)
        elif self.num_frames is None and self.duration_seconds is not None:
            derived = max(1, round(self.duration_seconds * self.fps))
            if derived > 241:
                raise ValueError("Requested duration_seconds and fps exceed maximum 241 frames")
            self.num_frames = derived
        elif self.num_frames is not None and self.duration_seconds is None:
            self.duration_seconds = round(self.num_frames / self.fps, 3)
        elif self.num_frames is not None and self.duration_seconds is not None:
            expected_frames = self.duration_seconds * self.fps
            tolerance = max(2.0, self.fps * 0.25)
            if abs(self.num_frames - expected_frames) > tolerance:
                raise ValueError(
                    "num_frames and duration_seconds disagree for the selected fps; "
                    "omit one or provide matching values"
                )
        return self

    @property
    def resolved_frames(self) -> int:
        return self.num_frames if self.num_frames is not None else 25

    @property
    def pixel_frames(self) -> int:
        return self.width * self.height * self.resolved_frames


class VideoGenerationRequest(VideoParameters):
    backend_id: str | None = Field(
        default=None, min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._-]+$"
    )
    model_id: str | None = Field(default=None, min_length=1, max_length=256)
    runner: VideoRunnerKind | None = None


class VideoBackendStatus(WireModel):
    id: str
    kind: Literal["local", "external"]
    uses_local_gpu: bool
    available: bool
    version: str | None = None
    runner: str | None = None
    executable: str | None = None
    endpoint: str | None = None
    cuda_supported: bool = False
    default_model: str | None = None
    error_code: str | None = None
    info: BackendInfo


class VideoBackendsResponse(WireModel):
    default_backend: str | None = None
    ffmpeg_available: bool = False
    ffmpeg_path: str | None = None
    media_dir: str
    max_frames: int
    max_pixel_frames: int
    backends: list[VideoBackendStatus] = Field(default_factory=list)
    presets: list[VideoPreset] = Field(default_factory=lambda: list(VIDEO_PRESETS))


class VideoRecord(WireModel):
    id: str
    job_id: str
    filename: str
    url: str
    prompt: str
    negative_prompt: str = ""
    backend_id: str
    backend_kind: Literal["local", "external"]
    model_name: str | None = None
    width: int
    height: int
    fps: int
    num_frames: int
    duration_seconds: float
    steps: int
    cfg_scale: float
    seed: int
    device: str | None = None
    offload_to_cpu: bool = True
    clip_on_cpu: bool = True
    vae_tiling: bool = True
    low_vram: bool = True
    model_load_seconds: float | None = Field(default=None, ge=0.0)
    render_seconds: float | None = Field(default=None, ge=0.0)
    postprocess_seconds: float | None = Field(default=None, ge=0.0)
    total_seconds: float | None = Field(default=None, ge=0.0)
    peak_vram_bytes: int | None = Field(default=None, ge=0)
    peak_ram_bytes: int | None = Field(default=None, ge=0)
    vram_freed_before_bytes: int | None = Field(default=None, ge=0)
    file_size_bytes: int = Field(default=0, ge=0)
    created_at: str


class VideoGenerationRecord(WireModel):
    id: str
    backend_id: str
    backend_kind: Literal["local", "external"]
    model_name: str | None = None
    state: VideoJobState = "queued"
    phase: VideoJobPhase = "queued"
    parameters: VideoParameters
    resolved_seed: int | None = None
    current_step: int = Field(default=0, ge=0)
    total_steps: int = Field(default=0, ge=0)
    current_frame: int = Field(default=0, ge=0)
    total_frames: int = Field(default=0, ge=0)
    progress: float = Field(default=0.0, ge=0.0, le=1.0)
    elapsed_seconds: float = Field(default=0.0, ge=0.0)
    model_load_seconds: float | None = Field(default=None, ge=0.0)
    render_seconds: float | None = Field(default=None, ge=0.0)
    postprocess_seconds: float | None = Field(default=None, ge=0.0)
    total_seconds: float | None = Field(default=None, ge=0.0)
    peak_vram_bytes: int | None = Field(default=None, ge=0)
    peak_ram_bytes: int | None = Field(default=None, ge=0)
    vram_freed_before_bytes: int | None = Field(default=None, ge=0)
    execution_device: str | None = None
    video_id: str | None = None
    video_url: str | None = None
    output_filename: str | None = None
    sequence: int = 0
    error_code: str | None = None
    created_at: str
    updated_at: str


class VideoStats(WireModel):
    total_videos: int = 0
    total_jobs: int = 0
    completed_jobs: int = 0
    cancelled_jobs: int = 0
    failed_jobs: int = 0
    average_total_seconds: float | None = None
    last_total_seconds: float | None = None
    peak_vram_bytes: int | None = None
    peak_ram_bytes: int | None = None
    last_peak_vram_bytes: int | None = None
    last_peak_ram_bytes: int | None = None
    active_job_id: str | None = None
    queue_depth: int = 0
