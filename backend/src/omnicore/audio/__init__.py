"""Isolated audio generation service (TTS, SFX, Music), backends, and FFmpeg post-processing."""

from omnicore.audio.api import AudioService, audio_routes
from omnicore.audio.backends import (
    AudioArtifact,
    AudioBackend,
    AudioBackendRegistry,
    AudioGenerationContext,
    AudioProgressUpdate,
    ExternalHttpAudioBackend,
    LocalSubprocessAudioBackend,
    validate_command_template,
    validate_external_audio_url,
)
from omnicore.audio.generation import AudioGenerationManager
from omnicore.audio.postprocess import AudioPostProcessor, AudioPostProcessResult
from omnicore.audio.store import AudioStore
from omnicore.audio.types import (
    AUDIO_MIME_TYPES,
    AUDIO_PRESETS,
    AUDIO_TERMINAL,
    AudioBackendStatus,
    AudioCapabilitiesResponse,
    AudioError,
    AudioFormat,
    AudioGenerationRequest,
    AudioJobPhase,
    AudioJobRecord,
    AudioJobState,
    AudioMode,
    AudioParameters,
    AudioPreset,
    AudioRunnerKind,
    AudioStats,
)

__all__ = [
    "AUDIO_MIME_TYPES",
    "AUDIO_PRESETS",
    "AUDIO_TERMINAL",
    "AudioArtifact",
    "AudioBackend",
    "AudioBackendRegistry",
    "AudioBackendStatus",
    "AudioCapabilitiesResponse",
    "AudioError",
    "AudioFormat",
    "AudioGenerationContext",
    "AudioGenerationManager",
    "AudioGenerationRequest",
    "AudioJobPhase",
    "AudioJobRecord",
    "AudioJobState",
    "AudioMode",
    "AudioParameters",
    "AudioPostProcessResult",
    "AudioPostProcessor",
    "AudioPreset",
    "AudioProgressUpdate",
    "AudioRunnerKind",
    "AudioService",
    "AudioStats",
    "AudioStore",
    "ExternalHttpAudioBackend",
    "LocalSubprocessAudioBackend",
    "audio_routes",
    "validate_command_template",
    "validate_external_audio_url",
]
