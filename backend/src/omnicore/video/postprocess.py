"""Async FFmpeg post-processing pipeline for assembling frames or clips into MP4."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from omnicore.text.native import native_environment
from omnicore.video.types import VideoError

logger = logging.getLogger(__name__)


def discover_ffmpeg(configured: Path | None = None) -> Path | None:
    """Locate an executable ffmpeg binary safely without shell lookup.

    When `configured` is explicitly provided, only that path is checked (no silent fallback).
    """
    if configured is not None:
        path = configured.expanduser().absolute()
        return path if path.is_file() and os.access(path, os.X_OK) else None
    candidates: list[Path] = []
    which = shutil.which("ffmpeg")
    if which:
        candidates.append(Path(which).absolute())
    for extra in (Path("/usr/bin/ffmpeg"), Path("/usr/local/bin/ffmpeg")):
        candidates.append(extra)
    seen: set[Path] = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def discover_ffprobe(ffmpeg_path: Path | None = None) -> Path | None:
    """Locate ffprobe alongside ffmpeg or on PATH."""
    candidates: list[Path] = []
    if ffmpeg_path is not None:
        candidates.append(ffmpeg_path.parent / "ffprobe")
    which = shutil.which("ffprobe")
    if which:
        candidates.append(Path(which).absolute())
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def _escape_concat_path(path: Path) -> str:
    """Escape a filesystem path for FFmpeg concat demuxer single-quoted entries."""
    return str(path).replace("'", r"'\''")


def _validate_confined_file(path: Path, allowed_root: Path) -> Path:
    if allowed_root.is_symlink() or path.is_symlink():
        raise VideoError("invalid_path", 403)
    resolved_root = allowed_root.resolve()
    # Reject any symlink directory component between allowed_root and the file.
    abs_root = allowed_root.expanduser().absolute()
    abs_path = path.expanduser().absolute()
    if abs_path.is_relative_to(abs_root):
        cursor = abs_root
        for part in abs_path.relative_to(abs_root).parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise VideoError("invalid_path", 403)
    resolved = path.resolve()
    if not resolved.is_relative_to(resolved_root) or not resolved.is_file():
        raise VideoError("invalid_path", 403)
    return resolved


@dataclass(frozen=True)
class PostProcessResult:
    output_path: Path
    file_size_bytes: int
    postprocess_seconds: float
    width: int
    height: int
    fps: float
    duration_seconds: float | None = None


class FfmpegPostProcessor:
    """Assemble rendered frames or intermediate clips into H.264/YUV420p MP4 files."""

    def __init__(
        self,
        ffmpeg_bin: Path | None = None,
        *,
        timeout: float = 300.0,
    ):
        self.configured_ffmpeg = ffmpeg_bin.expanduser().absolute() if ffmpeg_bin else None
        self.timeout = timeout
        self._active_process: asyncio.subprocess.Process | None = None

    def executable(self) -> Path | None:
        return discover_ffmpeg(self.configured_ffmpeg)

    def _video_filter(self, width: int, height: int) -> str:
        # Preserve aspect ratio if input differs, pad cleanly to target even dimensions,
        # and convert to yuv420p for universal browser/Qt/Android H.264 playback.
        return (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,"
            "format=yuv420p"
        )

    def write_concat_manifest(
        self,
        frames: list[Path],
        manifest_path: Path,
        *,
        fps: int,
        allowed_root: Path,
    ) -> Path:
        if not frames:
            raise VideoError("video_postprocess_failed", 502)
        duration = f"{1.0 / max(1, fps):.6f}"
        lines: list[str] = []
        validated: list[Path] = []
        for frame in frames:
            safe = _validate_confined_file(frame, allowed_root)
            validated.append(safe)
            lines.append(f"file '{_escape_concat_path(safe)}'")
            lines.append(f"duration {duration}")
        # FFmpeg concat demuxer requires repeating the final entry so its duration is respected.
        lines.append(f"file '{_escape_concat_path(validated[-1])}'")
        manifest_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return manifest_path

    def build_frames_command(
        self,
        ffmpeg: Path,
        concat_manifest: Path,
        output_path: Path,
        *,
        width: int,
        height: int,
        fps: int,
        crf: int = 23,
    ) -> list[str]:
        return [
            str(ffmpeg),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_manifest),
            "-vf",
            self._video_filter(width, height),
            "-r",
            str(fps),
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-an",
            str(output_path),
        ]

    def build_clip_command(
        self,
        ffmpeg: Path,
        clip_path: Path,
        output_path: Path,
        *,
        width: int,
        height: int,
        fps: int,
        crf: int = 23,
    ) -> list[str]:
        return [
            str(ffmpeg),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(clip_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-vf",
            self._video_filter(width, height),
            "-r",
            str(fps),
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(output_path),
        ]

    async def _terminate(self, process: asyncio.subprocess.Process | None) -> None:
        if process is None or process.returncode is not None:
            return
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(process.wait(), 3.0)
        except TimeoutError:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            with suppress(Exception):
                await process.wait()

    async def cancel_active(self) -> None:
        proc = self._active_process
        if proc is not None:
            await self._terminate(proc)

    async def probe_mp4(self, output_path: Path, ffmpeg: Path | None = None) -> dict | None:
        ffprobe = discover_ffprobe(ffmpeg)
        if ffprobe is None or not output_path.is_file():
            return None
        try:
            proc = await asyncio.create_subprocess_exec(
                str(ffprobe),
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,avg_frame_rate,duration",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                str(output_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=native_environment(),
                start_new_session=True,
            )
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), 8.0)
            finally:
                if proc.returncode is None:
                    await self._terminate(proc)
            if proc.returncode != 0:
                return None
            return json.loads(stdout.decode("utf-8", errors="replace"))
        except (OSError, TimeoutError, ValueError):
            return None

    async def assemble(
        self,
        *,
        frames: list[Path] | None = None,
        clip_path: Path | None = None,
        work_dir: Path,
        media_dir: Path,
        video_id: str,
        width: int,
        height: int,
        fps: int,
        crf: int = 23,
    ) -> PostProcessResult:
        ffmpeg = self.executable()
        if ffmpeg is None:
            raise VideoError("ffmpeg_unavailable", 503)

        if not frames and clip_path is None:
            raise VideoError("video_postprocess_failed", 502)

        if "/" in video_id or "\\" in video_id or ".." in video_id or not video_id.strip():
            raise VideoError("invalid_path", 403)

        if media_dir.is_symlink():
            raise VideoError("invalid_path", 403)
        media_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        resolved_media = media_dir.resolve()
        raw_final = resolved_media / f"{video_id}.mp4"
        raw_temp = resolved_media / f".tmp-{video_id}.mp4"
        if raw_final.is_symlink() or raw_temp.is_symlink():
            raise VideoError("invalid_path", 403)
        final_path = raw_final.resolve()
        temp_path = raw_temp.resolve()
        if not final_path.is_relative_to(resolved_media) or not temp_path.is_relative_to(
            resolved_media
        ):
            raise VideoError("invalid_path", 403)

        if frames:
            manifest = work_dir / "frames_concat.txt"
            await asyncio.to_thread(
                self.write_concat_manifest,
                frames,
                manifest,
                fps=fps,
                allowed_root=work_dir,
            )
            cmd = self.build_frames_command(
                ffmpeg, manifest, temp_path, width=width, height=height, fps=fps, crf=crf
            )
        else:
            assert clip_path is not None
            safe_clip = await asyncio.to_thread(_validate_confined_file, clip_path, work_dir)
            cmd = self.build_clip_command(
                ffmpeg, safe_clip, temp_path, width=width, height=height, fps=fps, crf=crf
            )

        started = time.monotonic()
        process: asyncio.subprocess.Process | None = None
        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=native_environment(),
                start_new_session=True,
            )
            self._active_process = process
            async with asyncio.timeout(self.timeout):
                _, stderr = await process.communicate()
            if process.returncode != 0:
                err_tail = stderr.decode("utf-8", errors="replace").strip()[-400:]
                logger.warning(
                    "ffmpeg post-processing failed (rc=%s, video_id=%s): %s",
                    process.returncode,
                    video_id,
                    err_tail,
                )
                raise VideoError("video_postprocess_failed", 502)
            if not temp_path.is_file() or temp_path.stat().st_size == 0:
                raise VideoError("video_postprocess_failed", 502)

            os.replace(temp_path, final_path)
            elapsed = round(time.monotonic() - started, 3)
            file_size = final_path.stat().st_size

            probed_w, probed_h, probed_fps, probed_dur = width, height, float(fps), None
            meta = await self.probe_mp4(final_path, ffmpeg)
            if isinstance(meta, dict):
                streams = meta.get("streams") or []
                if streams and isinstance(streams[0], dict):
                    st = streams[0]
                    if isinstance(st.get("width"), int):
                        probed_w = st["width"]
                    if isinstance(st.get("height"), int):
                        probed_h = st["height"]
                    rate = st.get("avg_frame_rate")
                    if isinstance(rate, str) and "/" in rate:
                        num, _, den = rate.partition("/")
                        with suppress(ValueError, ZeroDivisionError):
                            if float(den) > 0:
                                probed_fps = round(float(num) / float(den), 3)
                    raw_dur = st.get("duration") or (meta.get("format") or {}).get("duration")
                    if raw_dur is not None:
                        with suppress(ValueError):
                            probed_dur = round(float(raw_dur), 3)

            return PostProcessResult(
                output_path=final_path,
                file_size_bytes=file_size,
                postprocess_seconds=elapsed,
                width=probed_w,
                height=probed_h,
                fps=probed_fps,
                duration_seconds=probed_dur,
            )
        except TimeoutError:
            await self._terminate(process)
            temp_path.unlink(missing_ok=True)
            raise VideoError("engine_timeout", 504) from None
        except asyncio.CancelledError:
            await self._terminate(process)
            temp_path.unlink(missing_ok=True)
            raise
        except VideoError:
            temp_path.unlink(missing_ok=True)
            raise
        except Exception:
            await self._terminate(process)
            temp_path.unlink(missing_ok=True)
            raise VideoError("video_postprocess_failed", 502) from None
        finally:
            if self._active_process is process:
                self._active_process = None
