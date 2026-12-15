"""Async FFmpeg audio post-processing pipeline with graceful stdlib WAV fallback."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import time
import wave
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from omnicore.audio.types import AUDIO_MIME_TYPES, AudioError, AudioFormat
from omnicore.text.native import native_environment
from omnicore.video.postprocess import discover_ffmpeg, discover_ffprobe

logger = logging.getLogger(__name__)

_SUPPORTED_EXTENSIONS: dict[str, AudioFormat] = {
    ".wav": "wav",
    ".wave": "wav",
    ".mp3": "mp3",
    ".ogg": "ogg",
    ".oga": "ogg",
    ".opus": "ogg",
    ".flac": "flac",
}


def detect_audio_format(path: Path, hint: str | None = None) -> AudioFormat | None:
    """Detect audio container format from file header magic bytes, hint, or suffix."""
    if path.is_file():
        with suppress(OSError), path.open("rb") as handle:
            head = handle.read(16)
        if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
            return "wav"
        if head[:4] == b"fLaC":
            return "flac"
        if head[:4] == b"OggS":
            return "ogg"
        if head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
            return "mp3"
    if hint:
        normalized = hint.strip().lower().lstrip(".")
        if normalized in AUDIO_MIME_TYPES:
            return normalized  # type: ignore[return-value]
    return _SUPPORTED_EXTENSIONS.get(path.suffix.lower())


def _validate_confined_file(path: Path, allowed_root: Path) -> Path:
    if allowed_root.is_symlink() or path.is_symlink():
        raise AudioError("invalid_path", 403)
    resolved_root = allowed_root.resolve()
    abs_root = allowed_root.expanduser().absolute()
    abs_path = path.expanduser().absolute()
    if abs_path.is_relative_to(abs_root):
        cursor = abs_root
        for part in abs_path.relative_to(abs_root).parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise AudioError("invalid_path", 403)
    resolved = path.resolve()
    if not resolved.is_relative_to(resolved_root) or not resolved.is_file():
        raise AudioError("invalid_path", 403)
    return resolved


def probe_wav_stdlib(path: Path) -> dict[str, float | int]:
    """Read WAV duration, sample rate, and channel count without requiring ffprobe."""
    try:
        with wave.open(str(path), "rb") as wav_file:
            rate = wav_file.getframerate()
            channels = wav_file.getnchannels()
            frames = wav_file.getnframes()
            info: dict[str, float | int] = {}
            if rate > 0:
                info["sample_rate"] = int(rate)
                info["duration_seconds"] = round(frames / float(rate), 3)
            if channels > 0:
                info["channels"] = int(channels)
            return info
    except (wave.Error, OSError, EOFError):
        return {}


@dataclass(frozen=True)
class AudioPostProcessResult:
    output_path: Path
    output_format: AudioFormat
    mime_type: str
    file_size_bytes: int
    postprocess_seconds: float
    duration_seconds: float | None = None
    sample_rate: int | None = None
    channels: int | None = None
    fallback_used: bool = False


class AudioPostProcessor:
    """Normalize, transcode, and probe audio outputs with graceful fallback without FFmpeg."""

    def __init__(
        self,
        ffmpeg_bin: Path | None = None,
        *,
        timeout: float = 180.0,
    ):
        self.configured_ffmpeg = ffmpeg_bin.expanduser().absolute() if ffmpeg_bin else None
        self.timeout = timeout
        self._active_process: asyncio.subprocess.Process | None = None

    def executable(self) -> Path | None:
        return discover_ffmpeg(self.configured_ffmpeg)

    def build_transcode_command(
        self,
        ffmpeg: Path,
        input_path: Path,
        output_path: Path,
        *,
        output_format: AudioFormat,
        sample_rate: int | None = None,
        channels: int | None = None,
        normalize: bool = True,
    ) -> list[str]:
        cmd: list[str] = [
            str(ffmpeg),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(input_path),
            "-vn",
        ]
        if normalize:
            cmd.extend(["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"])
        if sample_rate is not None:
            cmd.extend(["-ar", str(sample_rate)])
        if channels is not None:
            cmd.extend(["-ac", str(channels)])

        if output_format == "wav":
            cmd.extend(["-f", "wav", "-c:a", "pcm_s16le"])
        elif output_format == "mp3":
            cmd.extend(["-f", "mp3", "-c:a", "libmp3lame", "-q:a", "2"])
        elif output_format == "ogg":
            cmd.extend(["-f", "ogg", "-c:a", "libvorbis", "-q:a", "5"])
        elif output_format == "flac":
            cmd.extend(["-f", "flac", "-c:a", "flac", "-compression_level", "5"])
        else:
            raise AudioError("audio_format_unsupported", 422)

        cmd.append(str(output_path))
        return cmd

    async def _run_ffmpeg(self, cmd: list[str]) -> None:
        env = native_environment()
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            start_new_session=True,
        )
        self._active_process = process
        try:
            async with asyncio.timeout(self.timeout):
                _, stderr = await process.communicate()
        except TimeoutError:
            await self._terminate_process(process)
            raise AudioError("engine_timeout", 504) from None
        except asyncio.CancelledError:
            await self._terminate_process(process)
            raise
        finally:
            if self._active_process is process:
                self._active_process = None

        if process.returncode != 0:
            err_tail = (stderr or b"").decode("utf-8", errors="replace").strip()[-400:]
            logger.warning("Audio FFmpeg failed (rc=%s): %s", process.returncode, err_tail)
            raise AudioError("audio_postprocess_failed", 502)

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

    async def cancel_active(self) -> None:
        process = self._active_process
        if process is not None:
            await self._terminate_process(process)

    async def probe_audio(
        self,
        output_path: Path,
        *,
        ffmpeg: Path | None = None,
        detected_format: AudioFormat | None = None,
    ) -> dict[str, float | int]:
        """Probe audio duration, sample rate, and channels via ffprobe or stdlib wave."""
        ffprobe = discover_ffprobe(ffmpeg)
        if ffprobe is not None:
            cmd = [
                str(ffprobe),
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=sample_rate,channels,duration:format=duration",
                "-of",
                "json",
                str(output_path),
            ]
            proc: asyncio.subprocess.Process | None = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=native_environment(),
                    start_new_session=True,
                )
                async with asyncio.timeout(15.0):
                    stdout, _ = await proc.communicate()
                if proc.returncode == 0:
                    payload = json.loads(stdout.decode("utf-8", errors="replace") or "{}")
                    result: dict[str, float | int] = {}
                    streams = payload.get("streams") or []
                    stream = streams[0] if streams and isinstance(streams[0], dict) else {}
                    fmt = payload.get("format") if isinstance(payload.get("format"), dict) else {}
                    raw_rate = stream.get("sample_rate")
                    if raw_rate is not None:
                        with suppress(ValueError, TypeError):
                            rate = int(raw_rate)
                            if rate > 0:
                                result["sample_rate"] = rate
                    raw_channels = stream.get("channels")
                    if raw_channels is not None:
                        with suppress(ValueError, TypeError):
                            ch = int(raw_channels)
                            if ch > 0:
                                result["channels"] = ch
                    raw_dur = stream.get("duration") or fmt.get("duration")
                    if raw_dur is not None:
                        with suppress(ValueError, TypeError):
                            dur = float(raw_dur)
                            if dur > 0:
                                result["duration_seconds"] = round(dur, 3)
                    if result:
                        return result
            except Exception as exc:
                logger.debug("ffprobe failed for %s: %s", output_path, exc)
            finally:
                if proc is not None and proc.returncode is None:
                    await self._terminate_process(proc)

        if detected_format == "wav" or output_path.suffix.lower() == ".wav":
            return await asyncio.to_thread(probe_wav_stdlib, output_path)
        return {}

    async def process(
        self,
        *,
        input_path: Path,
        work_dir: Path,
        media_dir: Path,
        job_id: str,
        requested_format: AudioFormat,
        source_format_hint: str | None = None,
        sample_rate: int | None = None,
        channels: int | None = None,
        normalize: bool = True,
    ) -> AudioPostProcessResult:
        """Process generated audio into media_dir atomically, falling back cleanly if needed."""
        if media_dir.is_symlink():
            raise AudioError("invalid_path", 403)
        media_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

        safe_input = _validate_confined_file(input_path, work_dir)
        if safe_input.stat().st_size <= 0:
            raise AudioError("audio_postprocess_failed", 502)

        source_fmt = detect_audio_format(safe_input, hint=source_format_hint)
        started = time.monotonic()
        ffmpeg = self.executable()

        needs_ffmpeg = (
            source_fmt != requested_format
            or normalize
            or sample_rate is not None
            or channels is not None
        )

        # If FFmpeg is available and transcoding/normalization is needed, run FFmpeg.
        if ffmpeg is not None and needs_ffmpeg:
            final_format = requested_format
            final_path = media_dir / f"{job_id}.{final_format}"
            temp_path = media_dir / f".tmp-{job_id}.{final_format}"
            try:
                effective_sample_rate = sample_rate
                if normalize and effective_sample_rate is None:
                    # FFmpeg loudnorm internally upsamples to 192 kHz unless -ar is pinned;
                    # preserve the input sample rate to avoid 4x bloated WAV outputs.
                    src_probe = await self.probe_audio(
                        safe_input, ffmpeg=ffmpeg, detected_format=source_fmt
                    )
                    src_rate = src_probe.get("sample_rate")
                    if isinstance(src_rate, int) and src_rate > 0:
                        effective_sample_rate = src_rate
                cmd = self.build_transcode_command(
                    ffmpeg,
                    safe_input,
                    temp_path,
                    output_format=final_format,
                    sample_rate=effective_sample_rate,
                    channels=channels,
                    normalize=normalize,
                )
                try:
                    await self._run_ffmpeg(cmd)
                except AudioError as exc:
                    # Some minimal FFmpeg builds lack loudnorm filter; retry without loudnorm once.
                    if normalize and exc.code == "audio_postprocess_failed":
                        temp_path.unlink(missing_ok=True)
                        retry_cmd = self.build_transcode_command(
                            ffmpeg,
                            safe_input,
                            temp_path,
                            output_format=final_format,
                            sample_rate=effective_sample_rate,
                            channels=channels,
                            normalize=False,
                        )
                        await self._run_ffmpeg(retry_cmd)
                    else:
                        raise

                if not temp_path.is_file() or temp_path.stat().st_size <= 0:
                    raise AudioError("audio_postprocess_failed", 502)
                os.replace(temp_path, final_path)
            except BaseException:
                temp_path.unlink(missing_ok=True)
                raise

            probed = await self.probe_audio(final_path, ffmpeg=ffmpeg, detected_format=final_format)
            elapsed = round(time.monotonic() - started, 3)
            return AudioPostProcessResult(
                output_path=final_path,
                output_format=final_format,
                mime_type=AUDIO_MIME_TYPES[final_format],
                file_size_bytes=final_path.stat().st_size,
                postprocess_seconds=elapsed,
                duration_seconds=probed.get("duration_seconds")
                if isinstance(probed.get("duration_seconds"), float)
                else None,
                sample_rate=int(probed["sample_rate"]) if "sample_rate" in probed else sample_rate,
                channels=int(probed["channels"]) if "channels" in probed else channels,
                fallback_used=False,
            )

        # Graceful fallback when FFmpeg is absent or no transcoding/normalization is needed.
        if source_fmt is None:
            raise AudioError("audio_postprocess_failed", 502)

        fallback_used = ffmpeg is None and (
            source_fmt != requested_format
            or normalize
            or sample_rate is not None
            or channels is not None
        )
        if fallback_used:
            logger.info(
                "FFmpeg unavailable; preserving source format '%s' for job %s (requested '%s')",
                source_fmt,
                job_id,
                requested_format,
            )
        final_format = source_fmt
        final_path = media_dir / f"{job_id}.{final_format}"
        temp_path = media_dir / f".tmp-{job_id}.{final_format}"
        try:
            await asyncio.to_thread(shutil.copyfile, safe_input, temp_path)
            if not temp_path.is_file() or temp_path.stat().st_size <= 0:
                raise AudioError("audio_postprocess_failed", 502)
            os.replace(temp_path, final_path)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise

        probed = await self.probe_audio(final_path, ffmpeg=ffmpeg, detected_format=final_format)
        elapsed = round(time.monotonic() - started, 3)
        return AudioPostProcessResult(
            output_path=final_path,
            output_format=final_format,
            mime_type=AUDIO_MIME_TYPES[final_format],
            file_size_bytes=final_path.stat().st_size,
            postprocess_seconds=elapsed,
            duration_seconds=probed.get("duration_seconds")
            if isinstance(probed.get("duration_seconds"), float)
            else None,
            sample_rate=int(probed["sample_rate"]) if "sample_rate" in probed else None,
            channels=int(probed["channels"]) if "channels" in probed else None,
            fallback_used=fallback_used,
        )
