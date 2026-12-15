"""Explicit process configuration, separate from user preferences."""

import ipaddress
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


def load_desktop_model_roots(config_file: Path | None = None) -> tuple[Path, ...]:
    """Load user-authorized model_roots from desktop.json safely (no symlinks or traversal)."""
    if config_file is None:
        cfg_base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
        config_file = cfg_base / "omnicore" / "desktop.json"
    try:
        if not config_file.is_file() or config_file.is_symlink():
            return ()
        payload = json.loads(config_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    if not isinstance(payload, dict):
        return ()
    raw_roots = payload.get("model_roots")
    if not isinstance(raw_roots, list):
        return ()
    result: list[Path] = []
    seen: set[Path] = set()
    for item in raw_roots:
        if not isinstance(item, str) or not item.strip():
            continue
        candidate = Path(item.strip()).expanduser()
        if not candidate.is_absolute() or ".." in candidate.parts or candidate.is_symlink():
            continue
        normalized = candidate.absolute()
        if normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return tuple(result)


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _parse_optional_bool(raw: str | None) -> bool | None:
    if raw is None:
        return None
    normalized = raw.strip().lower()
    if not normalized or normalized == "auto":
        return None
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean flag value: {raw!r}")


_VALID_KV_QUANTS = frozenset({"f16", "q8_0", "q4_0", "q4_1", "q5_0", "q5_1", "iq4_nl"})
_VALID_FLASH_ATTN = frozenset({"on", "off", "auto"})
_VALID_ROPE_SCALING = frozenset({"auto", "none", "linear", "yarn"})
_VALID_SPEC_TYPES = frozenset(
    {
        "none",
        "auto",
        "draft-mtp",
        "draft-dflash",
        "draft-dflash2",
        "draft-simple",
        "ngram-simple",
        "ngram-mod",
    }
)
_VALID_VIDEO_RUNNERS = frozenset({"auto", "sd-cli", "ltx", "wan", "generic"})
_VALID_AUDIO_RUNNERS = frozenset(
    {"auto", "piper", "kokoro", "bark", "audiocraft", "musicgen", "generic"}
)
_VALID_AUDIO_EXTERNAL_STYLES = frozenset({"auto", "openai", "generic"})


@dataclass(frozen=True)
class RuntimeConfig:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8000
    allow_remote: bool = False
    api_token: str | None = field(default=None, repr=False)
    allowed_origins: tuple[str, ...] = ()
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost", "::1")
    max_body_bytes: int = 65_536
    llama_server: Path | None = None
    llama_cuda_server: Path | None = None
    llama_chat_template: str | None = None
    model_roots: tuple[Path, ...] = ()
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_enabled: bool = True
    strata_enabled: bool = False
    strata_url: str = "http://127.0.0.1:8081/v1"
    strata_preset: str | None = None
    strata_binary: Path | None = None
    strata_profile: Path | None = None
    strata_port: int = 8082
    llama_server_enabled: bool = False
    llama_server_autostart: bool = False
    llama_server_binary: Path | None = None
    llama_server_model: Path | None = None
    llama_server_host: str = "127.0.0.1"
    llama_server_port: int = 8081
    llama_server_gpu_layers: int = 99
    llama_server_cpu_moe: bool | None = None
    llama_server_n_cpu_moe: int | None = None
    llama_server_context_size: int = 16384
    llama_server_batch_size: int | None = None
    llama_server_ubatch_size: int | None = None
    llama_server_threads: int | None = None
    llama_server_threads_batch: int | None = None
    llama_server_cache_type_k: str = "q4_0"
    llama_server_cache_type_v: str = "q4_0"
    llama_server_kv_offload: bool | None = None
    llama_server_rope_scaling: str | None = None
    llama_server_rope_scale: float | None = None
    llama_server_rope_freq_base: float | None = None
    llama_server_yarn_orig_ctx: int | None = None
    llama_server_flash_attn: str = "on"
    llama_server_parallel: int = 1
    llama_server_no_mmap: bool = True
    llama_server_enable_mmproj: bool | None = None
    llama_server_mmproj: Path | None = None
    llama_server_mmproj_offload: bool | None = None
    llama_server_draft_model: Path | None = None
    llama_server_spec_type: str | None = "auto"
    llama_server_draft_gpu_layers: int | None = None
    llama_server_draft_max_tokens: int | None = None
    hf_token: str | None = field(default=None, repr=False)
    generation_timeout: float = 1800
    sd_cli: Path | None = None
    sd_server: Path | None = None
    image_model_roots: tuple[Path, ...] = ()
    image_idle_unload_seconds: float = 300.0
    image_generation_timeout: float = 600.0
    video_cli: Path | None = None
    video_runner: str = "auto"
    video_model: Path | None = None
    video_vae: Path | None = None
    video_t5xxl: Path | None = None
    video_clip_l: Path | None = None
    video_media_dir: Path | None = None
    ffmpeg_bin: Path | None = None
    video_generation_timeout: float = 1800.0
    video_postprocess_timeout: float = 300.0
    video_idle_unload_seconds: float = 120.0
    video_max_frames: int = 241
    video_max_pixel_frames: int = 64_000_000
    video_external_url: str | None = None
    video_external_api_key: str | None = field(default=None, repr=False)
    video_external_poll_interval: float = 1.0
    audio_cli: Path | None = None
    audio_runner: str = "auto"
    audio_command_template: str | None = None
    audio_model: Path | None = None
    audio_media_dir: Path | None = None
    audio_generation_timeout: float = 600.0
    audio_postprocess_timeout: float = 180.0
    audio_idle_unload_seconds: float = 120.0
    audio_max_duration_seconds: float = 300.0
    audio_external_url: str | None = None
    audio_external_api_key: str | None = field(default=None, repr=False)
    audio_external_api_style: str = "auto"
    audio_external_allow_private: bool = False
    audio_external_poll_interval: float = 0.5

    def __post_init__(self) -> None:
        if not 1 <= self.port <= 65535:
            raise ValueError("Port must be in range 1..65535")
        if self.max_body_bytes < 1024:
            raise ValueError("Request body limit must be at least 1024 bytes")
        if not 1 <= self.generation_timeout <= 86400:
            raise ValueError("Generation timeout must be in range 1..86400 seconds")
        if not 0 <= self.image_idle_unload_seconds <= 3600:
            raise ValueError("Image idle unload timeout must be in range 0..3600 seconds")
        if not 1 <= self.image_generation_timeout <= 3600:
            raise ValueError("Image generation timeout must be in range 1..3600 seconds")
        if self.video_runner not in _VALID_VIDEO_RUNNERS:
            raise ValueError(f"Video runner must be one of {sorted(_VALID_VIDEO_RUNNERS)}")
        if not 1 <= self.video_generation_timeout <= 86400:
            raise ValueError("Video generation timeout must be in range 1..86400 seconds")
        if not 1 <= self.video_postprocess_timeout <= 3600:
            raise ValueError("Video post-processing timeout must be in range 1..3600 seconds")
        if not 0 <= self.video_idle_unload_seconds <= 3600:
            raise ValueError("Video idle unload timeout must be in range 0..3600 seconds")
        if not 1 <= self.video_max_frames <= 1000:
            raise ValueError("Video max frames must be in range 1..1000")
        if not 65_536 <= self.video_max_pixel_frames <= 2_000_000_000:
            raise ValueError("Video max pixel-frames budget must be in range 65536..2000000000")
        if not 0.05 <= self.video_external_poll_interval <= 30.0:
            raise ValueError("Video external poll interval must be in range 0.05..30.0 seconds")
        if self.video_external_url is not None:
            parsed_video_url = urlsplit(self.video_external_url)
            if (
                parsed_video_url.scheme not in {"http", "https"}
                or not parsed_video_url.netloc
                or parsed_video_url.username
                or parsed_video_url.password
                or parsed_video_url.query
                or parsed_video_url.fragment
            ):
                raise ValueError(
                    "Video external URL must be an HTTP(S) URL without embedded credentials"
                )
        if self.audio_runner not in _VALID_AUDIO_RUNNERS:
            raise ValueError(f"Audio runner must be one of {sorted(_VALID_AUDIO_RUNNERS)}")
        if self.audio_external_api_style not in _VALID_AUDIO_EXTERNAL_STYLES:
            raise ValueError(
                f"Audio external API style must be one of {sorted(_VALID_AUDIO_EXTERNAL_STYLES)}"
            )
        if not 1 <= self.audio_generation_timeout <= 86400:
            raise ValueError("Audio generation timeout must be in range 1..86400 seconds")
        if not 1 <= self.audio_postprocess_timeout <= 3600:
            raise ValueError("Audio post-processing timeout must be in range 1..3600 seconds")
        if not 0 <= self.audio_idle_unload_seconds <= 3600:
            raise ValueError("Audio idle unload timeout must be in range 0..3600 seconds")
        if not 0.5 <= self.audio_max_duration_seconds <= 600.0:
            raise ValueError("Audio max duration must be in range 0.5..600.0 seconds")
        if not 0.05 <= self.audio_external_poll_interval <= 30.0:
            raise ValueError("Audio external poll interval must be in range 0.05..30.0 seconds")
        if self.audio_external_url is not None:
            parsed_audio_url = urlsplit(self.audio_external_url)
            if (
                parsed_audio_url.scheme not in {"http", "https"}
                or not parsed_audio_url.netloc
                or parsed_audio_url.username
                or parsed_audio_url.password
                or parsed_audio_url.query
                or parsed_audio_url.fragment
            ):
                raise ValueError(
                    "Audio external URL must be an HTTP(S) URL without embedded credentials"
                )
        if not 1 <= self.strata_port <= 65535:
            raise ValueError("Strata port must be in range 1..65535")
        if not 1 <= self.llama_server_port <= 65535:
            raise ValueError("llama-server port must be in range 1..65535")
        if not 0 <= self.llama_server_gpu_layers <= 999:
            raise ValueError("llama-server GPU layers must be in range 0..999")
        if not 128 <= self.llama_server_context_size <= 1_048_576:
            raise ValueError("llama-server context size must be in range 128..1048576")
        if self.llama_server_cache_type_k not in _VALID_KV_QUANTS:
            raise ValueError(f"llama-server cache_type_k must be one of {sorted(_VALID_KV_QUANTS)}")
        if self.llama_server_cache_type_v not in _VALID_KV_QUANTS:
            raise ValueError(f"llama-server cache_type_v must be one of {sorted(_VALID_KV_QUANTS)}")
        if self.llama_server_flash_attn not in _VALID_FLASH_ATTN:
            raise ValueError(f"llama-server flash_attn must be one of {sorted(_VALID_FLASH_ATTN)}")
        if not 1 <= self.llama_server_parallel <= 64:
            raise ValueError("llama-server parallel slots must be in range 1..64")
        if self.llama_server_n_cpu_moe is not None and not 0 <= self.llama_server_n_cpu_moe <= 512:
            raise ValueError("llama-server n_cpu_moe must be in range 0..512")
        if (
            self.llama_server_batch_size is not None
            and not 64 <= self.llama_server_batch_size <= 8192
        ):
            raise ValueError("llama-server batch_size must be in range 64..8192")
        if (
            self.llama_server_ubatch_size is not None
            and not 32 <= self.llama_server_ubatch_size <= 8192
        ):
            raise ValueError("llama-server ubatch_size must be in range 32..8192")
        if (
            self.llama_server_rope_scaling is not None
            and self.llama_server_rope_scaling not in _VALID_ROPE_SCALING
        ):
            raise ValueError(
                f"llama-server rope_scaling must be one of {sorted(_VALID_ROPE_SCALING)}"
            )
        if (
            self.llama_server_rope_scale is not None
            and not 0.0 < self.llama_server_rope_scale <= 32.0
        ):
            raise ValueError("llama-server rope_scale must be in range (0, 32]")
        if self.llama_server_rope_freq_base is not None and self.llama_server_rope_freq_base <= 0.0:
            raise ValueError("llama-server rope_freq_base must be > 0")
        if (
            self.llama_server_yarn_orig_ctx is not None
            and not 512 <= self.llama_server_yarn_orig_ctx <= 1_048_576
        ):
            raise ValueError("llama-server yarn_orig_ctx must be in range 512..1048576")
        if self.llama_server_threads is not None and not 1 <= self.llama_server_threads <= 256:
            raise ValueError("llama-server threads must be in range 1..256")
        if (
            self.llama_server_threads_batch is not None
            and not 1 <= self.llama_server_threads_batch <= 256
        ):
            raise ValueError("llama-server threads_batch must be in range 1..256")
        if (
            self.llama_server_spec_type is not None
            and self.llama_server_spec_type not in _VALID_SPEC_TYPES
        ):
            raise ValueError(f"llama-server spec_type must be one of {sorted(_VALID_SPEC_TYPES)}")
        if (
            self.llama_server_draft_gpu_layers is not None
            and not 0 <= self.llama_server_draft_gpu_layers <= 999
        ):
            raise ValueError("llama-server draft GPU layers must be in range 0..999")
        if (
            self.llama_server_draft_max_tokens is not None
            and not 1 <= self.llama_server_draft_max_tokens <= 64
        ):
            raise ValueError("llama-server draft max tokens must be in range 1..64")
        if not self.llama_server_host or any(
            char in self.llama_server_host for char in "/*@?# \t\r\n"
        ):
            raise ValueError("llama-server host must be a valid hostname or IP address")
        if not is_loopback(self.llama_server_host) and not self.allow_remote:
            raise ValueError("Non-loopback llama-server binding requires OMNICORE_ALLOW_REMOTE=1")
        if not is_loopback(self.host) and not self.allow_remote:
            raise ValueError("Non-loopback binding requires OMNICORE_ALLOW_REMOTE=1")
        if self.allow_remote and (not self.api_token or len(self.api_token) < 32):
            raise ValueError("Remote access requires OMNICORE_API_TOKEN of at least 32 characters")
        if self.api_token and (not self.api_token.isascii() or not self.api_token.isalnum()):
            raise ValueError("Token must contain only ASCII letters and digits")
        for origin in self.allowed_origins:
            parsed = urlsplit(origin)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.username
                or parsed.password
                or parsed.path
                or parsed.query
                or parsed.fragment
                or "*" in origin
            ):
                raise ValueError("CORS origins must be explicit HTTP(S) origins without paths")
        for host in self.allowed_hosts:
            if not host or any(char in host for char in "/*@?# "):
                raise ValueError("Allowed hosts must be explicit hostnames or IP addresses")

    def to_llama_server_config(self):
        """Build a LlamaServerConfig when a managed llama-server model path is configured."""
        if self.llama_server_model is None:
            return None
        from omnicore.text.llama_server import LlamaServerConfig

        binary = self.llama_server_binary or self.llama_server
        return LlamaServerConfig(
            model_path=str(self.llama_server_model),
            binary_path=str(binary) if binary is not None else None,
            host=self.llama_server_host,
            port=self.llama_server_port,
            gpu_layers=self.llama_server_gpu_layers,
            cpu_moe=self.llama_server_cpu_moe,
            n_cpu_moe=self.llama_server_n_cpu_moe,
            context_size=self.llama_server_context_size,
            batch_size=self.llama_server_batch_size,
            ubatch_size=self.llama_server_ubatch_size,
            threads=self.llama_server_threads,
            threads_batch=self.llama_server_threads_batch,
            cache_type_k=self.llama_server_cache_type_k,
            cache_type_v=self.llama_server_cache_type_v,
            kv_offload=self.llama_server_kv_offload,
            rope_scaling=self.llama_server_rope_scaling,
            rope_scale=self.llama_server_rope_scale,
            rope_freq_base=self.llama_server_rope_freq_base,
            yarn_orig_ctx=self.llama_server_yarn_orig_ctx,
            flash_attn=self.llama_server_flash_attn,
            parallel=self.llama_server_parallel,
            no_mmap=self.llama_server_no_mmap,
            enable_mmproj=self.llama_server_enable_mmproj,
            mmproj_path=str(self.llama_server_mmproj)
            if self.llama_server_mmproj is not None
            else None,
            mmproj_offload=self.llama_server_mmproj_offload,
            draft_model_path=str(self.llama_server_draft_model)
            if self.llama_server_draft_model is not None
            else None,
            spec_type=self.llama_server_spec_type,
            draft_gpu_layers=self.llama_server_draft_gpu_layers,
            draft_max_tokens=self.llama_server_draft_max_tokens,
        )

    @classmethod
    def from_env(cls) -> "RuntimeConfig":
        base = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))
        default_data_dir = base / "omnicore"
        data_dir = Path(os.environ.get("OMNICORE_DATA_DIR", str(default_data_dir)))
        if "OMNICORE_MODEL_ROOTS" in os.environ:
            model_roots = tuple(
                Path(path).expanduser()
                for path in os.environ.get("OMNICORE_MODEL_ROOTS", "").split(os.pathsep)
                if path.strip()
            )
        elif data_dir.absolute() == default_data_dir.absolute():
            model_roots = load_desktop_model_roots()
        else:
            model_roots = ()
        return cls(
            data_dir=data_dir,
            host=os.environ.get("OMNICORE_HOST", "127.0.0.1"),
            port=int(os.environ.get("OMNICORE_PORT", "8000")),
            allow_remote=os.environ.get("OMNICORE_ALLOW_REMOTE") == "1",
            api_token=os.environ.get("OMNICORE_API_TOKEN"),
            allowed_origins=tuple(
                origin.strip()
                for origin in os.environ.get("OMNICORE_ALLOWED_ORIGINS", "").split(",")
                if origin.strip()
            ),
            allowed_hosts=tuple(
                host.strip()
                for host in os.environ.get(
                    "OMNICORE_ALLOWED_HOSTS", "127.0.0.1,localhost,::1"
                ).split(",")
                if host.strip()
            ),
            llama_server=Path(os.environ["OMNICORE_LLAMA_SERVER"])
            if os.environ.get("OMNICORE_LLAMA_SERVER")
            else None,
            llama_cuda_server=Path(os.environ["OMNICORE_LLAMA_CUDA_SERVER"])
            if os.environ.get("OMNICORE_LLAMA_CUDA_SERVER")
            else None,
            llama_chat_template=os.environ.get("OMNICORE_LLAMA_CHAT_TEMPLATE"),
            model_roots=model_roots,
            ollama_url=os.environ.get("OMNICORE_OLLAMA_URL", "http://127.0.0.1:11434"),
            ollama_enabled=os.environ.get("OMNICORE_OLLAMA_ENABLED", "1") != "0",
            strata_enabled=os.environ.get("OMNICORE_STRATA_ENABLED", "0") == "1",
            strata_url=os.environ.get("OMNICORE_STRATA_URL", "http://127.0.0.1:8081/v1"),
            strata_preset=os.environ.get("OMNICORE_STRATA_PRESET") or None,
            strata_binary=Path(os.environ["OMNICORE_STRATA_BINARY"]).expanduser()
            if os.environ.get("OMNICORE_STRATA_BINARY")
            else None,
            strata_profile=Path(os.environ["OMNICORE_STRATA_PROFILE"]).expanduser()
            if os.environ.get("OMNICORE_STRATA_PROFILE")
            else None,
            strata_port=int(os.environ.get("OMNICORE_STRATA_PORT", "8082")),
            llama_server_enabled=os.environ.get("OMNICORE_LLAMA_SERVER_ENABLED", "0") == "1",
            llama_server_autostart=os.environ.get("OMNICORE_LLAMA_SERVER_AUTOSTART", "0") == "1",
            llama_server_binary=Path(os.environ["OMNICORE_LLAMA_SERVER_BINARY"]).expanduser()
            if os.environ.get("OMNICORE_LLAMA_SERVER_BINARY")
            else None,
            llama_server_model=Path(os.environ["OMNICORE_LLAMA_SERVER_MODEL"]).expanduser()
            if os.environ.get("OMNICORE_LLAMA_SERVER_MODEL")
            else None,
            llama_server_host=os.environ.get("OMNICORE_LLAMA_SERVER_HOST", "127.0.0.1"),
            llama_server_port=int(os.environ.get("OMNICORE_LLAMA_SERVER_PORT", "8081")),
            llama_server_gpu_layers=int(os.environ.get("OMNICORE_LLAMA_SERVER_GPU_LAYERS", "99")),
            llama_server_cpu_moe=_parse_optional_bool(
                os.environ.get("OMNICORE_LLAMA_SERVER_CPU_MOE")
            ),
            llama_server_n_cpu_moe=int(os.environ["OMNICORE_LLAMA_SERVER_N_CPU_MOE"])
            if os.environ.get("OMNICORE_LLAMA_SERVER_N_CPU_MOE")
            else None,
            llama_server_context_size=int(
                os.environ.get("OMNICORE_LLAMA_SERVER_CTX_SIZE")
                or os.environ.get("OMNICORE_LLAMA_SERVER_CONTEXT_SIZE")
                or "16384"
            ),
            llama_server_batch_size=int(os.environ["OMNICORE_LLAMA_SERVER_BATCH_SIZE"])
            if os.environ.get("OMNICORE_LLAMA_SERVER_BATCH_SIZE")
            else None,
            llama_server_ubatch_size=int(os.environ["OMNICORE_LLAMA_SERVER_UBATCH_SIZE"])
            if os.environ.get("OMNICORE_LLAMA_SERVER_UBATCH_SIZE")
            else None,
            llama_server_threads=int(os.environ["OMNICORE_LLAMA_SERVER_THREADS"])
            if os.environ.get("OMNICORE_LLAMA_SERVER_THREADS")
            else None,
            llama_server_threads_batch=int(os.environ["OMNICORE_LLAMA_SERVER_THREADS_BATCH"])
            if os.environ.get("OMNICORE_LLAMA_SERVER_THREADS_BATCH")
            else None,
            llama_server_cache_type_k=os.environ.get("OMNICORE_LLAMA_SERVER_CACHE_TYPE_K", "q4_0"),
            llama_server_cache_type_v=os.environ.get("OMNICORE_LLAMA_SERVER_CACHE_TYPE_V", "q4_0"),
            llama_server_kv_offload=_parse_optional_bool(
                os.environ.get("OMNICORE_LLAMA_SERVER_KV_OFFLOAD")
            ),
            llama_server_rope_scaling=(
                os.environ.get("OMNICORE_LLAMA_SERVER_ROPE_SCALING", "").strip().lower() or None
            ),
            llama_server_rope_scale=float(os.environ["OMNICORE_LLAMA_SERVER_ROPE_SCALE"])
            if os.environ.get("OMNICORE_LLAMA_SERVER_ROPE_SCALE")
            else None,
            llama_server_rope_freq_base=float(os.environ["OMNICORE_LLAMA_SERVER_ROPE_FREQ_BASE"])
            if os.environ.get("OMNICORE_LLAMA_SERVER_ROPE_FREQ_BASE")
            else None,
            llama_server_yarn_orig_ctx=int(os.environ["OMNICORE_LLAMA_SERVER_YARN_ORIG_CTX"])
            if os.environ.get("OMNICORE_LLAMA_SERVER_YARN_ORIG_CTX")
            else None,
            llama_server_flash_attn=os.environ.get("OMNICORE_LLAMA_SERVER_FLASH_ATTN", "on"),
            llama_server_parallel=int(os.environ.get("OMNICORE_LLAMA_SERVER_PARALLEL", "1")),
            llama_server_no_mmap=os.environ.get("OMNICORE_LLAMA_SERVER_NO_MMAP", "1") != "0",
            llama_server_enable_mmproj=_parse_optional_bool(
                os.environ.get("OMNICORE_LLAMA_SERVER_ENABLE_MMPROJ")
            ),
            llama_server_mmproj=Path(os.environ["OMNICORE_LLAMA_SERVER_MMPROJ"]).expanduser()
            if os.environ.get("OMNICORE_LLAMA_SERVER_MMPROJ")
            else None,
            llama_server_mmproj_offload=_parse_optional_bool(
                os.environ.get("OMNICORE_LLAMA_SERVER_MMPROJ_OFFLOAD")
            ),
            llama_server_draft_model=Path(
                os.environ["OMNICORE_LLAMA_SERVER_DRAFT_MODEL"]
            ).expanduser()
            if os.environ.get("OMNICORE_LLAMA_SERVER_DRAFT_MODEL")
            else None,
            llama_server_spec_type=(
                os.environ.get("OMNICORE_LLAMA_SERVER_SPEC_TYPE", "auto").strip().lower() or "auto"
            ),
            llama_server_draft_gpu_layers=int(os.environ["OMNICORE_LLAMA_SERVER_DRAFT_GPU_LAYERS"])
            if os.environ.get("OMNICORE_LLAMA_SERVER_DRAFT_GPU_LAYERS")
            else None,
            llama_server_draft_max_tokens=int(os.environ["OMNICORE_LLAMA_SERVER_DRAFT_MAX_TOKENS"])
            if os.environ.get("OMNICORE_LLAMA_SERVER_DRAFT_MAX_TOKENS")
            else None,
            hf_token=os.environ.get("HF_TOKEN"),
            generation_timeout=float(os.environ.get("OMNICORE_GENERATION_TIMEOUT", "1800")),
            max_body_bytes=int(os.environ.get("OMNICORE_MAX_BODY_BYTES", "65536")),
            sd_cli=Path(os.environ["OMNICORE_SD_CLI"])
            if os.environ.get("OMNICORE_SD_CLI")
            else None,
            sd_server=Path(os.environ["OMNICORE_SD_SERVER"])
            if os.environ.get("OMNICORE_SD_SERVER")
            else None,
            image_model_roots=tuple(
                Path(path)
                for path in os.environ.get("OMNICORE_IMAGE_MODEL_ROOTS", "").split(os.pathsep)
                if path
            ),
            image_idle_unload_seconds=float(
                os.environ.get("OMNICORE_IMAGE_IDLE_UNLOAD_SECONDS", "300")
            ),
            image_generation_timeout=float(
                os.environ.get("OMNICORE_IMAGE_GENERATION_TIMEOUT", "600")
            ),
            video_cli=Path(os.environ["OMNICORE_VIDEO_CLI"]).expanduser()
            if os.environ.get("OMNICORE_VIDEO_CLI")
            else None,
            video_runner=os.environ.get("OMNICORE_VIDEO_RUNNER", "auto").strip().lower() or "auto",
            video_model=Path(os.environ["OMNICORE_VIDEO_MODEL"]).expanduser()
            if os.environ.get("OMNICORE_VIDEO_MODEL")
            else None,
            video_vae=Path(os.environ["OMNICORE_VIDEO_VAE"]).expanduser()
            if os.environ.get("OMNICORE_VIDEO_VAE")
            else None,
            video_t5xxl=Path(os.environ["OMNICORE_VIDEO_T5XXL"]).expanduser()
            if os.environ.get("OMNICORE_VIDEO_T5XXL")
            else None,
            video_clip_l=Path(os.environ["OMNICORE_VIDEO_CLIP_L"]).expanduser()
            if os.environ.get("OMNICORE_VIDEO_CLIP_L")
            else None,
            video_media_dir=Path(os.environ["OMNICORE_VIDEO_MEDIA_DIR"]).expanduser()
            if os.environ.get("OMNICORE_VIDEO_MEDIA_DIR")
            else None,
            ffmpeg_bin=Path(os.environ["OMNICORE_FFMPEG_BIN"]).expanduser()
            if os.environ.get("OMNICORE_FFMPEG_BIN")
            else None,
            video_generation_timeout=float(
                os.environ.get("OMNICORE_VIDEO_GENERATION_TIMEOUT", "1800")
            ),
            video_postprocess_timeout=float(
                os.environ.get("OMNICORE_VIDEO_POSTPROCESS_TIMEOUT", "300")
            ),
            video_idle_unload_seconds=float(
                os.environ.get("OMNICORE_VIDEO_IDLE_UNLOAD_SECONDS", "120")
            ),
            video_max_frames=int(os.environ.get("OMNICORE_VIDEO_MAX_FRAMES", "241")),
            video_max_pixel_frames=int(
                os.environ.get("OMNICORE_VIDEO_MAX_PIXEL_FRAMES", "64000000")
            ),
            video_external_url=os.environ.get("OMNICORE_VIDEO_EXTERNAL_URL") or None,
            video_external_api_key=os.environ.get("OMNICORE_VIDEO_EXTERNAL_API_KEY") or None,
            video_external_poll_interval=float(
                os.environ.get("OMNICORE_VIDEO_EXTERNAL_POLL_INTERVAL", "1.0")
            ),
            audio_cli=Path(os.environ["OMNICORE_AUDIO_CLI"]).expanduser()
            if os.environ.get("OMNICORE_AUDIO_CLI")
            else None,
            audio_runner=os.environ.get("OMNICORE_AUDIO_RUNNER", "auto").strip().lower() or "auto",
            audio_command_template=os.environ.get("OMNICORE_AUDIO_COMMAND_TEMPLATE") or None,
            audio_model=Path(os.environ["OMNICORE_AUDIO_MODEL"]).expanduser()
            if os.environ.get("OMNICORE_AUDIO_MODEL")
            else None,
            audio_media_dir=Path(os.environ["OMNICORE_AUDIO_MEDIA_DIR"]).expanduser()
            if os.environ.get("OMNICORE_AUDIO_MEDIA_DIR")
            else None,
            audio_generation_timeout=float(
                os.environ.get("OMNICORE_AUDIO_GENERATION_TIMEOUT", "600")
            ),
            audio_postprocess_timeout=float(
                os.environ.get("OMNICORE_AUDIO_POSTPROCESS_TIMEOUT", "180")
            ),
            audio_idle_unload_seconds=float(
                os.environ.get("OMNICORE_AUDIO_IDLE_UNLOAD_SECONDS", "120")
            ),
            audio_max_duration_seconds=float(
                os.environ.get("OMNICORE_AUDIO_MAX_DURATION_SECONDS", "300")
            ),
            audio_external_url=(
                os.environ.get("OMNICORE_AUDIO_EXTERNAL_URL")
                or os.environ.get("OMNICORE_AUDIO_HTTP_URL")
                or None
            ),
            audio_external_api_key=os.environ.get("OMNICORE_AUDIO_EXTERNAL_API_KEY") or None,
            audio_external_api_style=(
                os.environ.get("OMNICORE_AUDIO_EXTERNAL_API_STYLE", "auto").strip().lower()
                or "auto"
            ),
            audio_external_allow_private=(
                os.environ.get("OMNICORE_AUDIO_EXTERNAL_ALLOW_PRIVATE", "0") == "1"
            ),
            audio_external_poll_interval=float(
                os.environ.get("OMNICORE_AUDIO_EXTERNAL_POLL_INTERVAL", "0.5")
            ),
        )
