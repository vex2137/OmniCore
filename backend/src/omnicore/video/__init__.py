"""Isolated video generation service, swappable backends, and FFmpeg post-processing."""

from omnicore.video.api import VideoService, video_routes
from omnicore.video.backends import (
    ExternalHttpVideoBackend,
    LocalSubprocessVideoBackend,
    VideoArtifact,
    VideoBackend,
    VideoBackendRegistry,
    VideoGenerationContext,
    VideoProgressUpdate,
)
from omnicore.video.generation import VideoGenerationManager
from omnicore.video.postprocess import FfmpegPostProcessor, PostProcessResult
from omnicore.video.store import VideoStore
from omnicore.video.types import (
    VIDEO_PRESETS,
    VIDEO_TERMINAL,
    VideoError,
    VideoGenerationRecord,
    VideoGenerationRequest,
    VideoParameters,
    VideoPreset,
    VideoRecord,
    VideoStats,
)

__all__ = [
    "ExternalHttpVideoBackend",
    "FfmpegPostProcessor",
    "LocalSubprocessVideoBackend",
    "PostProcessResult",
    "VIDEO_PRESETS",
    "VIDEO_TERMINAL",
    "VideoArtifact",
    "VideoBackend",
    "VideoBackendRegistry",
    "VideoError",
    "VideoGenerationContext",
    "VideoGenerationManager",
    "VideoGenerationRecord",
    "VideoGenerationRequest",
    "VideoParameters",
    "VideoPreset",
    "VideoProgressUpdate",
    "VideoRecord",
    "VideoService",
    "VideoStats",
    "VideoStore",
    "video_routes",
]
