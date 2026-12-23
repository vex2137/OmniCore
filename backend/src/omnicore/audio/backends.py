"""Swappable audio generation backends: local subprocess runners and external HTTP APIs."""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import logging
import os
import re
import shlex
import shutil
import signal
import string
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import quote, urljoin, urlsplit

import httpx

from omnicore.audio.postprocess import detect_audio_format
from omnicore.audio.types import (
    AUDIO_MIME_TYPES,
    AudioBackendStatus,
    AudioError,
    AudioExternalApiStyle,
    AudioFormat,
    AudioJobPhase,
    AudioMode,
    AudioParameters,
    AudioRunnerKind,
)
from omnicore.schemas import BackendInfo, Capability, ResourceUsage
from omnicore.security import is_blocked_external_ip, validate_external_http_url
from omnicore.text import nvidia
from omnicore.text.files import FilePolicy
from omnicore.text.native import native_environment
from omnicore.text.offload import is_cuda_oom_log
from omnicore.text.types import TextError
from omnicore.video.backends import _proc_tree_pids, sample_process_tree_ram_bytes

logger = logging.getLogger(__name__)

_PCT_RE = re.compile(r"(?<!\d)(\d{1,3}(?:\.\d+)?)\s*%")
_STEP_RE = re.compile(r"(?:\|\s*|steps?\s*[:=]?\s*)(\d+)\s*/\s*(\d+)", re.IGNORECASE)
_BAR_FRAC_RE = re.compile(r"\b(\d+)\s*/\s*(\d+)\s*(?:-|\[|\(|it/s|s/it)", re.IGNORECASE)
_VERSION_RE = re.compile(r"(?:version|commit)\s*[:=]?\s*([A-Za-z0-9._-]+)", re.IGNORECASE)
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

_AUDIO_EXTENSIONS = frozenset({".wav", ".wave", ".mp3", ".ogg", ".oga", ".opus", ".flac"})
_MAX_EXTERNAL_AUDIO_BYTES = 128 * 1024 * 1024
_SHELL_FORBIDDEN_TOKENS = (";", "|", "&", "`", "$(", ">", "<", "\n", "\r", "\x00")
_ALLOWED_TEMPLATE_FIELDS = frozenset(
    {
        "mode",
        "prompt",
        "text",
        "negative_prompt",
        "voice",
        "speed",
        "language",
        "pitch",
        "duration",
        "bpm",
        "style",
        "guidance_scale",
        "seed",
        "format",
        "sample_rate",
        "channels",
        "model",
        "device",
        "output",
        "output_dir",
    }
)
_MIME_TO_FORMAT: dict[str, AudioFormat] = {
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/ogg": "ogg",
    "application/ogg": "ogg",
    "audio/opus": "ogg",
    "audio/flac": "flac",
    "audio/x-flac": "flac",
}


@dataclass(frozen=True)
class AudioProgressUpdate:
    phase: AudioJobPhase
    progress: float | None = None
    phase_detail: str | None = None
    peak_vram_bytes: int | None = None
    peak_ram_bytes: int | None = None


@dataclass(frozen=True)
class AudioGenerationContext:
    job_id: str
    parameters: AudioParameters
    resolved_seed: int
    model_id: str | None = None
    runner: AudioRunnerKind | None = None


@dataclass
class AudioArtifact:
    audio_path: Path
    source_format: AudioFormat | None = None
    device: str = "cpu"
    model_name: str | None = None
    generation_seconds: float = 0.0
    peak_vram_bytes: int | None = None
    peak_ram_bytes: int | None = None
    provider_job_id: str | None = None


AudioProgressCallback = Callable[[AudioProgressUpdate], Awaitable[None]]


class AudioBackend(Protocol):
    id: str
    kind: Literal["local", "external"]
    uses_local_gpu: bool
    supported_modes: tuple[AudioMode, ...]
    loaded_model: str | None

    async def probe(self) -> AudioBackendStatus: ...

    async def generate(
        self,
        ctx: AudioGenerationContext,
        work_dir: Path,
        *,
        on_progress: AudioProgressCallback | None = None,
    ) -> AudioArtifact: ...

    async def cancel(self, job_id: str) -> None: ...

    async def unload(self) -> list[int]: ...

    async def stop(self) -> None: ...


def _is_blocked_ip(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_private_network: bool,
) -> bool:
    return is_blocked_external_ip(address, allow_private_network=allow_private_network)


def validate_external_audio_url(
    raw_url: str,
    *,
    allow_private_network: bool = False,
    resolve_dns: bool = False,
) -> str:
    """Validate an external audio endpoint URL and block SSRF targets (metadata/link-local/etc.)."""
    cleaned, err_kind, status = validate_external_http_url(
        raw_url,
        allow_private_network=allow_private_network,
        resolve_dns=resolve_dns,
    )
    if err_kind == "dns":
        raise AudioError("audio_engine_unavailable", status)
    if err_kind is not None or cleaned is None:
        raise AudioError("audio_invalid_endpoint", status)
    return cleaned


def validate_command_template(template: str) -> list[str]:
    """Parse and strictly validate a custom local audio command template without shell expansion."""
    if not template or not template.strip():
        raise AudioError("audio_generation_failed", 422)
    for bad in _SHELL_FORBIDDEN_TOKENS:
        if bad in template:
            raise AudioError("audio_generation_failed", 422)
    try:
        tokens = shlex.split(template)
    except ValueError:
        raise AudioError("audio_generation_failed", 422) from None
    if not tokens:
        raise AudioError("audio_generation_failed", 422)

    formatter = string.Formatter()
    for token in tokens:
        for _, field_name, format_spec, conversion in formatter.parse(token):
            if field_name is None:
                continue
            if conversion or format_spec:
                raise AudioError("audio_generation_failed", 422)
            if field_name not in _ALLOWED_TEMPLATE_FIELDS:
                raise AudioError("audio_generation_failed", 422)
    return tokens


def audio_engine_candidates(configured_cli: Path | None = None) -> list[Path]:
    """Bounded discovery of local audio/TTS/music CLI executables."""
    home = Path.home()
    data = Path(os.environ.get("XDG_DATA_HOME", str(home / ".local/share")))
    raw: list[Path | str | None] = [
        configured_cli,
        data / "omnicore/engines/audio/piper",
        data / "omnicore/engines/audio/kokoro-tts",
        data / "omnicore/engines/audio/audiocraft-cli",
        data / "omnicore/engines/audio/musicgen",
        data / "omnicore/engines/audio/bark-cli",
        shutil.which("piper"),
        shutil.which("kokoro-tts"),
        shutil.which("audiocraft-cli"),
        shutil.which("musicgen"),
        shutil.which("bark-cli"),
    ]
    seen: set[Path] = set()
    candidates: list[Path] = []
    for item in raw:
        if not item:
            continue
        path = Path(item).expanduser().absolute()
        if path in seen:
            continue
        seen.add(path)
        if path.is_file() and os.access(path, os.X_OK):
            candidates.append(path)
    return candidates


_NON_AUDIO_GUI_HELP_MARKERS = (
    "--help-gtk",
    "--help-gapplication",
    "--gtk-module",
    "libratbag",
    "gaming mice",
)
_PIPER_TTS_HELP_MARKERS = (
    "--output_file",
    "--output-file",
    "--length_scale",
    "--length-scale",
    "--noise_scale",
    "--noise-scale",
    "--model",
    "--speaker",
    "piper-tts",
    "rhasspy",
)


def is_valid_audio_cli_help(
    executable: Path,
    help_text: str,
    *,
    explicit: bool = False,
) -> bool:
    """Reject unrelated system tools that share a binary name (e.g. Arch/CachyOS GTK `piper`)."""
    lower = help_text.casefold()
    if any(marker in lower for marker in _NON_AUDIO_GUI_HELP_MARKERS):
        return False
    name = executable.name.casefold()
    if not explicit and name in {"piper", "piper.exe"}:
        return any(marker in lower for marker in _PIPER_TTS_HELP_MARKERS)
    return True


def detect_audio_runner(executable: Path, help_text: str = "") -> AudioRunnerKind:
    name = executable.name.casefold()
    lower = help_text.casefold()
    if "piper" in name or "--output_file" in lower or "--length_scale" in lower:
        return "piper"
    if "kokoro" in name or "kokoro" in lower:
        return "kokoro"
    if "bark" in name or "bark" in lower:
        return "bark"
    if "musicgen" in name or "musicgen" in lower:
        return "musicgen"
    if "audiocraft" in name or "audiocraft" in lower or "audiogen" in lower:
        return "audiocraft"
    return "generic"


def parse_audio_progress(line: str) -> float | None:
    """Extract normalized progress fraction [0.0, 1.0] from CLI stdout/stderr lines."""
    clean = _ANSI_ESCAPE_RE.sub("", line).strip()
    if not clean:
        return None
    step_match = _STEP_RE.search(clean) or _BAR_FRAC_RE.search(clean)
    if step_match:
        cur, tot = int(step_match.group(1)), int(step_match.group(2))
        if tot > 0 and 0 <= cur <= tot:
            return cur / tot
    pct_match = _PCT_RE.search(clean)
    if pct_match:
        val = float(pct_match.group(1))
        if 0.0 <= val <= 100.0:
            return val / 100.0
    return None


def collect_work_dir_audio(work_dir: Path, preferred: Path | None = None) -> Path | None:
    """Safely locate the generated audio artifact strictly inside work_dir (no symlinks)."""
    if work_dir.is_symlink() or not work_dir.is_dir():
        return None
    root = work_dir.resolve()
    if preferred is not None and not preferred.is_symlink() and preferred.is_file():
        resolved_pref = preferred.resolve()
        if resolved_pref.is_relative_to(root) and resolved_pref.stat().st_size > 0:
            return resolved_pref
    found: list[Path] = []
    with suppress(OSError):
        for entry in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
            if entry.is_symlink() or not entry.is_file():
                continue
            resolved = entry.resolve()
            if not resolved.is_relative_to(root):
                continue
            if resolved.stat().st_size <= 0:
                continue
            if resolved.suffix.lower() in _AUDIO_EXTENSIONS:
                found.append(resolved)
    if not found:
        return None
    return max(found, key=lambda p: p.stat().st_mtime_ns)


def _modes_for_runner(runner: AudioRunnerKind) -> tuple[AudioMode, ...]:
    if runner in {"piper", "kokoro", "bark"}:
        return ("tts",)
    if runner == "musicgen":
        return ("music", "sfx")
    if runner == "audiocraft":
        return ("sfx", "music")
    return ("tts", "sfx", "music")


def _capabilities_for_modes(modes: tuple[AudioMode, ...]) -> list[Capability]:
    caps: list[Capability] = []
    if "tts" in modes:
        caps.append(Capability.TEXT_TO_SPEECH)
    if "sfx" in modes:
        caps.append(Capability.TEXT_TO_AUDIO)
    if "music" in modes:
        caps.append(Capability.TEXT_TO_MUSIC)
    return caps


class LocalSubprocessAudioBackend:
    """Local audio runner supporting Piper, Kokoro, Bark, AudioCraft, MusicGen, or templates."""

    kind: Literal["local", "external"] = "local"
    keeps_model_warm: bool = False

    def __init__(
        self,
        configured_cli: Path | None = None,
        *,
        backend_id: str = "local-subprocess",
        runner: AudioRunnerKind = "auto",
        command_template: str | None = None,
        default_model: Path | None = None,
        model_policy: FilePolicy | None = None,
        request_timeout: float = 600.0,
    ):
        self.id = backend_id
        self.configured_cli = configured_cli.expanduser().absolute() if configured_cli else None
        self.runner: AudioRunnerKind = runner
        self.command_template = command_template.strip() if command_template else None
        self.default_model = default_model.expanduser().absolute() if default_model else None
        self.model_policy = model_policy
        self.request_timeout = request_timeout
        self.loaded_model: str | None = None
        self.uses_local_gpu: bool = runner != "piper"
        self.supported_modes: tuple[AudioMode, ...] = (
            ("tts", "sfx", "music") if runner == "auto" else _modes_for_runner(runner)
        )
        self._active_processes: dict[str, asyncio.subprocess.Process] = {}

    def _guarded_command(self, executable: Path, *arguments: str) -> list[str]:
        bootstrap = (
            [sys.executable, "--engine-guard"]
            if getattr(sys, "frozen", False)
            else [sys.executable, "-m", "omnicore.text.process_guard"]
        )
        return [*bootstrap, str(os.getpid()), str(executable), *arguments]

    def _resolve_template_executable(self) -> tuple[Path, list[str]] | None:
        if not self.command_template:
            return None
        tokens = validate_command_template(self.command_template)
        raw_exe = tokens[0]
        candidate = Path(raw_exe).expanduser()
        if candidate.is_absolute():
            exe = candidate
        else:
            found = shutil.which(raw_exe)
            if not found:
                return None
            exe = Path(found).absolute()
        if not exe.is_file() or not os.access(exe, os.X_OK):
            return None
        return exe, tokens[1:]

    def _resolve_executable(self) -> Path | None:
        if self.command_template:
            resolved = self._resolve_template_executable()
            return resolved[0] if resolved else None
        if self.configured_cli is not None:
            return (
                self.configured_cli
                if self.configured_cli.is_file() and os.access(self.configured_cli, os.X_OK)
                else None
            )
        candidates = audio_engine_candidates(None)
        return candidates[0] if candidates else None

    async def _run_help(self, executable: Path) -> str:
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *self._guarded_command(executable, "--help"),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=native_environment(),
                start_new_session=True,
            )
            async with asyncio.timeout(5.0):
                stdout, _ = await proc.communicate()
            return (stdout or b"").decode("utf-8", errors="replace")[:65536]
        except Exception:
            if proc is not None and proc.returncode is None:
                await self._terminate_process(proc)
            return ""
        finally:
            if proc is not None and proc.returncode is None:
                await self._terminate_process(proc)

    async def probe(self) -> AudioBackendStatus:
        exe: Path | None = None
        help_text = ""
        error_detail: str | None = None
        if self.command_template:
            try:
                resolved = self._resolve_template_executable()
                exe = resolved[0] if resolved else None
            except AudioError as exc:
                exe = None
                error_detail = exc.detail
            if exe is not None:
                help_text = await self._run_help(exe)
        elif self.configured_cli is not None:
            candidate = self._resolve_executable()
            if candidate is not None:
                candidate_help = await self._run_help(candidate)
                if is_valid_audio_cli_help(candidate, candidate_help, explicit=True):
                    exe = candidate
                    help_text = candidate_help
                else:
                    error_detail = (
                        f"Executable {candidate} appears to be a GUI utility, not an audio CLI"
                    )
        else:
            for candidate in audio_engine_candidates(None):
                candidate_help = await self._run_help(candidate)
                if is_valid_audio_cli_help(candidate, candidate_help, explicit=False):
                    exe = candidate
                    help_text = candidate_help
                    break
                logger.info(
                    "Ignoring non-audio executable %s during audio CLI discovery",
                    candidate,
                )

        if exe is None:
            info = BackendInfo(id=self.id, available=False, capabilities=[])
            return AudioBackendStatus(
                id=self.id,
                kind=self.kind,
                uses_local_gpu=self.uses_local_gpu,
                available=False,
                supported_modes=list(self.supported_modes),
                runner=self.runner,
                default_model=str(self.default_model) if self.default_model else None,
                error_code="audio_engine_unavailable",
                error_detail=error_detail,
                info=info,
            )

        detected_runner = (
            detect_audio_runner(exe, help_text) if self.runner == "auto" else self.runner
        )
        modes: tuple[AudioMode, ...] = (
            ("tts", "sfx", "music") if self.command_template else _modes_for_runner(detected_runner)
        )
        self.detected_runner = detected_runner
        self.supported_modes = modes
        self.uses_local_gpu = detected_runner != "piper"

        version_match = _VERSION_RE.search(help_text)
        version = version_match.group(1) if version_match else None
        cuda_supported = self.uses_local_gpu and bool(await nvidia.devices())
        info = BackendInfo(
            id=self.id,
            version=version,
            available=True,
            capabilities=_capabilities_for_modes(modes),
            resources=ResourceUsage(),
        )
        return AudioBackendStatus(
            id=self.id,
            kind=self.kind,
            uses_local_gpu=self.uses_local_gpu,
            available=True,
            supported_modes=list(modes),
            modes_source="configuration"
            if self.command_template or self.runner != "auto"
            else "runner",
            version=version,
            runner=detected_runner,
            executable=str(exe),
            cuda_supported=cuda_supported,
            default_model=str(self.default_model) if self.default_model else None,
            info=info,
        )

    def _validate_model_path(self, raw_model: str | None) -> str | None:
        if raw_model is None:
            return str(self.default_model) if self.default_model else None
        candidate = raw_model.strip()
        if not candidate:
            return str(self.default_model) if self.default_model else None
        if "/" in candidate or "\\" in candidate or candidate.startswith("."):
            path = Path(candidate).expanduser()
            if path.is_symlink() or ".." in path.parts:
                raise AudioError("invalid_path", 403)
            if self.model_policy is not None:
                try:
                    with self.model_policy.open(path):
                        pass
                except TextError as exc:
                    raise AudioError(exc.code, exc.status) from None
            elif not path.is_file():
                raise AudioError("invalid_path", 403)
            return str(path.resolve())
        if not re.fullmatch(r"[a-zA-Z0-9._:/-]+", candidate):
            raise AudioError("validation_error", 422)
        return candidate

    def build_cli_args(
        self,
        executable: Path,
        ctx: AudioGenerationContext,
        work_dir: Path,
        *,
        runner: AudioRunnerKind,
        model_arg: str | None,
    ) -> tuple[list[str], Path, bytes | None]:
        """Build safe argv (no shell), target output path, and optional stdin bytes."""
        params = ctx.parameters
        target_ext = (
            "wav"
            if runner in {"piper", "kokoro", "bark", "audiocraft", "musicgen"}
            else params.output_format
        )
        output_path = work_dir / f"output.{target_ext}"

        if self.command_template:
            _, arg_templates = self._resolve_template_executable() or (executable, [])
            values: dict[str, str] = {
                "mode": params.mode,
                "prompt": params.prompt,
                "text": params.prompt,
                "negative_prompt": params.negative_prompt,
                "voice": params.voice,
                "speed": f"{params.speed:.3f}",
                "language": params.language,
                "pitch": f"{params.pitch:.2f}",
                "duration": f"{params.duration_seconds:.3f}",
                "bpm": str(params.bpm or ""),
                "style": params.style_tags,
                "guidance_scale": f"{params.guidance_scale:.2f}",
                "seed": str(ctx.resolved_seed),
                "format": params.output_format,
                "sample_rate": str(params.sample_rate or 24000),
                "channels": str(params.channels or 1),
                "model": model_arg or "",
                "device": params.device,
                "output": str(output_path),
                "output_dir": str(work_dir),
            }
            args = [token.format(**values) for token in arg_templates]
            return args, output_path, None

        if runner == "piper":
            args = ["--output_file", str(output_path)]
            if model_arg:
                args.extend(["--model", model_arg])
            length_scale = round(1.0 / max(0.25, params.speed), 3)
            args.extend(["--length_scale", str(length_scale)])
            if params.voice.isdigit():
                args.extend(["--speaker", params.voice])
            return args, output_path, (params.prompt + "\n").encode("utf-8")

        if runner == "kokoro":
            args = [
                "--text",
                params.prompt,
                "--voice",
                params.voice,
                "--speed",
                f"{params.speed:.3f}",
                "--lang",
                params.language,
                "--output",
                str(output_path),
            ]
            if model_arg:
                args.extend(["--model", model_arg])
            if params.device == "cpu":
                args.extend(["--device", "cpu"])
            return args, output_path, None

        if runner == "bark":
            args = [
                "--prompt",
                params.prompt,
                "--voice",
                params.voice,
                "--seed",
                str(ctx.resolved_seed),
                "--output",
                str(output_path),
            ]
            if params.low_vram or params.offload_to_cpu:
                args.append("--small-models")
            if params.device != "auto":
                args.extend(["--device", params.device])
            return args, output_path, None

        if runner in {"audiocraft", "musicgen"}:
            prompt_text = params.prompt
            if params.style_tags:
                prompt_text = f"{prompt_text} ({params.style_tags})"
            if params.bpm is not None:
                prompt_text = f"{prompt_text}, {params.bpm} BPM"
            args = [
                "--mode",
                params.mode,
                "--prompt",
                prompt_text,
                "--duration",
                f"{params.duration_seconds:.3f}",
                "--seed",
                str(ctx.resolved_seed),
                "--guidance-scale",
                f"{params.guidance_scale:.2f}",
                "--output",
                str(output_path),
            ]
            if params.negative_prompt:
                args.extend(["--negative-prompt", params.negative_prompt])
            if model_arg:
                args.extend(["--model", model_arg])
            if params.device != "auto":
                args.extend(["--device", params.device])
            if params.offload_to_cpu:
                args.append("--offload-to-cpu")
            return args, output_path, None

        # Generic runner CLI convention.
        args = [
            "--mode",
            params.mode,
            "--prompt",
            params.prompt,
            "--output",
            str(output_path),
            "--format",
            target_ext,
            "--seed",
            str(ctx.resolved_seed),
            "--device",
            params.device,
        ]
        if params.mode == "tts":
            args.extend(
                [
                    "--voice",
                    params.voice,
                    "--speed",
                    f"{params.speed:.3f}",
                    "--language",
                    params.language,
                    "--pitch",
                    f"{params.pitch:.2f}",
                ]
            )
        else:
            args.extend(
                [
                    "--duration",
                    f"{params.duration_seconds:.3f}",
                    "--guidance-scale",
                    f"{params.guidance_scale:.2f}",
                ]
            )
            if params.negative_prompt:
                args.extend(["--negative-prompt", params.negative_prompt])
            if params.bpm is not None:
                args.extend(["--bpm", str(params.bpm)])
            if params.style_tags:
                args.extend(["--style-tags", params.style_tags])
        if model_arg:
            args.extend(["--model", model_arg])
        if params.offload_to_cpu:
            args.append("--offload-to-cpu")
        if params.low_vram:
            args.append("--low-vram")
        return args, output_path, None

    @staticmethod
    async def _terminate_process(process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        with suppress(ProcessLookupError, OSError):
            os.killpg(process.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(process.wait(), timeout=3.0)
        except TimeoutError:
            with suppress(ProcessLookupError, OSError):
                os.killpg(process.pid, signal.SIGKILL)
            with suppress(Exception):
                await asyncio.wait_for(process.wait(), timeout=2.0)

    async def generate(
        self,
        ctx: AudioGenerationContext,
        work_dir: Path,
        *,
        on_progress: AudioProgressCallback | None = None,
    ) -> AudioArtifact:
        exe = self._resolve_executable()
        if exe is None:
            raise AudioError("audio_engine_unavailable", 503)

        effective_runner = ctx.runner or self.runner
        if effective_runner == "auto":
            effective_runner = getattr(self, "detected_runner", None) or detect_audio_runner(exe)
        if not self.command_template and ctx.parameters.mode not in _modes_for_runner(
            effective_runner
        ):
            raise AudioError("audio_mode_unsupported", 422)

        model_arg = self._validate_model_path(ctx.model_id)
        args, target_output, stdin_payload = self.build_cli_args(
            exe, ctx, work_dir, runner=effective_runner, model_arg=model_arg
        )
        cmd = self._guarded_command(exe, *args)
        started = time.monotonic()
        self.loaded_model = model_arg or exe.name

        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE
            if stdin_payload is not None
            else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(work_dir),
            env=native_environment(),
            start_new_session=True,
        )
        self._active_processes[ctx.job_id] = process
        peak_ram: int | None = None
        peak_vram: int | None = None
        log_lines: list[str] = []

        if stdin_payload is not None and process.stdin is not None:
            with suppress(BrokenPipeError, ConnectionResetError, OSError):
                process.stdin.write(stdin_payload)
                await process.stdin.drain()
                process.stdin.close()

        async def _sample_resources() -> None:
            nonlocal peak_ram, peak_vram
            while process.returncode is None:
                rss = await asyncio.to_thread(sample_process_tree_ram_bytes, process.pid)
                if rss is not None:
                    peak_ram = max(peak_ram or 0, rss)
                if self.uses_local_gpu and ctx.parameters.device != "cpu":
                    with suppress(Exception):
                        pids = await asyncio.to_thread(_proc_tree_pids, process.pid)
                        total_vram = 0
                        for pid in pids:
                            mem = await nvidia.process_memory(pid)
                            if mem is not None and mem > 0:
                                total_vram += mem
                        if total_vram > 0:
                            peak_vram = max(peak_vram or 0, total_vram)
                await asyncio.sleep(0.25)

        sampler = asyncio.create_task(_sample_resources())
        try:
            async with asyncio.timeout(self.request_timeout):
                assert process.stdout is not None
                buffer = ""
                while True:
                    chunk = await process.stdout.read(4096)
                    if not chunk:
                        break
                    buffer += chunk.decode("utf-8", errors="replace")
                    parts = re.split(r"[\r\n]+", buffer)
                    buffer = parts.pop()
                    for line in parts:
                        stripped = line.strip()
                        if not stripped:
                            continue
                        log_lines.append(stripped)
                        if len(log_lines) > 200:
                            del log_lines[:50]
                        frac = parse_audio_progress(stripped)
                        if frac is not None and on_progress is not None:
                            await on_progress(
                                AudioProgressUpdate(
                                    phase="generating",
                                    progress=frac,
                                    peak_vram_bytes=peak_vram,
                                    peak_ram_bytes=peak_ram,
                                )
                            )
                if buffer.strip():
                    log_lines.append(buffer.strip())
                    frac = parse_audio_progress(buffer.strip())
                    if frac is not None and on_progress is not None:
                        await on_progress(
                            AudioProgressUpdate(
                                phase="generating",
                                progress=frac,
                                peak_vram_bytes=peak_vram,
                                peak_ram_bytes=peak_ram,
                            )
                        )
                await process.wait()
        except TimeoutError:
            await self._terminate_process(process)
            raise AudioError("engine_timeout", 504) from None
        except asyncio.CancelledError:
            await self._terminate_process(process)
            raise
        finally:
            sampler.cancel()
            with suppress(asyncio.CancelledError):
                await sampler
            self._active_processes.pop(ctx.job_id, None)
            self.loaded_model = None

        joined_log = "\n".join(log_lines[-40:])
        if process.returncode != 0:
            if is_cuda_oom_log(joined_log):
                raise AudioError("out_of_memory", 503)
            logger.warning(
                "Local audio runner failed (rc=%s, job=%s): %s",
                process.returncode,
                ctx.job_id,
                joined_log[-400:],
            )
            raise AudioError("audio_generation_failed", 502)

        artifact_path = collect_work_dir_audio(work_dir, preferred=target_output)
        if artifact_path is None:
            raise AudioError("audio_generation_failed", 502)

        elapsed = round(time.monotonic() - started, 3)
        device_label = (
            "cpu"
            if (effective_runner == "piper" or ctx.parameters.device == "cpu")
            else ctx.parameters.device
        )
        return AudioArtifact(
            audio_path=artifact_path,
            source_format=detect_audio_format(artifact_path),
            device=device_label,
            model_name=model_arg or effective_runner,
            generation_seconds=elapsed,
            peak_vram_bytes=peak_vram,
            peak_ram_bytes=peak_ram,
        )

    async def cancel(self, job_id: str) -> None:
        proc = self._active_processes.get(job_id)
        if proc is not None:
            await self._terminate_process(proc)

    async def unload(self) -> list[int]:
        pids: list[int] = []
        for proc in list(self._active_processes.values()):
            pids.append(proc.pid)
            await self._terminate_process(proc)
        self.loaded_model = None
        return pids

    async def stop(self) -> None:
        await self.unload()


class ExternalHttpAudioBackend:
    """External HTTP audio backend supporting OpenAI /v1/audio/speech and generic JSON endpoints.

    Always sets `uses_local_gpu = False` so external audio requests never evict local
    LLM/Image/Video models from VRAM.
    """

    kind: Literal["local", "external"] = "external"
    uses_local_gpu: bool = False
    supported_modes: tuple[AudioMode, ...] = ("tts", "sfx", "music")
    loaded_model: str | None = None

    def __init__(
        self,
        endpoint_url: str | None = None,
        *,
        backend_id: str = "external-http",
        api_key: str | None = None,
        api_style: AudioExternalApiStyle = "auto",
        custom_headers: dict[str, str] | None = None,
        allow_private_network: bool = False,
        poll_interval: float = 0.5,
        request_timeout: float = 300.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.id = backend_id
        self.api_key = api_key
        self.api_style: AudioExternalApiStyle = api_style
        self.allow_private_network = allow_private_network
        self.poll_interval = max(0.05, float(poll_interval))
        self.request_timeout = request_timeout
        self._transport = transport
        self._remote_jobs: dict[str, str] = {}
        self._custom_headers: dict[str, str] = {}
        for key, value in (custom_headers or {}).items():
            clean_key = key.strip()
            clean_val = value.strip()
            if not clean_key or any(c in clean_key + clean_val for c in ("\r", "\n", "\x00")):
                raise AudioError("validation_error", 422)
            self._custom_headers[clean_key] = clean_val
        self.endpoint_url: str | None = (
            validate_external_audio_url(
                endpoint_url,
                allow_private_network=allow_private_network,
                resolve_dns=False,
            )
            if endpoint_url
            else None
        )
        # Pin server-configured API key strictly to the initially configured origin so runtime
        # URL updates via API can never exfiltrate OMNICORE_AUDIO_EXTERNAL_API_KEY elsewhere.
        if self.endpoint_url and self.api_key:
            parsed_init = urlsplit(self.endpoint_url)
            self._api_key_origin: tuple[str, str] | None = (parsed_init.scheme, parsed_init.netloc)
        else:
            self._api_key_origin = None

    def configure(
        self,
        endpoint_url: str | None,
        *,
        api_style: AudioExternalApiStyle | None = None,
        allow_private_network: bool | None = None,
    ) -> str | None:
        """Validate and atomically update the live external HTTP endpoint at runtime."""
        next_allow_private = (
            self.allow_private_network
            if allow_private_network is None
            else bool(allow_private_network)
        )
        next_style: AudioExternalApiStyle = self.api_style if api_style is None else api_style
        cleaned: str | None = None
        if endpoint_url and endpoint_url.strip():
            cleaned = validate_external_audio_url(
                endpoint_url,
                allow_private_network=next_allow_private,
                resolve_dns=False,
            )
        self.allow_private_network = next_allow_private
        self.api_style = next_style
        self.endpoint_url = cleaned
        return cleaned

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json, audio/*", **self._custom_headers}
        if self.api_key and self.endpoint_url and self._api_key_origin is not None:
            parsed = urlsplit(self.endpoint_url)
            if (parsed.scheme, parsed.netloc) == self._api_key_origin:
                headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _client(self, *, timeout: float | httpx.Timeout) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=timeout,
            transport=self._transport,
            follow_redirects=False,
            trust_env=False,
        )

    def _validate_download_url(self, raw_url: str) -> str:
        assert self.endpoint_url is not None
        resolved = urljoin(f"{self.endpoint_url}/", raw_url)
        base = urlsplit(self.endpoint_url)
        target = urlsplit(resolved)
        if target.scheme not in {"http", "https"} or not target.netloc:
            raise AudioError("audio_invalid_endpoint", 502)
        if target.username or target.password:
            raise AudioError("audio_invalid_endpoint", 502)
        # Pin download URLs to the configured provider origin to prevent SSRF/credential leaks.
        if (target.scheme, target.netloc) != (base.scheme, base.netloc):
            raise AudioError("download_redirect_denied", 502)
        return resolved

    def _speech_url(self) -> str:
        assert self.endpoint_url is not None
        if self.endpoint_url.endswith("/audio/speech"):
            return self.endpoint_url
        if self.endpoint_url.endswith("/v1"):
            return f"{self.endpoint_url}/audio/speech"
        return f"{self.endpoint_url}/v1/audio/speech"

    def _generations_url(self) -> str:
        assert self.endpoint_url is not None
        if self.endpoint_url.endswith("/generations"):
            return self.endpoint_url
        return f"{self.endpoint_url}/generations"

    def _use_openai_style(self, mode: AudioMode) -> bool:
        if self.api_style == "openai":
            return True
        if self.api_style == "generic":
            return False
        assert self.endpoint_url is not None
        if self.endpoint_url.endswith("/audio/speech") or self.endpoint_url.endswith("/v1"):
            return mode == "tts"
        return False

    def _probe_urls(self) -> list[str]:
        assert self.endpoint_url is not None
        parsed = urlsplit(self.endpoint_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        candidates: list[str] = []
        if self.endpoint_url.endswith("/v1"):
            candidates.extend([f"{self.endpoint_url}/models", f"{self.endpoint_url}/health"])
        elif self.endpoint_url.endswith(("/generations", "/audio/speech")):
            parent = self.endpoint_url.rsplit("/", 1)[0]
            candidates.extend([f"{parent}/health", f"{origin}/health", f"{origin}/v1/models"])
        else:
            candidates.extend([f"{self.endpoint_url}/health", f"{self.endpoint_url}/v1/models"])
        if f"{origin}/health" not in candidates:
            candidates.append(f"{origin}/health")
        if f"{origin}/v1/models" not in candidates:
            candidates.append(f"{origin}/v1/models")
        return list(dict.fromkeys(candidates))

    @staticmethod
    def _extract_http_error(resp: httpx.Response) -> tuple[str | None, str]:
        detail = ""
        err_code: str | None = None
        with suppress(ValueError):
            payload = resp.json()
            if isinstance(payload, dict):
                if isinstance(payload.get("error_code"), str):
                    err_code = payload["error_code"].strip().lower() or None
                err_obj = payload.get("error")
                if isinstance(err_obj, dict):
                    if isinstance(err_obj.get("code"), str) and not err_code:
                        err_code = err_obj["code"].strip().lower() or None
                    detail = str(err_obj.get("message") or err_obj.get("detail") or "").strip()
                if not detail:
                    raw_detail = payload.get("detail") or payload.get("message")
                    if isinstance(raw_detail, str):
                        detail = raw_detail.strip()
                    elif raw_detail is not None:
                        detail = str(raw_detail)[:240]
        if not detail:
            detail = (resp.text or resp.reason_phrase or f"HTTP {resp.status_code}").strip()
        return err_code, detail[:300]

    async def probe(self) -> AudioBackendStatus:
        if not self.endpoint_url:
            info = BackendInfo(id=self.id, available=False, capabilities=[])
            return AudioBackendStatus(
                id=self.id,
                kind=self.kind,
                uses_local_gpu=False,
                available=False,
                supported_modes=list(self.supported_modes),
                api_style=self.api_style,
                error_code="audio_engine_unavailable",
                error_detail="External HTTP URL is not configured",
                info=info,
            )

        available = False
        version: str | None = None
        active_device: str | None = None
        memory_mode: str | None = None
        gpu_name: str | None = None
        vram_free_gb: float | None = None
        process_rss_gb: float | None = None
        system_ram_used_pct: float | None = None
        weights_cached: bool | None = None
        error_code: str | None = None
        error_detail: str | None = None
        last_status: int | None = None
        advertised_modes: list[str] | None = None
        try:
            await asyncio.to_thread(
                validate_external_audio_url,
                self.endpoint_url,
                allow_private_network=self.allow_private_network,
                resolve_dns=self._transport is None,
            )
            async with self._client(timeout=5.0) as client:
                for target in self._probe_urls():
                    resp = await client.get(target, headers=self._headers())
                    last_status = resp.status_code
                    if resp.status_code == 200:
                        available = True
                        with suppress(ValueError):
                            payload = resp.json()
                            if isinstance(payload, dict):
                                declared = payload.get("supported_modes")
                                if isinstance(declared, list):
                                    advertised_modes = [m for m in declared if isinstance(m, str)]
                                if payload.get("version"):
                                    version = str(payload["version"])
                                dev = payload.get("active_device") or payload.get("device")
                                if isinstance(dev, str) and dev.strip():
                                    active_device = dev.strip()
                                mm = payload.get("memory_mode")
                                if isinstance(mm, str) and mm.strip():
                                    memory_mode = mm.strip()
                                gn = payload.get("gpu_name")
                                if isinstance(gn, str) and gn.strip():
                                    gpu_name = gn.strip()
                                vf = payload.get("vram_free_gb")
                                if isinstance(vf, (int, float)):
                                    vram_free_gb = round(float(vf), 2)
                                rss = payload.get("process_rss_gb")
                                if isinstance(rss, (int, float)):
                                    process_rss_gb = round(float(rss), 2)
                                ram_pct = payload.get("system_ram_used_pct")
                                if isinstance(ram_pct, (int, float)):
                                    system_ram_used_pct = round(float(ram_pct), 1)
                                wc = payload.get("weights_cached")
                                if isinstance(wc, bool):
                                    weights_cached = wc
                        break
                    if resp.status_code in {401, 403}:
                        error_code = "unauthorized"
                        error_detail = f"HTTP {resp.status_code} from {target}"
                        break
                if not available and error_code is None:
                    # OpenAI-compatible speech-only endpoints may 404 on /health but accept POST.
                    if self.api_style == "openai":
                        available = True
                    else:
                        error_code = "audio_engine_unavailable"
                        error_detail = (
                            f"Health check returned HTTP {last_status} at {self.endpoint_url}"
                            if last_status is not None
                            else f"No health response from {self.endpoint_url}"
                        )
        except AudioError as exc:
            error_code = exc.code
            error_detail = exc.detail or f"Endpoint rejected ({exc.code})"
        except httpx.ConnectError:
            error_code = "audio_engine_unavailable"
            error_detail = f"Cannot connect to {self.endpoint_url} — is the audio server running?"
        except httpx.TimeoutException:
            error_code = "audio_engine_unavailable"
            error_detail = f"Timed out connecting to {self.endpoint_url}"
        except httpx.HTTPError as exc:
            error_code = "audio_engine_unavailable"
            error_detail = f"HTTP error contacting {self.endpoint_url}: {exc.__class__.__name__}"

        speech_only = self.api_style == "openai" or (
            self.api_style == "auto" and self.endpoint_url.endswith("/audio/speech")
        )
        modes: list[AudioMode] = ["tts"] if speech_only else ["tts", "sfx", "music"]
        if advertised_modes is not None:
            modes = [m for m in modes if m in advertised_modes]
        info = BackendInfo(
            id=self.id,
            version=version,
            available=available,
            capabilities=_capabilities_for_modes(tuple(modes)) if available else [],
        )
        return AudioBackendStatus(
            id=self.id,
            kind=self.kind,
            uses_local_gpu=False,
            available=available,
            supported_modes=modes,
            modes_source="health" if advertised_modes is not None else "protocol",
            version=version,
            endpoint=self.endpoint_url,
            api_style=self.api_style,
            cuda_supported=bool(active_device and active_device.startswith("cuda")),
            active_device=active_device,
            memory_mode=memory_mode,
            gpu_name=gpu_name,
            vram_free_gb=vram_free_gb,
            process_rss_gb=process_rss_gb,
            system_ram_used_pct=system_ram_used_pct,
            weights_cached=weights_cached,
            error_code=error_code,
            error_detail=error_detail,
            info=info,
        )

    async def _materialize_json_payload(
        self,
        client: httpx.AsyncClient,
        payload: dict,
        work_dir: Path,
        requested_format: AudioFormat,
    ) -> tuple[Path, AudioFormat | None]:
        fmt_hint = str(
            payload.get("format") or payload.get("output_format") or requested_format
        ).lower()
        ext = fmt_hint if fmt_hint in AUDIO_MIME_TYPES else requested_format

        audio_b64 = payload.get("audio_base64") or payload.get("audio")
        if isinstance(audio_b64, str) and audio_b64.strip():
            raw = base64.b64decode(audio_b64, validate=True)
            if not raw or len(raw) > _MAX_EXTERNAL_AUDIO_BYTES:
                raise AudioError("audio_generation_failed", 502)
            out = work_dir / f"remote_audio.{ext}"
            await asyncio.to_thread(out.write_bytes, raw)
            return out, detect_audio_format(out, hint=ext)

        audio_url = payload.get("audio_url") or payload.get("url")
        if isinstance(audio_url, str) and audio_url.strip():
            target = self._validate_download_url(audio_url.strip())
            out = work_dir / f"remote_audio.{ext}"
            total_bytes = 0
            async with client.stream("GET", target, headers=self._headers()) as resp:
                if resp.status_code != 200:
                    raise AudioError("audio_generation_failed", 502)
                ctype = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                hint = _MIME_TO_FORMAT.get(ctype, ext)
                out = work_dir / f"remote_audio.{hint}"
                with out.open("wb") as handle:
                    async for chunk in resp.aiter_bytes(65_536):
                        total_bytes += len(chunk)
                        if total_bytes > _MAX_EXTERNAL_AUDIO_BYTES:
                            raise AudioError("audio_generation_failed", 502)
                        handle.write(chunk)
            if total_bytes <= 0:
                raise AudioError("audio_generation_failed", 502)
            return out, detect_audio_format(out, hint=hint)

        raise AudioError("audio_generation_failed", 502)

    async def generate(
        self,
        ctx: AudioGenerationContext,
        work_dir: Path,
        *,
        on_progress: AudioProgressCallback | None = None,
    ) -> AudioArtifact:
        if not self.endpoint_url:
            raise AudioError("audio_engine_unavailable", 503)
        await asyncio.to_thread(
            validate_external_audio_url,
            self.endpoint_url,
            allow_private_network=self.allow_private_network,
            resolve_dns=self._transport is None,
        )

        started = time.monotonic()
        params = ctx.parameters
        openai_mode = self._use_openai_style(params.mode)
        if params.mode != "tts" and (
            openai_mode
            or (self.api_style == "auto" and self.endpoint_url.endswith("/audio/speech"))
        ):
            raise AudioError("audio_mode_unsupported", 422)

        effective_style = params.style or params.style_tags
        if openai_mode:
            target_url = self._speech_url()
            body: dict[str, object] = {
                "model": ctx.model_id or "tts-1",
                "input": params.prompt,
                "voice": params.voice,
                "response_format": params.output_format,
                "speed": params.speed,
            }
            if effective_style:
                body["instructions"] = effective_style
        else:
            target_url = self._generations_url()
            body = {
                "mode": params.mode,
                "prompt": params.prompt,
                "text": params.prompt,
                "negative_prompt": params.negative_prompt,
                "voice": params.voice,
                "speed": params.speed,
                "language": params.language,
                "pitch": params.pitch,
                "duration_seconds": params.duration_seconds,
                "bpm": params.bpm,
                "style": effective_style,
                "style_tags": effective_style,
                "guidance_scale": params.guidance_scale,
                "seed": ctx.resolved_seed,
                "output_format": params.output_format,
                "sample_rate": params.sample_rate,
                "channels": params.channels,
                "model": ctx.model_id,
            }

        remote_job_id: str | None = None
        http_timeout = httpx.Timeout(
            connect=15.0,
            read=self.request_timeout,
            write=30.0,
            pool=15.0,
        )
        poller_task: asyncio.Task[None] | None = None

        async def _poll_runner_status(client: httpx.AsyncClient) -> None:
            if on_progress is None:
                return
            status_url = self._probe_urls()[0]
            valid_phases = {"loading_model", "generating", "post_processing"}
            while True:
                await asyncio.sleep(1.2)
                with suppress(Exception):
                    probe_resp = await client.get(status_url, headers=self._headers(), timeout=3.0)
                    if probe_resp.status_code != 200:
                        continue
                    info = probe_resp.json()
                    if not isinstance(info, dict):
                        continue
                    raw_phase = str(info.get("phase") or "").strip().lower()
                    phase: AudioJobPhase = (
                        raw_phase if raw_phase in valid_phases else "generating"  # type: ignore[assignment]
                    )
                    prog = info.get("progress")
                    detail = info.get("phase_detail")
                    rss = info.get("process_rss_bytes")
                    vram = info.get("vram_used_bytes")
                    await on_progress(
                        AudioProgressUpdate(
                            phase=phase,
                            progress=float(prog)
                            if isinstance(prog, (int, float)) and prog > 0
                            else None,
                            phase_detail=str(detail).strip()[:200]
                            if isinstance(detail, str) and detail.strip()
                            else None,
                            peak_ram_bytes=int(rss) if isinstance(rss, int) and rss > 0 else None,
                            peak_vram_bytes=int(vram)
                            if isinstance(vram, int) and vram > 0
                            else None,
                        )
                    )

        try:
            async with self._client(timeout=http_timeout) as client:
                if on_progress is not None and self._transport is None:
                    poller_task = asyncio.create_task(_poll_runner_status(client))
                async with asyncio.timeout(self.request_timeout):
                    async with client.stream(
                        "POST", target_url, json=body, headers=self._headers()
                    ) as resp:
                        if poller_task is not None:
                            poller_task.cancel()
                            with suppress(asyncio.CancelledError):
                                await poller_task
                            poller_task = None
                        if resp.status_code in {401, 403}:
                            await resp.aread()
                            _, err_detail = self._extract_http_error(resp)
                            raise AudioError("unauthorized", resp.status_code, detail=err_detail)
                        if resp.status_code >= 400:
                            await resp.aread()
                            err_code, err_detail = self._extract_http_error(resp)
                            logger.warning(
                                "External audio backend POST %s failed with HTTP %d: %s",
                                target_url,
                                resp.status_code,
                                err_detail,
                            )
                            if err_code == "out_of_memory":
                                raise AudioError("out_of_memory", 503, detail=err_detail)
                            raise AudioError(
                                "audio_generation_failed",
                                502,
                                detail=f"HTTP {resp.status_code} from {target_url}: {err_detail}",
                            )

                        ctype = (
                            (resp.headers.get("content-type") or "")
                            .split(";", 1)[0]
                            .strip()
                            .lower()
                        )
                        if ctype != "application/json":
                            hint = _MIME_TO_FORMAT.get(ctype, params.output_format)
                            out_path = work_dir / f"remote_audio.{hint}"
                            total_bytes = 0
                            try:
                                with out_path.open("wb") as handle:
                                    async for chunk in resp.aiter_bytes(65_536):
                                        total_bytes += len(chunk)
                                        if total_bytes > _MAX_EXTERNAL_AUDIO_BYTES:
                                            raise AudioError("audio_generation_failed", 502)
                                        handle.write(chunk)
                            except BaseException:
                                out_path.unlink(missing_ok=True)
                                raise
                            if total_bytes <= 0:
                                out_path.unlink(missing_ok=True)
                                raise AudioError("audio_generation_failed", 502)
                            elapsed = round(time.monotonic() - started, 3)
                            hdr_dev = (
                                resp.headers.get("x-audio-device")
                                or resp.headers.get("x-yue-device")
                                or resp.headers.get("x-minimax-device")
                                or ""
                            ).strip() or "external"
                            hdr_rss = (
                                resp.headers.get("x-audio-peak-rss-bytes")
                                or resp.headers.get("x-yue-peak-rss-bytes")
                                or resp.headers.get("x-minimax-peak-rss-bytes")
                            )
                            hdr_vram = (
                                resp.headers.get("x-audio-peak-vram-bytes")
                                or resp.headers.get("x-yue-peak-vram-bytes")
                                or resp.headers.get("x-minimax-peak-vram-bytes")
                            )
                            return AudioArtifact(
                                audio_path=out_path,
                                source_format=detect_audio_format(out_path, hint=hint),
                                device=hdr_dev,
                                model_name=str(
                                    ctx.model_id or ("tts-1" if openai_mode else self.id)
                                ),
                                generation_seconds=elapsed,
                                peak_ram_bytes=int(hdr_rss)
                                if hdr_rss and hdr_rss.isdigit()
                                else None,
                                peak_vram_bytes=int(hdr_vram)
                                if hdr_vram and hdr_vram.isdigit()
                                else None,
                            )

                        json_buf = bytearray()
                        async for chunk in resp.aiter_bytes(65_536):
                            json_buf.extend(chunk)
                            if len(json_buf) > _MAX_EXTERNAL_AUDIO_BYTES:
                                raise AudioError("audio_generation_failed", 502)
                        data = json.loads(json_buf.decode("utf-8"))
                    if not isinstance(data, dict):
                        raise AudioError("audio_generation_failed", 502)

                    remote_job_id = str(data.get("id") or data.get("job_id") or "") or None
                    if remote_job_id:
                        self._remote_jobs[ctx.job_id] = remote_job_id

                    status = str(data.get("state") or data.get("status") or "completed").lower()
                    while status in {"queued", "pending", "running", "processing"}:
                        if on_progress is not None:
                            prog_val = data.get("progress")
                            await on_progress(
                                AudioProgressUpdate(
                                    phase="generating",
                                    progress=float(prog_val)
                                    if isinstance(prog_val, (int, float))
                                    else None,
                                )
                            )
                        if not remote_job_id:
                            raise AudioError("audio_generation_failed", 502)
                        await asyncio.sleep(self.poll_interval)
                        poll = await client.get(
                            f"{self._generations_url()}/{quote(remote_job_id, safe='')}",
                            headers=self._headers(),
                        )
                        if poll.status_code >= 400:
                            raise AudioError("audio_generation_failed", 502)
                        data = poll.json()
                        if not isinstance(data, dict):
                            raise AudioError("audio_generation_failed", 502)
                        status = str(data.get("state") or data.get("status") or "").lower()

                    if status not in {"completed", "succeeded", "done", "ok"}:
                        if str(data.get("error_code") or "").lower() == "out_of_memory":
                            raise AudioError("out_of_memory", 503)
                        raise AudioError("audio_generation_failed", 502)

                    out_path, src_fmt = await self._materialize_json_payload(
                        client, data, work_dir, params.output_format
                    )
                    elapsed = round(time.monotonic() - started, 3)
                    return AudioArtifact(
                        audio_path=out_path,
                        source_format=src_fmt,
                        device="external",
                        model_name=str(data.get("model_name") or ctx.model_id or self.id),
                        generation_seconds=elapsed,
                        provider_job_id=remote_job_id,
                    )
        except TimeoutError:
            await self.cancel(ctx.job_id)
            raise AudioError("engine_timeout", 504) from None
        except asyncio.CancelledError:
            await self.cancel(ctx.job_id)
            raise
        except AudioError:
            raise
        except httpx.ConnectError:
            logger.warning("Cannot connect to external audio endpoint %s", target_url)
            raise AudioError(
                "audio_engine_unavailable",
                503,
                detail=f"Cannot connect to {target_url} — verify the audio server is running",
            ) from None
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("External audio request to %s failed: %s", target_url, exc)
            raise AudioError(
                "audio_generation_failed",
                502,
                detail=f"{exc.__class__.__name__} contacting {target_url}",
            ) from None
        finally:
            if poller_task is not None:
                poller_task.cancel()
                with suppress(asyncio.CancelledError):
                    await poller_task
            self._remote_jobs.pop(ctx.job_id, None)

    async def cancel(self, job_id: str) -> None:
        remote_id = self._remote_jobs.pop(job_id, None)
        if not remote_id or not self.endpoint_url:
            return
        with suppress(Exception):
            async with self._client(timeout=5.0) as client:
                await client.post(
                    f"{self._generations_url()}/{quote(remote_id, safe='')}/cancel",
                    headers=self._headers(),
                )

    async def unload(self) -> list[int]:
        return []

    async def stop(self) -> None:
        for job_id in list(self._remote_jobs):
            await self.cancel(job_id)


class AudioBackendRegistry:
    """Registry of swappable local and external audio generation backends."""

    def __init__(self) -> None:
        self._backends: dict[str, AudioBackend] = {}

    def register(self, backend: AudioBackend, *, replace: bool = False) -> None:
        if backend.id in self._backends and not replace:
            raise ValueError(f"Duplicate audio backend ID: {backend.id}")
        self._backends[backend.id] = backend

    def unregister(self, backend_id: str) -> AudioBackend | None:
        return self._backends.pop(backend_id, None)

    def get(self, backend_id: str) -> AudioBackend:
        backend = self._backends.get(backend_id)
        if backend is None:
            raise AudioError("audio_backend_not_found", 404)
        return backend

    def all(self) -> list[AudioBackend]:
        return list(self._backends.values())

    async def probe_all(self) -> list[AudioBackendStatus]:
        statuses: list[AudioBackendStatus] = []
        for backend in self._backends.values():
            statuses.append(await backend.probe())
        return statuses

    async def resolve(
        self,
        backend_id: str | None = None,
        *,
        mode: AudioMode | None = None,
    ) -> AudioBackend:
        if backend_id is not None:
            backend = self.get(backend_id)
            status = await backend.probe()
            if not status.available:
                raise AudioError(
                    status.error_code or "audio_engine_unavailable",
                    503,
                    detail=status.error_detail,
                )
            if mode is not None and mode not in status.supported_modes:
                raise AudioError("audio_mode_unsupported", 422)
            return backend
        first_available: AudioBackend | None = None
        for backend in self._backends.values():
            status = await backend.probe()
            if not status.available:
                continue
            if first_available is None:
                first_available = backend
            if mode is None or mode in status.supported_modes:
                return backend
        if first_available is not None:
            raise AudioError("audio_mode_unsupported", 422)
        raise AudioError("audio_engine_unavailable", 503)

    async def unload_local(self) -> list[int]:
        pids: list[int] = []
        for backend in self._backends.values():
            if backend.uses_local_gpu:
                pids.extend(await backend.unload())
        return pids

    def loaded_local_model(self) -> str | None:
        for backend in self._backends.values():
            if backend.uses_local_gpu and backend.loaded_model:
                return backend.loaded_model
        return None

    async def stop_all(self) -> None:
        for backend in self._backends.values():
            await backend.stop()
