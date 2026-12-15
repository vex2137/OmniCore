"""Swappable video generation backends: local subprocess runners and external HTTP APIs."""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import shutil
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import quote, urljoin, urlsplit

import httpx

from omnicore.schemas import BackendInfo, Capability, ResourceUsage
from omnicore.security import validate_external_http_url
from omnicore.text import nvidia
from omnicore.text.files import FilePolicy
from omnicore.text.native import native_environment
from omnicore.text.offload import is_cuda_oom_log
from omnicore.text.types import TextError
from omnicore.video.types import (
    VideoBackendStatus,
    VideoError,
    VideoJobPhase,
    VideoParameters,
    VideoRunnerKind,
)

logger = logging.getLogger(__name__)

_STEP_RE = re.compile(r"(?:\|\s*|steps?\s*[:=]?\s*)(\d+)\s*/\s*(\d+)", re.IGNORECASE)
_BAR_FRAC_RE = re.compile(r"\b(\d+)\s*/\s*(\d+)\s*(?:-|\[|\(|it/s|s/it)", re.IGNORECASE)
_FRAME_RE = re.compile(r"\bframes?\s*[:=]?\s*(\d+)\s*/\s*(\d+)", re.IGNORECASE)
_VERSION_RE = re.compile(r"(?:version|commit)\s*[:=]?\s*([A-Za-z0-9._-]+)", re.IGNORECASE)
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

_FRAME_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".webp"})
_CLIP_EXTENSIONS = frozenset({".mp4", ".mov", ".avi", ".webm", ".mkv", ".gif"})
_MAX_EXTERNAL_CLIP_BYTES = 512 * 1024 * 1024


@dataclass(frozen=True)
class VideoProgressUpdate:
    phase: VideoJobPhase
    current_step: int = 0
    total_steps: int = 0
    current_frame: int = 0
    total_frames: int = 0
    progress: float | None = None
    peak_vram_bytes: int | None = None
    peak_ram_bytes: int | None = None


@dataclass(frozen=True)
class VideoGenerationContext:
    job_id: str
    parameters: VideoParameters
    resolved_seed: int
    model_id: str | None = None
    runner: VideoRunnerKind | None = None


@dataclass
class VideoArtifact:
    frames: list[Path] = field(default_factory=list)
    clip_path: Path | None = None
    device: str = "cpu"
    model_name: str | None = None
    model_load_seconds: float | None = None
    render_seconds: float = 0.0
    peak_vram_bytes: int | None = None
    peak_ram_bytes: int | None = None
    provider_job_id: str | None = None


VideoProgressCallback = Callable[[VideoProgressUpdate], Awaitable[None]]


class VideoBackend(Protocol):
    id: str
    kind: Literal["local", "external"]
    uses_local_gpu: bool
    loaded_model: str | None

    async def probe(self) -> VideoBackendStatus: ...

    async def generate(
        self,
        ctx: VideoGenerationContext,
        work_dir: Path,
        *,
        on_progress: VideoProgressCallback | None = None,
    ) -> VideoArtifact: ...

    async def cancel(self, job_id: str) -> None: ...

    async def unload(self) -> list[int]: ...

    async def stop(self) -> None: ...


def video_engine_candidates(
    configured_cli: Path | None = None,
    sd_cli: Path | None = None,
) -> list[Path]:
    """Bounded discovery of local video diffusion executables."""
    home = Path.home()
    data = Path(os.environ.get("XDG_DATA_HOME", str(home / ".local/share")))
    raw: list[Path | str | None] = [
        configured_cli,
        data / "omnicore/engines/video-cuda/sd-cli",
        data / "omnicore/engines/video-cuda/ltx-video",
        data / "omnicore/engines/video-cuda/wan-video",
        data / "omnicore/engines/video/sd-cli",
        data / "omnicore/engines/video/ltx-video",
        data / "omnicore/engines/video/wan-video",
        sd_cli,
        shutil.which("ltx-video"),
        shutil.which("wan-video"),
    ]
    seen: set[Path] = set()
    result: list[Path] = []
    for item in raw:
        if not item:
            continue
        path = Path(item).expanduser().absolute()
        if path not in seen:
            seen.add(path)
            result.append(path)
    return result


def is_video_runner_help(output: str) -> bool:
    """Confirm `--help` output advertises video generation flags (rejects image-only binaries)."""
    lowered = output.casefold()
    video_markers = (
        "--video-frames",
        "vid_gen",
        "--num-frames",
        "--frame-num",
        "--frames",
        "ltx-video",
        "wan2.1",
        "wan-video",
    )
    return any(marker in lowered for marker in video_markers)


def detect_runner_profile(
    executable: Path | None,
    help_text: str = "",
    configured: VideoRunnerKind = "auto",
) -> Literal["sd-cli", "ltx", "wan", "generic"]:
    if configured != "auto":
        return configured
    name = executable.name.casefold() if executable else ""
    lowered = help_text.casefold()
    if "vid_gen" in lowered or "--video-frames" in lowered or name in {"sd-cli", "sd"}:
        return "sd-cli"
    if "ltx" in name or "ltx-video" in lowered or "ltx_video" in lowered:
        return "ltx"
    if (
        "wan" in name
        or "wan2.1" in lowered
        or "--frame-num" in lowered
        or "--sample-steps" in lowered
    ):
        return "wan"
    return "generic"


def parse_video_progress_line(
    line: str,
    fallback_steps: int = 0,
    fallback_frames: int = 0,
) -> tuple[VideoJobPhase | None, int | None, int | None, int | None, int | None]:
    """Parse phase, (step, total_steps), and (frame, total_frames) from runner output."""
    cleaned = _ANSI_ESCAPE_RE.sub("", line)
    lowered = cleaned.casefold()
    phase: VideoJobPhase | None = None
    is_loading_bar = any(
        k in lowered
        for k in (
            "loading pipeline",
            "loading weights",
            "loading checkpoint",
            "loading shards",
            "fetching ",
            "downloading ",
        )
    )
    if is_loading_bar or (
        "loading" in lowered
        and any(
            k in lowered for k in ("model", "tensors", "weights", "vae", "components", "shards")
        )
    ):
        phase = "loading_model"
    elif "decoding" in lowered or "saving" in lowered or "encoding" in lowered:
        phase = "rendering"
    elif "sampling" in lowered or "generating video" in lowered or "rendering" in lowered:
        phase = "rendering"

    frame_cur: int | None = None
    frame_tot: int | None = None
    step_source = cleaned
    frame_match = _FRAME_RE.search(cleaned)
    if frame_match and not is_loading_bar:
        cur, tot = int(frame_match.group(1)), int(frame_match.group(2))
        if tot > 0 and 0 <= cur <= tot:
            frame_cur, frame_tot = cur, tot
            phase = phase or "rendering"
        # Strip matched frame counter so `_BAR_FRAC_RE` cannot misclassify it as a step count.
        step_source = cleaned[: frame_match.start()] + " " + cleaned[frame_match.end() :]

    step_cur: int | None = None
    step_tot: int | None = None
    if not is_loading_bar and phase != "loading_model":
        explicit_step = _STEP_RE.search(step_source)
        bar_step = None if explicit_step else _BAR_FRAC_RE.search(step_source)
        step_match = explicit_step or bar_step
        if step_match:
            cur, tot = int(step_match.group(1)), int(step_match.group(2))
            if tot > 0 and 0 <= cur <= tot:
                if explicit_step is not None:
                    if fallback_steps <= 0 or tot == fallback_steps or tot <= 500:
                        step_cur, step_tot = cur, tot
                        phase = phase or "rendering"
                elif fallback_steps <= 0 or tot == fallback_steps:
                    step_cur, step_tot = cur, tot
                    phase = phase or "rendering"

    if frame_cur is not None and frame_tot is None and fallback_frames > 0:
        frame_tot = fallback_frames
    return phase, step_cur, step_tot, frame_cur, frame_tot


def _proc_tree_pids(root_pid: int) -> list[int]:
    """Collect root_pid and its direct/indirect Linux child PIDs from /proc."""
    visited: list[int] = []
    queue: list[int] = [root_pid]
    seen: set[int] = {root_pid}
    while queue:
        pid = queue.pop(0)
        visited.append(pid)
        task_dir = Path(f"/proc/{pid}/task")
        if not task_dir.is_dir():
            continue
        with suppress(OSError):
            for tid_dir in task_dir.iterdir():
                children_file = tid_dir / "children"
                with suppress(OSError):
                    for tok in children_file.read_text().split():
                        if tok.isdigit():
                            child = int(tok)
                            if child not in seen:
                                seen.add(child)
                                queue.append(child)
    return visited


def sample_process_tree_ram_bytes(root_pid: int) -> int | None:
    """Return aggregate peak/resident RAM bytes across a process and its children on Linux."""
    total = 0
    found = False
    for pid in _proc_tree_pids(root_pid):
        status_path = Path(f"/proc/{pid}/status")
        with suppress(OSError, ValueError):
            vm_hwm = 0
            vm_rss = 0
            for line in status_path.read_text().splitlines():
                if line.startswith("VmHWM:"):
                    vm_hwm = int(line.split()[1]) * 1024
                elif line.startswith("VmRSS:"):
                    vm_rss = int(line.split()[1]) * 1024
            mem = max(vm_hwm, vm_rss)
            if mem > 0:
                total += mem
                found = True
    return total if found else None


def _natural_sort_key(path: Path) -> list[object]:
    return [
        int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", path.name)
    ]


def collect_work_dir_artifact(work_dir: Path) -> tuple[list[Path], Path | None]:
    """Safely collect rendered frames or an intermediate video clip from work_dir."""
    if work_dir.is_symlink() or not work_dir.is_dir():
        return [], None
    root = work_dir.resolve()
    frames_subdir_files: list[Path] = []
    other_frames: list[Path] = []
    clips: list[Path] = []

    search_dirs: list[tuple[Path, bool]] = []
    frames_sub = root / "frames"
    if frames_sub.is_dir() and not frames_sub.is_symlink():
        search_dirs.append((frames_sub, True))
    search_dirs.append((root, False))
    with suppress(OSError):
        for child in sorted(root.iterdir(), key=_natural_sort_key):
            if child == frames_sub or child.is_symlink() or not child.is_dir():
                continue
            if child.name.startswith("."):
                continue
            resolved_child = child.resolve()
            if resolved_child.is_relative_to(root):
                search_dirs.append((resolved_child, False))

    for directory, is_frames_sub in search_dirs:
        with suppress(OSError):
            for entry in sorted(directory.iterdir(), key=_natural_sort_key):
                if entry.is_symlink() or not entry.is_file():
                    continue
                resolved = entry.resolve()
                if not resolved.is_relative_to(root):
                    continue
                if resolved.stat().st_size <= 0:
                    continue
                suffix = resolved.suffix.lower()
                if suffix in _FRAME_EXTENSIONS:
                    if is_frames_sub:
                        frames_subdir_files.append(resolved)
                    else:
                        other_frames.append(resolved)
                elif suffix in _CLIP_EXTENSIONS:
                    clips.append(resolved)

    frames = frames_subdir_files or other_frames
    # Prefer an assembled clip over a lone thumbnail/preview image in root.
    if clips and len(frames) <= 1 and not frames_subdir_files:
        clips.sort(key=_natural_sort_key)
        return [], clips[0]
    if frames:
        frames.sort(key=_natural_sort_key)
        return frames, None
    if clips:
        clips.sort(key=_natural_sort_key)
        return [], clips[0]
    return [], None


class LocalSubprocessVideoBackend:
    """Local CLI video generation runner (`sd-cli`, LTX-Video, Wan2.1, or generic CLI).

    Executes inside `omnicore.text.process_guard` with process-group teardown on cancel,
    8 GB VRAM offload flags (`--offload-to-cpu`, `--clip-on-cpu`, `--vae-tiling`), and
    live VRAM + process-tree RAM sampling.
    """

    id = "local-video"
    kind: Literal["local", "external"] = "local"
    uses_local_gpu = True
    keeps_model_warm = False

    def __init__(
        self,
        cli_executable: Path | None = None,
        *,
        sd_cli_fallback: Path | None = None,
        runner: VideoRunnerKind = "auto",
        default_model: Path | None = None,
        vae_path: Path | None = None,
        t5xxl_path: Path | None = None,
        clip_l_path: Path | None = None,
        model_policy: FilePolicy | None = None,
        request_timeout: float = 1800.0,
        vram_devices_fn: Callable[[], Awaitable[list[dict]]] | None = None,
        vram_process_fn: Callable[[int], Awaitable[int | None]] | None = None,
    ):
        self.cli_executable = cli_executable.expanduser().absolute() if cli_executable else None
        self.sd_cli_fallback = sd_cli_fallback.expanduser().absolute() if sd_cli_fallback else None
        self.configured_runner: VideoRunnerKind = runner
        self.default_model = default_model.expanduser().absolute() if default_model else None
        self.vae_path = vae_path.expanduser().absolute() if vae_path else None
        self.t5xxl_path = t5xxl_path.expanduser().absolute() if t5xxl_path else None
        self.clip_l_path = clip_l_path.expanduser().absolute() if clip_l_path else None
        self.model_policy = model_policy
        self.request_timeout = request_timeout
        self._vram_devices_fn = vram_devices_fn or nvidia.devices
        self._vram_process_fn = vram_process_fn or nvidia.process_memory

        self.executable: Path | None = None
        self.runner_profile: Literal["sd-cli", "ltx", "wan", "generic"] = "generic"
        self.version: str | None = None
        self.cuda_supported: bool = False
        self.loaded_model: str | None = None
        self.process: asyncio.subprocess.Process | None = None
        self._active_job_id: str | None = None
        self._lock = asyncio.Lock()

    def _guarded_command(self, executable: Path, *arguments: str) -> list[str]:
        bootstrap = (
            [sys.executable, "--engine-guard"]
            if getattr(sys, "frozen", False)
            else [sys.executable, "-m", "omnicore.text.process_guard"]
        )
        return [*bootstrap, str(os.getpid()), str(executable), *arguments]

    async def _run_help(self, executable: Path) -> str:
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise VideoError("video_engine_unavailable", 503)
        try:
            process = await asyncio.create_subprocess_exec(
                *self._guarded_command(executable, "--help"),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=native_environment(),
                start_new_session=True,
            )
            try:
                output, _ = await asyncio.wait_for(process.communicate(), 8)
            finally:
                if process.returncode is None:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    await process.wait()
            text = output.decode("utf-8", errors="replace")[:65536]
            if any(
                marker in text.casefold()
                for marker in (
                    "cannot open shared object",
                    "error while loading shared libraries",
                    "libcuda",
                    "libcudart",
                )
            ):
                raise VideoError("cuda_runtime_unavailable", 503)
            if process.returncode != 0:
                raise VideoError("video_engine_unavailable", 503)
            if not is_video_runner_help(text):
                raise VideoError("video_engine_unavailable", 503)
            return text
        except VideoError:
            raise
        except (OSError, TimeoutError):
            raise VideoError("video_engine_unavailable", 503) from None

    async def probe(self) -> VideoBackendStatus:
        selected: Path | None = None
        selected_profile: Literal["sd-cli", "ltx", "wan", "generic"] = "generic"
        selected_version: str | None = None
        cuda_supported = False
        last_error: str | None = None

        nvidia_devs: list[dict] = []
        with suppress(Exception):
            nvidia_devs = await self._vram_devices_fn()

        for path in video_engine_candidates(self.cli_executable, self.sd_cli_fallback):
            if not path.is_file():
                continue
            try:
                help_text = await self._run_help(path)
                ver_match = _VERSION_RE.search(help_text)
                profile = detect_runner_profile(path, help_text, self.configured_runner)
                selected = path
                selected_profile = profile
                selected_version = (ver_match.group(1) if ver_match else profile)[:128]
                cuda_supported = bool(nvidia_devs) and "cpu-only" not in str(path).casefold()
                last_error = None
                break
            except VideoError as exc:
                last_error = exc.code

        self.executable = selected
        self.runner_profile = selected_profile
        self.version = selected_version
        self.cuda_supported = cuda_supported
        available = selected is not None

        info = BackendInfo(
            id=self.id,
            version=self.version,
            available=available,
            capabilities=[Capability.TEXT_TO_VIDEO] if available else [],
            resources=await self.resources(),
        )
        return VideoBackendStatus(
            id=self.id,
            kind=self.kind,
            uses_local_gpu=self.uses_local_gpu,
            available=available,
            version=self.version,
            runner=self.runner_profile if available else None,
            executable=str(selected) if selected else None,
            cuda_supported=self.cuda_supported,
            default_model=self.default_model.name if self.default_model else None,
            error_code=None if available else (last_error or "video_engine_unavailable"),
            info=info,
        )

    def _resolve_model_ref(self, model_id: str | None) -> tuple[str | None, str | None]:
        """Resolve a safe local model argument and display name without allowing arbitrary paths."""
        if model_id is not None:
            cleaned = model_id.strip()
            if not cleaned:
                pass
            elif cleaned.startswith("-") or any(ch in cleaned for ch in ("\x00", "\r", "\n")):
                raise VideoError("validation_error", 422)
            elif "/" in cleaned or "\\" in cleaned or ".." in cleaned:
                if self.model_policy is None:
                    raise VideoError("invalid_path", 403)
                try:
                    validated = self.model_policy.validate(Path(cleaned))
                    with self.model_policy.open(validated):
                        pass
                except TextError as exc:
                    raise VideoError(exc.code, exc.status, detail=exc.detail) from None
                return str(validated), validated.name
            else:
                return cleaned, cleaned
        if self.default_model is not None:
            return str(self.default_model), self.default_model.name
        return None, None

    def build_cli_args(
        self,
        params: VideoParameters,
        seed: int,
        work_dir: Path,
        *,
        runner: Literal["sd-cli", "ltx", "wan", "generic"] | None = None,
        model_ref: str | None = None,
    ) -> list[str]:
        """Build concrete CLI flags for local video diffusion runners (sd-cli / LTX / Wan2.1)."""
        profile = runner or self.runner_profile
        frames = params.resolved_frames
        offload = params.offload_to_cpu or params.low_vram
        frames_dir = work_dir / "frames"

        if profile == "sd-cli":
            args = ["-M", "vid_gen"]
            if model_ref:
                lower_ref = model_ref.casefold()
                use_split = bool(
                    self.vae_path
                    or self.t5xxl_path
                    or self.clip_l_path
                    or lower_ref.endswith(".gguf")
                    or any(tok in lower_ref for tok in ("wan", "ltx", "cogvideo"))
                )
                args += ["--diffusion-model" if use_split else "-m", model_ref]
            if self.vae_path:
                args += ["--vae", str(self.vae_path)]
            if self.t5xxl_path:
                args += ["--t5xxl", str(self.t5xxl_path)]
            if self.clip_l_path:
                args += ["--clip_l", str(self.clip_l_path)]
            args += [
                "-p",
                params.prompt,
                "-W",
                str(params.width),
                "-H",
                str(params.height),
                "--video-frames",
                str(frames),
                "--fps",
                str(params.fps),
                "--steps",
                str(params.steps),
                "--cfg-scale",
                str(params.cfg_scale),
                "-s",
                str(seed),
                "-o",
                str(frames_dir / "frame_%06d.png"),
                "-v",
            ]
            if params.negative_prompt:
                args += ["-n", params.negative_prompt]
            if offload:
                args.append("--offload-to-cpu")
            if params.clip_on_cpu:
                args.append("--clip-on-cpu")
            if params.vae_tiling:
                args.append("--vae-tiling")
            return args

        if profile == "ltx":
            args = []
            if model_ref:
                args += ["--model", model_ref]
            if self.vae_path:
                args += ["--vae", str(self.vae_path)]
            if self.t5xxl_path:
                args += ["--t5xxl", str(self.t5xxl_path)]
            args += [
                "--prompt",
                params.prompt,
                "--width",
                str(params.width),
                "--height",
                str(params.height),
                "--num-frames",
                str(frames),
                "--fps",
                str(params.fps),
                "--steps",
                str(params.steps),
                "--cfg-scale",
                str(params.cfg_scale),
                "--seed",
                str(seed),
                "--output-dir",
                str(work_dir),
            ]
            if params.negative_prompt:
                args += ["--negative-prompt", params.negative_prompt]
            if offload:
                args.append("--offload-to-cpu")
            if params.clip_on_cpu:
                args.append("--clip-on-cpu")
            if params.vae_tiling:
                args.append("--vae-tiling")
            return args

        if profile == "wan":
            args = []
            if model_ref:
                flag = "--ckpt-dir" if Path(model_ref).is_dir() else "--model"
                args += [flag, model_ref]
            if self.vae_path:
                args += ["--vae", str(self.vae_path)]
            if self.t5xxl_path:
                args += ["--t5xxl", str(self.t5xxl_path)]
            args += [
                "--prompt",
                params.prompt,
                "--size",
                f"{params.width}*{params.height}",
                "--frame-num",
                str(frames),
                "--fps",
                str(params.fps),
                "--sample-steps",
                str(params.steps),
                "--sample-guide-scale",
                str(params.cfg_scale),
                "--base-seed",
                str(seed),
                "--save-file",
                str(work_dir / "clip.mp4"),
            ]
            if params.negative_prompt:
                args += ["--negative-prompt", params.negative_prompt]
            if offload:
                args.append("--offload-to-cpu")
            if params.clip_on_cpu:
                args.append("--clip-on-cpu")
            if params.vae_tiling:
                args.append("--vae-tiling")
            return args

        # Generic local CLI profile
        args = []
        if model_ref:
            args += ["--model", model_ref]
        args += [
            "--prompt",
            params.prompt,
            "--width",
            str(params.width),
            "--height",
            str(params.height),
            "--frames",
            str(frames),
            "--fps",
            str(params.fps),
            "--steps",
            str(params.steps),
            "--cfg-scale",
            str(params.cfg_scale),
            "--seed",
            str(seed),
            "--output-dir",
            str(work_dir),
        ]
        if params.negative_prompt:
            args += ["--negative-prompt", params.negative_prompt]
        if offload:
            args.append("--offload-to-cpu")
        if params.clip_on_cpu:
            args.append("--clip-on-cpu")
        if params.vae_tiling:
            args.append("--vae-tiling")
        return args

    async def generate(
        self,
        ctx: VideoGenerationContext,
        work_dir: Path,
        *,
        on_progress: VideoProgressCallback | None = None,
    ) -> VideoArtifact:
        async with self._lock:
            if self.executable is None:
                status = await self.probe()
                if not status.available or self.executable is None:
                    raise VideoError("video_engine_unavailable", 503)

            params = ctx.parameters
            if params.device == "cuda" and not self.cuda_supported:
                raise VideoError("gpu_unavailable", 422)

            model_ref, model_name = self._resolve_model_ref(ctx.model_id)
            effective_runner: Literal["sd-cli", "ltx", "wan", "generic"] = (
                ctx.runner if ctx.runner and ctx.runner != "auto" else self.runner_profile
            )

            frames_dir = work_dir / "frames"
            frames_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            args = self.build_cli_args(
                params,
                ctx.resolved_seed,
                work_dir,
                runner=effective_runner,
                model_ref=model_ref,
            )

            env = native_environment()
            if params.device == "cpu":
                env["CUDA_VISIBLE_DEVICES"] = ""
            execution_device = (
                "cpu" if params.device == "cpu" or not self.cuda_supported else "CUDA0"
            )

            started = time.monotonic()
            load_done_at: float | None = None
            peak_vram: int | None = None
            peak_ram: int | None = None
            stderr_tail: list[str] = []
            stop_monitor = asyncio.Event()

            self.loaded_model = model_name or self.executable.name
            self._active_job_id = ctx.job_id
            process = await asyncio.create_subprocess_exec(
                *self._guarded_command(self.executable, *args),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )
            self.process = process

            async def _monitor_resources() -> None:
                nonlocal peak_vram, peak_ram
                while not stop_monitor.is_set() and process.returncode is None:
                    ram = await asyncio.to_thread(sample_process_tree_ram_bytes, process.pid)
                    if isinstance(ram, int) and ram > 0:
                        if peak_ram is None or ram > peak_ram:
                            peak_ram = ram
                    if execution_device.startswith("CUDA"):
                        proc_mem = None
                        with suppress(Exception):
                            for pid in await asyncio.to_thread(_proc_tree_pids, process.pid):
                                mem = await self._vram_process_fn(pid)
                                if isinstance(mem, int) and mem > 0:
                                    proc_mem = (proc_mem or 0) + mem
                        if proc_mem is None:
                            with suppress(Exception):
                                devs = await self._vram_devices_fn()
                                if devs:
                                    primary = max(devs, key=lambda d: d.get("total_bytes", 0))
                                    used = max(0, primary["total_bytes"] - primary["free_bytes"])
                                    if used > 0:
                                        proc_mem = used
                        if isinstance(proc_mem, int) and proc_mem > 0:
                            if peak_vram is None or proc_mem > peak_vram:
                                peak_vram = proc_mem
                    with suppress(TimeoutError):
                        await asyncio.wait_for(stop_monitor.wait(), timeout=0.25)

            monitor_task = asyncio.create_task(_monitor_resources())

            try:
                assert process.stdout is not None
                total_steps = params.steps
                total_frames = params.resolved_frames
                current_step = 0
                current_frame = 0
                current_phase: VideoJobPhase = "loading_model"

                if on_progress:
                    await on_progress(
                        VideoProgressUpdate(
                            phase="loading_model",
                            current_step=0,
                            total_steps=total_steps,
                            current_frame=0,
                            total_frames=total_frames,
                            peak_vram_bytes=peak_vram,
                            peak_ram_bytes=peak_ram,
                        )
                    )

                async def _handle_line(raw_line: bytes) -> None:
                    nonlocal load_done_at, current_phase, current_step, total_steps
                    nonlocal current_frame, total_frames
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        return
                    stderr_tail.append(line)
                    if len(stderr_tail) > 80:
                        stderr_tail.pop(0)
                    phase, step, st_tot, frame, fr_tot = parse_video_progress_line(
                        line, params.steps, params.resolved_frames
                    )
                    changed = False
                    if phase and phase != current_phase:
                        if current_phase == "loading_model" and phase != "loading_model":
                            load_done_at = time.monotonic()
                        current_phase = phase
                        changed = True
                    if step is not None and st_tot is not None:
                        if load_done_at is None:
                            load_done_at = time.monotonic()
                        if step != current_step or st_tot != total_steps:
                            current_step, total_steps = step, st_tot
                            changed = True
                    if frame is not None and fr_tot is not None:
                        if load_done_at is None:
                            load_done_at = time.monotonic()
                        if frame != current_frame or fr_tot != total_frames:
                            current_frame, total_frames = frame, fr_tot
                            changed = True
                    if changed and on_progress:
                        await on_progress(
                            VideoProgressUpdate(
                                phase=current_phase,
                                current_step=current_step,
                                total_steps=total_steps,
                                current_frame=current_frame,
                                total_frames=total_frames,
                                peak_vram_bytes=peak_vram,
                                peak_ram_bytes=peak_ram,
                            )
                        )

                async with asyncio.timeout(self.request_timeout):
                    buffer = bytearray()
                    while True:
                        chunk = await process.stdout.read(256)
                        if not chunk:
                            break
                        buffer.extend(chunk)
                        while True:
                            nl = buffer.find(b"\n")
                            cr = buffer.find(b"\r")
                            indices = [i for i in (nl, cr) if i != -1]
                            if not indices:
                                break
                            split_at = min(indices)
                            raw_line = bytes(buffer[:split_at])
                            del buffer[: split_at + 1]
                            await _handle_line(raw_line)
                    if buffer:
                        await _handle_line(bytes(buffer))
                        buffer.clear()

                    rc = await process.wait()

                if rc != 0:
                    combined = "\n".join(stderr_tail)
                    if is_cuda_oom_log(combined):
                        raise VideoError("out_of_memory", 503)
                    raise VideoError("video_generation_failed", 502)

                frames, clip_path = await asyncio.to_thread(collect_work_dir_artifact, work_dir)
                if not frames and clip_path is None:
                    raise VideoError("video_generation_failed", 502)

                elapsed = round(time.monotonic() - started, 3)
                load_sec = round(load_done_at - started, 3) if load_done_at is not None else None
                return VideoArtifact(
                    frames=frames,
                    clip_path=clip_path,
                    device=execution_device,
                    model_name=model_name or self.executable.name,
                    model_load_seconds=load_sec,
                    render_seconds=elapsed,
                    peak_vram_bytes=peak_vram,
                    peak_ram_bytes=peak_ram,
                )
            except TimeoutError:
                await self._terminate_process(process)
                raise VideoError("engine_timeout", 504) from None
            except asyncio.CancelledError:
                await self._terminate_process(process)
                raise
            except BaseException:
                await self._terminate_process(process)
                raise
            finally:
                stop_monitor.set()
                monitor_task.cancel()
                await asyncio.gather(monitor_task, return_exceptions=True)
                if self.process is process:
                    self.process = None
                if self._active_job_id == ctx.job_id:
                    self._active_job_id = None
                if not self.keeps_model_warm:
                    self.loaded_model = None

    async def _terminate_process(self, process: asyncio.subprocess.Process | None) -> None:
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

    async def cancel(self, job_id: str) -> None:
        if self._active_job_id == job_id and self.process is not None:
            await self._terminate_process(self.process)

    async def unload(self) -> list[int]:
        pids: list[int] = []
        proc = self.process
        if proc is not None and proc.returncode is None:
            pids.append(proc.pid)
            await self._terminate_process(proc)
        self.process = None
        self.loaded_model = None
        self._active_job_id = None
        return pids

    async def resources(self) -> ResourceUsage:
        proc = self.process
        if proc and proc.returncode is None:
            ram = await asyncio.to_thread(sample_process_tree_ram_bytes, proc.pid)
            vram = None
            if self.cuda_supported:
                with suppress(Exception):
                    total_vram = 0
                    for pid in await asyncio.to_thread(_proc_tree_pids, proc.pid):
                        mem = await self._vram_process_fn(pid)
                        if isinstance(mem, int) and mem > 0:
                            total_vram += mem
                    vram = total_vram if total_vram > 0 else None
            return ResourceUsage(ram_bytes=ram, vram_bytes=vram)
        return ResourceUsage()

    async def stop(self) -> None:
        await self.unload()


def validate_external_video_url(
    raw_url: str,
    *,
    allow_private_network: bool = False,
    resolve_dns: bool = False,
) -> str:
    """Validate an external video endpoint URL and block SSRF targets (metadata/link-local/etc.)."""
    cleaned, err_kind, status = validate_external_http_url(
        raw_url,
        allow_private_network=allow_private_network,
        resolve_dns=resolve_dns,
    )
    if err_kind == "dns":
        raise VideoError("video_engine_unavailable", status)
    if err_kind is not None or cleaned is None:
        raise VideoError("video_invalid_endpoint", status)
    return cleaned


class ExternalHttpVideoBackend:
    """Swappable external HTTP video API provider.

    Explicitly marks `uses_local_gpu = False` so remote generation jobs NEVER acquire
    `VRAMOrchestrator` or evict loaded local LLM / Image models from local VRAM.
    """

    id = "external-http"
    kind: Literal["local", "external"] = "external"
    uses_local_gpu = False

    def __init__(
        self,
        endpoint_url: str | None = None,
        *,
        api_key: str | None = None,
        backend_id: str = "external-http",
        allow_private_network: bool = False,
        poll_interval: float = 1.0,
        request_timeout: float = 1800.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.id = backend_id
        self.allow_private_network = allow_private_network
        self.endpoint_url = (
            validate_external_video_url(
                endpoint_url,
                allow_private_network=allow_private_network,
                resolve_dns=False,
            )
            if endpoint_url
            else None
        )
        self._api_key = api_key
        self.poll_interval = max(0.05, float(poll_interval))
        self.request_timeout = request_timeout
        self._transport = transport
        self.loaded_model: str | None = None
        self._remote_jobs: dict[str, str] = {}

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _client(self, timeout: float | httpx.Timeout = 30.0) -> httpx.AsyncClient:
        kwargs: dict[str, object] = {
            "timeout": timeout,
            "follow_redirects": False,
            "trust_env": False,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.AsyncClient(**kwargs)

    async def probe(self) -> VideoBackendStatus:
        if not self.endpoint_url:
            info = BackendInfo(id=self.id, available=False)
            return VideoBackendStatus(
                id=self.id,
                kind=self.kind,
                uses_local_gpu=False,
                available=False,
                error_code="video_engine_unavailable",
                info=info,
            )
        version: str | None = None
        available = False
        error_code: str | None = None
        try:
            await asyncio.to_thread(
                validate_external_video_url,
                self.endpoint_url,
                allow_private_network=self.allow_private_network,
                resolve_dns=self._transport is None,
            )
            async with self._client(timeout=5.0) as client:
                resp = await client.get(f"{self.endpoint_url}/health", headers=self._headers())
            if 200 <= resp.status_code < 300:
                available = True
                with suppress(ValueError):
                    body = resp.json()
                    if isinstance(body, dict) and isinstance(body.get("version"), str):
                        version = body["version"][:128]
            else:
                error_code = "video_engine_unavailable"
        except VideoError as exc:
            error_code = exc.code
        except httpx.HTTPError:
            error_code = "video_engine_unavailable"

        info = BackendInfo(
            id=self.id,
            version=version,
            available=available,
            capabilities=[Capability.TEXT_TO_VIDEO] if available else [],
        )
        return VideoBackendStatus(
            id=self.id,
            kind=self.kind,
            uses_local_gpu=False,
            available=available,
            version=version,
            endpoint=self.endpoint_url,
            cuda_supported=False,
            error_code=error_code,
            info=info,
        )

    def _validate_download_url(self, raw_url: str) -> str:
        assert self.endpoint_url is not None
        resolved = urljoin(f"{self.endpoint_url}/", raw_url)
        base = urlsplit(self.endpoint_url)
        target = urlsplit(resolved)
        if target.scheme not in {"http", "https"} or not target.netloc:
            raise VideoError("video_generation_failed", 502)
        # Keep downloads confined to the configured external provider origin so bearer credentials
        # cannot be exfiltrated to third-party hosts.
        if (target.scheme, target.netloc) != (base.scheme, base.netloc):
            raise VideoError("download_redirect_denied", 502)
        return resolved

    async def _materialize_payload(
        self,
        client: httpx.AsyncClient,
        payload: dict,
        work_dir: Path,
    ) -> tuple[list[Path], Path | None]:
        frames_b64 = payload.get("frames_base64")
        if isinstance(frames_b64, list) and frames_b64:
            frames_dir = work_dir / "frames"
            frames_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            written: list[Path] = []
            total_bytes = 0
            for idx, item in enumerate(frames_b64):
                if not isinstance(item, str) or not item.strip():
                    raise VideoError("video_generation_failed", 502)
                raw = base64.b64decode(item, validate=True)
                if not raw:
                    raise VideoError("video_generation_failed", 502)
                total_bytes += len(raw)
                if total_bytes > _MAX_EXTERNAL_CLIP_BYTES:
                    raise VideoError("video_generation_failed", 502)
                frame_path = frames_dir / f"frame_{idx:06d}.png"
                await asyncio.to_thread(frame_path.write_bytes, raw)
                written.append(frame_path)
            if written:
                return written, None

        clip_b64 = payload.get("clip_base64")
        if isinstance(clip_b64, str) and clip_b64:
            raw = base64.b64decode(clip_b64, validate=True)
            if not raw or len(raw) > _MAX_EXTERNAL_CLIP_BYTES:
                raise VideoError("video_generation_failed", 502)
            clip_path = work_dir / "remote_clip.mp4"
            await asyncio.to_thread(clip_path.write_bytes, raw)
            return [], clip_path

        clip_url = payload.get("clip_url")
        if isinstance(clip_url, str) and clip_url:
            target = self._validate_download_url(clip_url)
            clip_path = work_dir / "remote_clip.mp4"
            total_bytes = 0
            async with client.stream("GET", target, headers=self._headers()) as resp:
                if resp.status_code != 200:
                    raise VideoError("video_generation_failed", 502)
                with clip_path.open("wb") as handle:
                    async for chunk in resp.aiter_bytes(65_536):
                        total_bytes += len(chunk)
                        if total_bytes > _MAX_EXTERNAL_CLIP_BYTES:
                            raise VideoError("video_generation_failed", 502)
                        handle.write(chunk)
            if total_bytes <= 0:
                raise VideoError("video_generation_failed", 502)
            return [], clip_path

        raise VideoError("video_generation_failed", 502)

    async def generate(
        self,
        ctx: VideoGenerationContext,
        work_dir: Path,
        *,
        on_progress: VideoProgressCallback | None = None,
    ) -> VideoArtifact:
        if not self.endpoint_url:
            raise VideoError("video_engine_unavailable", 503)
        await asyncio.to_thread(
            validate_external_video_url,
            self.endpoint_url,
            allow_private_network=self.allow_private_network,
            resolve_dns=self._transport is None,
        )

        started = time.monotonic()
        params = ctx.parameters
        body = {
            "prompt": params.prompt,
            "negative_prompt": params.negative_prompt,
            "width": params.width,
            "height": params.height,
            "fps": params.fps,
            "num_frames": params.resolved_frames,
            "duration_seconds": params.duration_seconds,
            "steps": params.steps,
            "cfg_scale": params.cfg_scale,
            "seed": ctx.resolved_seed,
            "model_id": ctx.model_id,
        }

        remote_job_id: str | None = None
        http_timeout = httpx.Timeout(
            connect=15.0,
            read=self.request_timeout,
            write=30.0,
            pool=15.0,
        )
        try:
            async with self._client(timeout=http_timeout) as client:
                async with asyncio.timeout(self.request_timeout):
                    resp = await client.post(
                        f"{self.endpoint_url}/generations",
                        json=body,
                        headers=self._headers(),
                    )
                    if resp.status_code >= 400:
                        raise VideoError("video_generation_failed", 502)
                    data = resp.json()
                    if not isinstance(data, dict):
                        raise VideoError("video_generation_failed", 502)

                    remote_job_id = str(data.get("id") or data.get("job_id") or "") or None
                    if remote_job_id:
                        self._remote_jobs[ctx.job_id] = remote_job_id

                    status = str(data.get("state") or data.get("status") or "completed").lower()
                    while status in {"queued", "pending", "running", "processing"}:
                        if on_progress:
                            prog_val = data.get("progress")
                            await on_progress(
                                VideoProgressUpdate(
                                    phase="rendering",
                                    current_step=int(data.get("current_step") or 0),
                                    total_steps=int(data.get("total_steps") or params.steps),
                                    current_frame=int(data.get("current_frame") or 0),
                                    total_frames=int(
                                        data.get("total_frames") or params.resolved_frames
                                    ),
                                    progress=float(prog_val)
                                    if isinstance(prog_val, (int, float))
                                    else None,
                                )
                            )
                        if not remote_job_id:
                            raise VideoError("video_generation_failed", 502)
                        await asyncio.sleep(self.poll_interval)
                        poll = await client.get(
                            f"{self.endpoint_url}/generations/{quote(remote_job_id, safe='')}",
                            headers=self._headers(),
                        )
                        if poll.status_code >= 400:
                            raise VideoError("video_generation_failed", 502)
                        data = poll.json()
                        if not isinstance(data, dict):
                            raise VideoError("video_generation_failed", 502)
                        status = str(data.get("state") or data.get("status") or "").lower()

                    if status not in {"completed", "succeeded", "done", "ok"}:
                        if str(data.get("error_code") or "").lower() == "out_of_memory":
                            raise VideoError("out_of_memory", 503)
                        raise VideoError("video_generation_failed", 502)

                    frames, clip_path = await self._materialize_payload(client, data, work_dir)
                    elapsed = round(time.monotonic() - started, 3)
                    return VideoArtifact(
                        frames=frames,
                        clip_path=clip_path,
                        device="external",
                        model_name=str(data.get("model_name") or ctx.model_id or self.id),
                        render_seconds=elapsed,
                        provider_job_id=remote_job_id,
                    )
        except TimeoutError:
            await self.cancel(ctx.job_id)
            raise VideoError("engine_timeout", 504) from None
        except asyncio.CancelledError:
            await self.cancel(ctx.job_id)
            raise
        except VideoError:
            raise
        except (httpx.HTTPError, ValueError):
            raise VideoError("video_generation_failed", 502) from None
        finally:
            self._remote_jobs.pop(ctx.job_id, None)

    async def cancel(self, job_id: str) -> None:
        remote_id = self._remote_jobs.pop(job_id, None)
        if not remote_id or not self.endpoint_url:
            return
        with suppress(Exception):
            async with self._client(timeout=5.0) as client:
                await client.post(
                    f"{self.endpoint_url}/generations/{quote(remote_id, safe='')}/cancel",
                    headers=self._headers(),
                )

    async def unload(self) -> list[int]:
        return []

    async def stop(self) -> None:
        for job_id in list(self._remote_jobs):
            await self.cancel(job_id)


class VideoBackendRegistry:
    """Registry of swappable local and external video backends."""

    def __init__(self) -> None:
        self._backends: dict[str, VideoBackend] = {}

    def register(self, backend: VideoBackend, *, replace: bool = False) -> None:
        if backend.id in self._backends and not replace:
            raise ValueError(f"Duplicate video backend ID: {backend.id}")
        self._backends[backend.id] = backend

    def unregister(self, backend_id: str) -> VideoBackend | None:
        return self._backends.pop(backend_id, None)

    def get(self, backend_id: str) -> VideoBackend:
        backend = self._backends.get(backend_id)
        if backend is None:
            raise VideoError("video_backend_not_found", 404)
        return backend

    def all(self) -> list[VideoBackend]:
        return list(self._backends.values())

    async def probe_all(self) -> list[VideoBackendStatus]:
        statuses: list[VideoBackendStatus] = []
        for backend in self._backends.values():
            statuses.append(await backend.probe())
        return statuses

    async def resolve(self, backend_id: str | None = None) -> VideoBackend:
        if backend_id is not None:
            backend = self.get(backend_id)
            status = await backend.probe()
            if not status.available:
                raise VideoError(status.error_code or "video_engine_unavailable", 503)
            return backend
        for backend in self._backends.values():
            status = await backend.probe()
            if status.available:
                return backend
        raise VideoError("video_engine_unavailable", 503)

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
