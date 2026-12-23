"""Typed schemas, hardware/VRAM presets, validation, and errors for audio generation."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, field_validator, model_validator

from omnicore.schemas import BackendInfo, WireModel
from omnicore.text.types import TextError

_WORD_RE = re.compile(r"[a-zA-ZąćęłńóśźżĄĆĘŁŃÓŚŹŻäöüßÄÖÜàâçéèêëîïôùûœÀÂÇÉÈÊËÎÏÔÙÛŒñáíóúÑÁÍÓÚãõÃÕ]+")
_PL_DIACRITICS = set("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")
_DE_DIACRITICS = set("äöüßÄÖÜ")
_FR_DIACRITICS = set("àâçéèêëîïôùûœÀÂÇÉÈÊËÎÏÔÙÛŒ")
_ES_DIACRITICS = set("ñ¿¡Ñ")
_PT_DIACRITICS = set("ãõÃÕ")
_LANG_STOPWORDS: dict[str, frozenset[str]] = {
    "pl": frozenset(
        {
            "jest",
            "nie",
            "się",
            "sie",
            "dla",
            "oraz",
            "przez",
            "czy",
            "jak",
            "który",
            "ktory",
            "bardzo",
            "teraz",
            "dzień",
            "dzien",
            "proszę",
            "prosze",
            "cześć",
            "czesc",
            "witaj",
            "jestem",
            "może",
            "moze",
            "tylko",
            "wszystko",
        }
    ),
    "de": frozenset(
        {"der", "die", "das", "und", "ist", "nicht", "mit", "für", "fur", "ein", "eine", "ich"}
    ),
    "fr": frozenset(
        {"les", "des", "est", "pour", "dans", "avec", "pas", "une", "que", "bonjour", "merci"}
    ),
    "es": frozenset(
        {"los", "las", "una", "por", "para", "con", "que", "del", "pero", "hola", "gracias"}
    ),
    "it": frozenset({"gli", "della", "sono", "per", "che", "con", "non", "una", "ciao", "grazie"}),
    "pt": frozenset({"não", "nao", "para", "com", "uma", "dos", "das", "obrigado", "olá", "ola"}),
}


def detect_text_language(text: str) -> str:
    """Lightweight deterministic language detector with clean 'en' fallback."""
    cleaned = (text or "").strip()
    if not cleaned:
        return "en"
    # Script-based detection first (unambiguous non-Latin scripts)
    kana = sum(1 for ch in cleaned if "\u3040" <= ch <= "\u30ff")
    hangul = sum(1 for ch in cleaned if "\uac00" <= ch <= "\ud7af")
    cjk = sum(1 for ch in cleaned if "\u4e00" <= ch <= "\u9fff")
    cyrillic = sum(1 for ch in cleaned if "\u0400" <= ch <= "\u04ff")
    arabic = sum(1 for ch in cleaned if "\u0600" <= ch <= "\u06ff")
    greek = sum(1 for ch in cleaned if "\u0370" <= ch <= "\u03ff")
    if kana >= 2:
        return "ja"
    if hangul >= 2:
        return "ko"
    if cjk >= 2:
        return "zh"
    if cyrillic >= 3:
        if any(ch in cleaned for ch in "іїєґІЇЄҐ"):
            return "uk"
        return "ru"
    if arabic >= 3:
        return "ar"
    if greek >= 3:
        return "el"

    # Latin script scoring (diacritics + common stopwords)
    words = [w.casefold() for w in _WORD_RE.findall(cleaned)]
    scores: dict[str, int] = {lang: 0 for lang in _LANG_STOPWORDS}
    for ch in cleaned:
        if ch in _PL_DIACRITICS:
            scores["pl"] += 3
        if ch in _DE_DIACRITICS:
            scores["de"] += 2
        if ch in _FR_DIACRITICS:
            scores["fr"] += 2
        if ch in _ES_DIACRITICS:
            scores["es"] += 3
        if ch in _PT_DIACRITICS:
            scores["pt"] += 3
    for w in words:
        for lang, stops in _LANG_STOPWORDS.items():
            if w in stops:
                scores[lang] += 2
    best_lang, best_score = max(scores.items(), key=lambda item: item[1])
    if best_score >= 3:
        return best_lang
    return "en"


AUDIO_TERMINAL = frozenset({"completed", "cancelled", "failed", "interrupted"})

AudioMode = Literal["tts", "sfx", "music"]

AudioFormat = Literal["wav", "mp3", "ogg", "flac"]

AudioJobState = Literal[
    "queued",
    "running",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
]

AudioJobPhase = Literal[
    "queued",
    "switching_vram",
    "loading_model",
    "generating",
    "post_processing",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
]

AudioRunnerKind = Literal[
    "auto",
    "piper",
    "kokoro",
    "bark",
    "audiocraft",
    "musicgen",
    "generic",
]

AudioExternalApiStyle = Literal["auto", "openai", "generic"]

AUDIO_MIME_TYPES: dict[str, str] = {
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "ogg": "audio/ogg",
    "flac": "audio/flac",
}


class AudioError(TextError):
    """Structured audio generation error inheriting TextError for uniform FastAPI handling."""


class AudioPreset(WireModel):
    id: str
    label: str
    mode: AudioMode
    vram_tier: Literal["cpu", "low", "balanced", "8gb_max"]
    output_format: AudioFormat = "wav"
    sample_rate: int = 24000
    channels: int = 1
    duration_seconds: float | None = None
    voice: str | None = None
    speed: float | None = None
    language: str | None = None
    bpm: int | None = None
    style_tags: str = ""
    recommended_device: Literal["auto", "cuda", "cpu"] = "auto"
    recommended_offload_to_cpu: bool = True
    recommended_low_vram: bool = True


# Conservative presets tuned for CPU-only systems and 8 GB VRAM consumer GPUs.
AUDIO_PRESETS: tuple[AudioPreset, ...] = (
    AudioPreset(
        id="tts_fast_cpu",
        label="TTS Fast (CPU · 22 kHz WAV)",
        mode="tts",
        vram_tier="cpu",
        output_format="wav",
        sample_rate=22050,
        channels=1,
        voice="alloy",
        speed=1.0,
        language="en",
        recommended_device="cpu",
        recommended_offload_to_cpu=True,
        recommended_low_vram=True,
    ),
    AudioPreset(
        id="tts_studio_hd",
        label="TTS Studio (24 kHz MP3 · Low VRAM)",
        mode="tts",
        vram_tier="low",
        output_format="mp3",
        sample_rate=24000,
        channels=1,
        voice="nova",
        speed=1.0,
        language="en",
        recommended_device="auto",
        recommended_offload_to_cpu=True,
        recommended_low_vram=True,
    ),
    AudioPreset(
        id="sfx_short_burst",
        label="SFX Quick (3s · 32 kHz WAV · Low VRAM)",
        mode="sfx",
        vram_tier="low",
        output_format="wav",
        sample_rate=32000,
        channels=1,
        duration_seconds=3.0,
        recommended_device="auto",
        recommended_offload_to_cpu=True,
        recommended_low_vram=True,
    ),
    AudioPreset(
        id="sfx_8gb_balanced",
        label="SFX Stereo (8s · 44.1 kHz WAV · 8 GB Safe)",
        mode="sfx",
        vram_tier="balanced",
        output_format="wav",
        sample_rate=44100,
        channels=2,
        duration_seconds=8.0,
        recommended_device="auto",
        recommended_offload_to_cpu=True,
        recommended_low_vram=True,
    ),
    AudioPreset(
        id="music_8gb_ambient",
        label="Music / Ambient (12s · 32 kHz Stereo · 8 GB Offload)",
        mode="music",
        vram_tier="8gb_max",
        output_format="mp3",
        sample_rate=32000,
        channels=2,
        duration_seconds=12.0,
        bpm=96,
        style_tags="ambient, cinematic, warm synth",
        recommended_device="auto",
        recommended_offload_to_cpu=True,
        recommended_low_vram=True,
    ),
    AudioPreset(
        id="music_cpu_offload",
        label="Music Draft (8s · 32 kHz FLAC · CPU Offload)",
        mode="music",
        vram_tier="cpu",
        output_format="flac",
        sample_rate=32000,
        channels=2,
        duration_seconds=8.0,
        bpm=110,
        style_tags="lo-fi, instrumental",
        recommended_device="cpu",
        recommended_offload_to_cpu=True,
        recommended_low_vram=True,
    ),
    AudioPreset(
        id="minimax_music_3",
        label="MiniMax Music 3.0 (15s · 44.1 kHz Stereo · 8 GB Staged NF4)",
        mode="music",
        vram_tier="8gb_max",
        output_format="wav",
        sample_rate=44100,
        channels=2,
        duration_seconds=15.0,
        bpm=96,
        style_tags="acoustic pop, warm vocals, fingerpicked guitar, piano",
        recommended_device="cuda",
        recommended_offload_to_cpu=True,
        recommended_low_vram=True,
    ),
    AudioPreset(
        id="yue2_music",
        label="YuE2-3B (30s · 48 kHz Stereo · 8 GB Staged FP8)",
        mode="music",
        vram_tier="8gb_max",
        output_format="wav",
        sample_rate=48000,
        channels=2,
        duration_seconds=30.0,
        bpm=100,
        style_tags="indie pop, warm vocals, electric guitar, atmospheric synth, steady drums",
        recommended_device="cuda",
        recommended_offload_to_cpu=True,
        recommended_low_vram=True,
    ),
)

AUDIO_PRESET_MAP: dict[str, AudioPreset] = {preset.id: preset for preset in AUDIO_PRESETS}


class AudioParameters(WireModel):
    mode: AudioMode = "tts"
    prompt: str = Field(default="", max_length=4000)
    text: str | None = Field(default=None, max_length=4000)
    negative_prompt: str = Field(default="", max_length=2000)
    voice: str = Field(
        default="alloy",
        min_length=1,
        max_length=128,
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:@-]{0,127}$",
    )
    speed: float = Field(default=1.0, ge=0.25, le=4.0)
    language: str = Field(
        default="auto",
        min_length=2,
        max_length=32,
        pattern=r"^[a-zA-Z0-9_-]+$",
    )
    pitch: float = Field(default=0.0, ge=-12.0, le=12.0)
    duration_seconds: float = Field(default=5.0, ge=0.5, le=300.0)
    bpm: int | None = Field(default=None, ge=30, le=260)
    style: str = Field(default="", max_length=2000)
    style_tags: str = Field(default="", max_length=2000)
    guidance_scale: float = Field(default=3.5, ge=1.0, le=20.0)
    seed: int = Field(default=-1, ge=-1, le=2**31 - 1)
    output_format: AudioFormat = "wav"
    sample_rate: int | None = Field(default=None, ge=8000, le=96000)
    channels: int | None = Field(default=None, ge=1, le=2)
    normalize_audio: bool = True
    device: Literal["auto", "cuda", "cpu"] = "auto"
    offload_to_cpu: bool = True
    low_vram: bool = True
    max_vram_gb: float = Field(default=8.0, ge=1.0, le=128.0)

    @field_validator("voice")
    @classmethod
    def voice_no_traversal(cls, value: str) -> str:
        if ".." in value or "/" in value or "\\" in value:
            raise ValueError("Voice identifier must not contain path separators or traversal")
        return value

    @field_validator("negative_prompt", "style", "style_tags")
    @classmethod
    def strip_optional_text(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def resolve_prompt_and_text(self) -> AudioParameters:
        resolved = (self.prompt or self.text or "").strip()
        if not resolved:
            raise ValueError("Prompt or text must not be empty")
        self.prompt = resolved
        if self.text is not None:
            self.text = resolved
        # Keep `style` and legacy `style_tags` cleanly synchronized.
        if self.style and not self.style_tags:
            self.style_tags = self.style
        elif self.style_tags and not self.style:
            self.style = self.style_tags
        elif self.style and self.style_tags and self.style != self.style_tags:
            if self.style_tags.casefold() not in self.style.casefold():
                combined = f"{self.style}, {self.style_tags}"[:2000]
                self.style = combined
                self.style_tags = combined
        # Automatically detect language from input text when set to "auto".
        if self.language.lower() == "auto":
            self.language = detect_text_language(resolved)
        return self


class AudioGenerationRequest(AudioParameters):
    backend_id: str | None = Field(
        default=None, min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._-]+$"
    )
    model_id: str | None = Field(default=None, min_length=1, max_length=256)
    runner: AudioRunnerKind | None = None
    preset_id: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9._-]+$"
    )


class AudioBackendStatus(WireModel):
    modes_source: Literal["runner", "configuration", "health", "protocol"] | None = None
    id: str
    kind: Literal["local", "external"]
    uses_local_gpu: bool
    available: bool
    supported_modes: list[AudioMode] = Field(default_factory=lambda: ["tts", "sfx", "music"])
    version: str | None = None
    runner: str | None = None
    executable: str | None = None
    endpoint: str | None = None
    api_style: str | None = None
    cuda_supported: bool = False
    default_model: str | None = None
    active_device: str | None = None
    memory_mode: str | None = None
    gpu_name: str | None = None
    vram_free_gb: float | None = None
    process_rss_gb: float | None = None
    system_ram_used_pct: float | None = None
    weights_cached: bool | None = None
    error_code: str | None = None
    error_detail: str | None = None
    info: BackendInfo


class AudioExternalConfigUpdate(WireModel):
    external_url: str | None = Field(default=None, max_length=2048)
    api_style: AudioExternalApiStyle = "auto"
    allow_private_network: bool = False
    reset_to_env: bool = False


class AudioExternalConfigResponse(WireModel):
    external_url: str | None = None
    api_style: AudioExternalApiStyle = "auto"
    allow_private_network: bool = False
    source: Literal["saved", "env", "none"] = "none"
    env_external_url: str | None = None
    status: AudioBackendStatus | None = None


class AudioCapabilitiesResponse(WireModel):
    default_backend: str | None = None
    modes: list[AudioMode] = Field(default_factory=lambda: ["tts", "sfx", "music"])
    formats: list[AudioFormat] = Field(default_factory=lambda: ["wav", "mp3", "ogg", "flac"])
    ffmpeg_available: bool = False
    ffmpeg_path: str | None = None
    media_dir: str
    max_duration_seconds: float = 300.0
    backends: list[AudioBackendStatus] = Field(default_factory=list)
    presets: list[AudioPreset] = Field(default_factory=lambda: list(AUDIO_PRESETS))


class AudioJobRecord(WireModel):
    id: str
    mode: AudioMode
    backend_id: str
    backend_kind: Literal["local", "external"]
    model_name: str | None = None
    state: AudioJobState = "queued"
    phase: AudioJobPhase = "queued"
    phase_detail: str | None = None
    parameters: AudioParameters
    resolved_seed: int | None = None
    progress: float = Field(default=0.0, ge=0.0, le=1.0)
    elapsed_seconds: float = Field(default=0.0, ge=0.0)
    generation_seconds: float | None = Field(default=None, ge=0.0)
    postprocess_seconds: float | None = Field(default=None, ge=0.0)
    total_seconds: float | None = Field(default=None, ge=0.0)
    peak_vram_bytes: int | None = Field(default=None, ge=0)
    peak_ram_bytes: int | None = Field(default=None, ge=0)
    vram_freed_before_bytes: int | None = Field(default=None, ge=0)
    execution_device: str | None = None
    output_filename: str | None = None
    output_format: AudioFormat | None = None
    mime_type: str | None = None
    audio_url: str | None = None
    file_size_bytes: int = Field(default=0, ge=0)
    duration_seconds: float | None = Field(default=None, ge=0.0)
    sample_rate: int | None = Field(default=None, ge=1)
    channels: int | None = Field(default=None, ge=1)
    postprocess_fallback: bool = False
    sequence: int = 0
    error_code: str | None = None
    error_detail: str | None = None
    created_at: str
    updated_at: str


class AudioStats(WireModel):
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
