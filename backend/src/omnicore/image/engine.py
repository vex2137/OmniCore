"""stable-diffusion.cpp subprocess engine with real-time progress, CUDA support, and cancellation.

Why stable-diffusion.cpp:
- OmniCore v1.0.0 uses a zero-PyTorch Python 3.12 backend (FastAPI + uvicorn + httpx + pydantic)
  with native C++/GGML subprocess execution (`llama.cpp` via `omnicore.text.process_guard`).
- `stable-diffusion.cpp` matches this architecture cleanly: minimal dependency footprint,
  native CUDA + GGUF/safetensors support, low VRAM flags (`--vae-tiling`, `--clip-on-cpu`,
  `--offload-to-cpu`) tailored for 8 GB VRAM GPUs (RTX 4060), and deterministic process-group
  termination on cancel/unload.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from omnicore.image.types import (
    ImageEngineCandidate,
    ImageError,
    ImageModelRecord,
    ImageParameters,
)
from omnicore.schemas import BackendInfo, Capability, ResourceUsage
from omnicore.text import nvidia
from omnicore.text.native import native_environment
from omnicore.text.offload import is_cuda_oom_log
from omnicore.video.backends import _proc_tree_pids, sample_process_tree_ram_bytes

# Regexes to parse stable-diffusion.cpp progress output (e.g. `|====> | 5/20 - 1.2s/it`).
_STEP_RE = re.compile(r"(?:\|\s*|step\s+)(\d+)\s*/\s*(\d+)", re.IGNORECASE)
_BAR_FRAC_RE = re.compile(r"\b(\d+)\s*/\s*(\d+)\s*(?:-|\[|\(|it/s|s/it)", re.IGNORECASE)
_VERSION_RE = re.compile(r"(?:version|commit)\s*[:=]?\s*([A-Za-z0-9._-]+)", re.IGNORECASE)


def image_engine_candidates(
    configured_cli: Path | None = None, configured_server: Path | None = None
) -> list[tuple[Path, str]]:
    """Bounded discovery of stable-diffusion.cpp executables (never matches Rust `sd`)."""
    home = Path.home()
    data = Path(os.environ.get("XDG_DATA_HOME", str(home / ".local/share")))
    raw: list[tuple[Path | str | None, str]] = [
        (configured_server, "server"),
        (configured_cli, "cli"),
        (data / "omnicore/engines/sd-cuda/sd-cli", "cli"),
        (data / "omnicore/engines/sd-cuda/sd", "cli"),
        (data / "omnicore/engines/sd/sd-cli", "cli"),
        (data / "omnicore/engines/sd/sd", "cli"),
        (home / "stable-diffusion.cpp/build-cuda/bin/sd-cli", "cli"),
        (home / "stable-diffusion.cpp/build-cuda/bin/sd", "cli"),
        (home / "stable-diffusion.cpp/build/bin/sd-cli", "cli"),
        (home / "stable-diffusion.cpp/build/bin/sd", "cli"),
        (home / ".local/bin/sd-cli", "cli"),
        (shutil.which("sd-cli"), "cli"),
        (shutil.which("stable-diffusion"), "cli"),
        (Path("/usr/local/bin/sd-cli"), "cli"),
        (Path("/usr/bin/sd-cli"), "cli"),
    ]
    seen: set[Path] = set()
    result: list[tuple[Path, str]] = []
    for candidate, mode in raw:
        if not candidate:
            continue
        path = Path(candidate).absolute()
        if path not in seen:
            seen.add(path)
            result.append((path, mode))
    return result


def is_stable_diffusion_help(output: str) -> bool:
    """Verify `--help` output actually belongs to stable-diffusion.cpp (rejects Rust `sd`)."""
    lowered = output.casefold()
    markers = ("--cfg-scale", "--sampling-method", "--diffusion-model", "--steps", "--vae-tiling")
    hits = sum(1 for marker in markers if marker in lowered)
    return hits >= 2


def parse_progress_line(
    line: str, fallback_total: int = 0
) -> tuple[str | None, int | None, int | None]:
    """Parse phase and (current_step, total_steps) from stable-diffusion.cpp output."""
    lowered = line.casefold()
    phase: str | None = None
    if "loading" in lowered and any(k in lowered for k in ("model", "tensors", "weights")):
        phase = "loading_model"
    elif "decoding" in lowered and any(k in lowered for k in ("vae", "latent", "first stage")):
        phase = "decoding"
    elif "sampling" in lowered or "generating image" in lowered:
        phase = "running"

    match = _STEP_RE.search(line) or _BAR_FRAC_RE.search(line)
    if match:
        current = int(match.group(1))
        total = int(match.group(2))
        if total > 0 and 0 <= current <= total:
            if fallback_total <= 0 or total == fallback_total or total <= 500:
                return phase or "running", current, total
    return phase, None, None


@dataclass
class ImageRunResult:
    output_path: Path
    generation_seconds: float
    model_load_seconds: float | None
    peak_vram_bytes: int | None
    device: str


ProgressCallback = Callable[[str, int, int, int | None], Awaitable[None]]


class StableDiffusionEngine:
    id = "stable-diffusion.cpp"

    def __init__(
        self,
        cli_executable: Path | None = None,
        *,
        server_executable: Path | None = None,
        request_timeout: float = 600.0,
        vram_devices_fn: Callable[[], Awaitable[list[dict]]] | None = None,
        vram_process_fn: Callable[[int], Awaitable[int | None]] | None = None,
    ):
        self.cli_executable = cli_executable.absolute() if cli_executable else None
        self.server_executable = server_executable.absolute() if server_executable else None
        self.request_timeout = request_timeout
        self._vram_devices_fn = vram_devices_fn or nvidia.devices
        self._vram_process_fn = vram_process_fn or nvidia.process_memory

        self.executable: Path | None = None
        self.mode: str | None = None
        self.version: str | None = None
        self.cuda_supported: bool = False
        self.candidates: list[ImageEngineCandidate] = []
        self.loaded_model: str | None = None
        self.process: asyncio.subprocess.Process | None = None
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
            raise ImageError("image_engine_unavailable", 503)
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
                raise ImageError("cuda_runtime_unavailable", 503)
            if not is_stable_diffusion_help(text):
                raise ImageError("image_engine_unavailable", 503)
            return text
        except ImageError:
            raise
        except (OSError, TimeoutError):
            raise ImageError("image_engine_unavailable", 503) from None

    async def probe(self) -> BackendInfo:
        found_candidates: list[ImageEngineCandidate] = []
        selected_path: Path | None = None
        selected_mode: str | None = None
        selected_version: str | None = None
        cuda_supported = False

        nvidia_devs = []
        with suppress(Exception):
            nvidia_devs = await self._vram_devices_fn()

        for path, mode in image_engine_candidates(self.cli_executable, self.server_executable):
            if not path.is_file():
                continue
            try:
                help_text = await self._run_help(path)
                # A server-only binary cannot handle the one-shot argv contract.
                if mode == "server" and not (
                    "--steps" in help_text
                    and re.search(r"(?<!\S)(?:-o|--output)(?=[\s,=]|$)", help_text)
                ):
                    raise ImageError("image_cli_unsupported", 422)
                ver_match = _VERSION_RE.search(help_text)
                version = ver_match.group(1) if ver_match else "stable-diffusion.cpp"
                # Heuristic for CUDA build: binary path mentions cuda or NVIDIA driver present
                # and binary loaded cleanly without CPU-only tag.
                has_cuda = bool(nvidia_devs) and "cpu-only" not in str(path).casefold()
                found_candidates.append(
                    ImageEngineCandidate(
                        path=str(path),
                        mode=mode,
                        available=True,
                        version=version[:128],
                        cuda_supported=has_cuda,
                    )
                )
                if selected_path is None:
                    selected_path = path
                    selected_mode = mode
                    selected_version = version[:128]
                    cuda_supported = has_cuda
            except ImageError as exc:
                found_candidates.append(
                    ImageEngineCandidate(
                        path=str(path),
                        mode=mode,
                        available=False,
                        cuda_supported=False,
                        error_code=exc.code,
                    )
                )

        self.candidates = found_candidates
        self.executable = selected_path
        self.mode = selected_mode
        self.version = selected_version
        self.cuda_supported = cuda_supported
        return BackendInfo(
            id=self.id,
            version=self.version,
            available=selected_path is not None,
            capabilities=[Capability.TEXT_TO_IMAGE] if selected_path is not None else [],
            resources=await self.resources(),
        )

    def build_cli_args(
        self,
        model: ImageModelRecord,
        model_path: Path,
        params: ImageParameters,
        seed: int,
        output_path: Path,
    ) -> list[str]:
        args: list[str] = []
        # Multi-component models (FLUX.1/FLUX.2-klein/Z-Image/SD3 GGUF) use --diffusion-model
        use_split = bool(
            model.use_diffusion_model
            or model.llm_path
            or model.t5xxl_path
            or model.clip_l_path
            or model.architecture in {"flux2", "z-image"}
            or (model.format == "gguf" and model.architecture in {"flux", "sd3"})
        )
        if use_split:
            args += ["--diffusion-model", str(model_path)]
        else:
            args += ["-m", str(model_path)]
        if model.vae_path:
            args += ["--vae", model.vae_path]
        if model.llm_path:
            args += ["--llm", model.llm_path]
        if model.t5xxl_path:
            args += ["--t5xxl", model.t5xxl_path]
        if model.clip_l_path:
            args += ["--clip_l", model.clip_l_path]
        args += [
            "-p",
            params.prompt,
            "-W",
            str(params.width),
            "-H",
            str(params.height),
            "--steps",
            str(params.steps),
            "--cfg-scale",
            str(params.cfg_scale),
            "-s",
            str(seed),
            "--sampling-method",
            params.sampler,
            "-o",
            str(output_path),
            "-v",
        ]
        if params.negative_prompt:
            args += ["-n", params.negative_prompt]
        if params.vae_tiling:
            args.append("--vae-tiling")
        if params.clip_on_cpu:
            args.append("--clip-on-cpu")
        if params.offload_to_cpu:
            args.append("--offload-to-cpu")
        return args

    async def generate(
        self,
        model: ImageModelRecord,
        model_path: Path,
        params: ImageParameters,
        seed: int,
        output_path: Path,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> ImageRunResult:
        """Execute image generation via stable-diffusion.cpp with progress and VRAM tracking."""
        async with self._lock:
            if self.executable is None:
                info = await self.probe()
                if not info.available or self.executable is None:
                    raise ImageError("image_engine_unavailable", 503)

            args = self.build_cli_args(model, model_path, params, seed, output_path)
            env = native_environment()
            if params.device == "cpu":
                env["CUDA_VISIBLE_DEVICES"] = ""
            execution_device = (
                "cpu" if params.device == "cpu" or not self.cuda_supported else "CUDA0"
            )
            if params.device == "cuda" and not self.cuda_supported:
                raise ImageError("gpu_unavailable", 422)

            started = time.monotonic()
            load_done_at: float | None = None
            peak_vram: int | None = None
            stderr_tail: list[str] = []
            stop_monitor = asyncio.Event()
            monitor_task: asyncio.Task | None = None

            process = await asyncio.create_subprocess_exec(
                *self._guarded_command(self.executable, *args),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )
            self.process = process
            self.loaded_model = model.name

            async def _monitor_vram() -> None:
                nonlocal peak_vram
                while not stop_monitor.is_set() and process.returncode is None:
                    proc_mem = None
                    with suppress(Exception):
                        proc_mem = await self._vram_process_fn(process.pid)
                    if proc_mem is None and execution_device.startswith("CUDA"):
                        # Child of process_guard holds CUDA context; use GPU used memory fallback.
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
                        await asyncio.wait_for(stop_monitor.wait(), timeout=0.35)

            if execution_device.startswith("CUDA"):
                monitor_task = asyncio.create_task(_monitor_vram())

            try:
                assert process.stdout is not None
                if on_progress:
                    await on_progress("loading_model", 0, params.steps, peak_vram)

                current_step = 0
                total_steps = params.steps
                current_phase = "loading_model"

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
                            line = raw_line.decode("utf-8", errors="replace").strip()
                            if not line:
                                continue
                            stderr_tail.append(line)
                            if len(stderr_tail) > 80:
                                stderr_tail.pop(0)
                            phase, step, total = parse_progress_line(line, params.steps)
                            changed = False
                            if phase and phase != current_phase:
                                if current_phase == "loading_model" and phase != "loading_model":
                                    load_done_at = time.monotonic()
                                current_phase = phase
                                changed = True
                            if step is not None and total is not None:
                                if load_done_at is None:
                                    load_done_at = time.monotonic()
                                if step != current_step or total != total_steps:
                                    current_step, total_steps = step, total
                                    changed = True
                            if changed and on_progress:
                                await on_progress(
                                    current_phase, current_step, total_steps, peak_vram
                                )

                    rc = await process.wait()

                if rc != 0:
                    combined = "\n".join(stderr_tail)
                    if is_cuda_oom_log(combined):
                        raise ImageError("out_of_memory", 503)
                    raise ImageError("image_generation_failed", 502)

                if not output_path.is_file() or output_path.stat().st_size == 0:
                    raise ImageError("image_generation_failed", 502)

                elapsed = round(time.monotonic() - started, 3)
                load_sec = round(load_done_at - started, 3) if load_done_at is not None else None
                return ImageRunResult(
                    output_path=output_path,
                    generation_seconds=elapsed,
                    model_load_seconds=load_sec,
                    peak_vram_bytes=peak_vram,
                    device=execution_device,
                )
            except TimeoutError:
                await self._terminate_process(process)
                output_path.unlink(missing_ok=True)
                raise ImageError("engine_timeout", 504) from None
            except asyncio.CancelledError:
                await self._terminate_process(process)
                output_path.unlink(missing_ok=True)
                raise
            except BaseException:
                await self._terminate_process(process)
                output_path.unlink(missing_ok=True)
                raise
            finally:
                stop_monitor.set()
                if monitor_task:
                    monitor_task.cancel()
                    await asyncio.gather(monitor_task, return_exceptions=True)
                if self.process is process:
                    self.process = None
                    self.loaded_model = None

    async def _terminate_process(self, process: asyncio.subprocess.Process | None) -> None:
        if process is None or process.returncode is not None:
            return
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(process.wait(), 3)
        except TimeoutError:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            with suppress(Exception):
                await process.wait()

    async def unload(self) -> list[int]:
        """Terminate any active image process and clear warm model state; returns unloaded PIDs."""
        pids: list[int] = []
        proc = self.process
        if proc is not None and proc.returncode is None:
            pids.append(proc.pid)
            await self._terminate_process(proc)
        self.process = None
        self.loaded_model = None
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
