"""Async video generation queue with VRAM coordination, FFmpeg assembly, and telemetry."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import shutil
import time
import uuid
from contextlib import AsyncExitStack, suppress
from pathlib import Path

from omnicore.config import RuntimeConfig
from omnicore.events import EventHub
from omnicore.jobs import start_job
from omnicore.schemas import ServerEvent
from omnicore.text.store import timestamp
from omnicore.video.backends import (
    VideoBackend,
    VideoBackendRegistry,
    VideoGenerationContext,
    VideoProgressUpdate,
)
from omnicore.video.postprocess import FfmpegPostProcessor
from omnicore.video.store import VideoStore
from omnicore.video.types import (
    VIDEO_TERMINAL,
    VideoError,
    VideoGenerationRecord,
    VideoGenerationRequest,
    VideoParameters,
    VideoRecord,
    VideoStats,
)
from omnicore.vram import VRAMOrchestrator

logger = logging.getLogger(__name__)

QUEUE_LIMIT = 16


def _bytes_to_mib(value: int | None) -> str:
    if value is None:
        return "n/a"
    return f"{value / (1024 * 1024):.1f} MiB"


class VideoGenerationManager:
    def __init__(
        self,
        store: VideoStore,
        registry: VideoBackendRegistry,
        postprocessor: FfmpegPostProcessor,
        orchestrator: VRAMOrchestrator,
        hub: EventHub,
        config: RuntimeConfig,
        media_dir: Path,
    ):
        self.store = store
        self.registry = registry
        self.postprocessor = postprocessor
        self.orchestrator = orchestrator
        self.hub = hub
        self.config = config
        self.media_dir = media_dir.expanduser().absolute()
        self.work_root = self.media_dir / ".work"
        self.semaphore = asyncio.Semaphore(1)
        self.submission_lock = asyncio.Lock()
        self.cancellation_lock = asyncio.Lock()
        self.tasks: dict[str, asyncio.Task] = {}
        self._active_job_id: str | None = None
        self._active_backend: VideoBackend | None = None

    def initialize(self) -> None:
        if self.media_dir.is_symlink():
            raise ValueError("Video media directory must not be a symlink")
        self.media_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.work_root.is_dir() and not self.work_root.is_symlink():
            shutil.rmtree(self.work_root, ignore_errors=True)
        for job in self.store.jobs(limit=500):
            if job.state not in VIDEO_TERMINAL:
                job.state = "interrupted"
                job.phase = "interrupted"
                job.error_code = "backend_restarted"
                job.updated_at = timestamp()
                job.sequence += 1
                self.store.save_job(job)

    def record(self, job_id: str) -> VideoGenerationRecord:
        return self.store.job(job_id)

    async def _persist(self, record: VideoGenerationRecord) -> None:
        record.updated_at = timestamp()
        record.sequence += 1
        snapshot = record.model_copy(deep=True)
        writer = asyncio.create_task(asyncio.to_thread(self.store.save_job, snapshot))
        try:
            await asyncio.shield(writer)
        except asyncio.CancelledError:
            await writer
            raise
        self.hub.publish(ServerEvent(type="video.updated", task=snapshot.model_dump(mode="json")))

    def _validate_resource_budget(self, params: VideoParameters) -> None:
        if params.resolved_frames > self.config.video_max_frames:
            raise VideoError(
                "video_budget_exceeded",
                422,
                detail=(
                    f"Requested {params.resolved_frames} frames exceeds "
                    f"limit {self.config.video_max_frames}"
                ),
            )
        if params.pixel_frames > self.config.video_max_pixel_frames:
            raise VideoError(
                "video_budget_exceeded",
                422,
                detail=(
                    f"Requested {params.width}x{params.height}x{params.resolved_frames} "
                    f"({params.pixel_frames} pixel-frames) exceeds configured safety budget "
                    f"({self.config.video_max_pixel_frames})"
                ),
            )

    def _log_job_telemetry(self, record: VideoGenerationRecord) -> None:
        params = record.parameters
        logger.info(
            "video_job_finished job_id=%s state=%s backend=%s(%s) res=%dx%d frames=%d fps=%d "
            "load_s=%s render_s=%s postprocess_s=%s total_s=%s peak_vram=%s peak_ram=%s error=%s",
            record.id,
            record.state,
            record.backend_id,
            record.backend_kind,
            params.width,
            params.height,
            params.resolved_frames,
            params.fps,
            record.model_load_seconds,
            record.render_seconds,
            record.postprocess_seconds,
            record.total_seconds or record.elapsed_seconds,
            _bytes_to_mib(record.peak_vram_bytes),
            _bytes_to_mib(record.peak_ram_bytes),
            record.error_code or "none",
        )

    async def submit(self, request: VideoGenerationRequest) -> VideoGenerationRecord:
        async with self.submission_lock:
            if len(self.tasks) >= QUEUE_LIMIT:
                raise VideoError("queue_full", 429)

            params = VideoParameters.model_validate(
                request.model_dump(exclude={"backend_id", "model_id", "runner"})
            )
            self._validate_resource_budget(params)

            backend = await self.registry.resolve(request.backend_id)
            resolved_seed = params.seed if params.seed >= 0 else secrets.randbelow(2**31 - 1) + 1
            now = timestamp()
            record = VideoGenerationRecord(
                id=uuid.uuid4().hex,
                backend_id=backend.id,
                backend_kind=backend.kind,
                model_name=request.model_id,
                state="queued",
                phase="queued",
                parameters=params,
                resolved_seed=resolved_seed,
                current_step=0,
                total_steps=params.steps,
                current_frame=0,
                total_frames=params.resolved_frames,
                progress=0.0,
                elapsed_seconds=0.0,
                created_at=now,
                updated_at=now,
            )
            await self._persist(record)
            start_job(self.tasks, record.id, self._run(record.id, backend, request))
            return record

    async def _run(
        self,
        job_id: str,
        backend: VideoBackend,
        request: VideoGenerationRequest,
    ) -> None:
        record = self.store.job(job_id)
        acquired = False
        started: float | None = None
        job_work_dir = self.work_root / job_id
        final_output: Path | None = None
        sidecar_path: Path | None = None
        saved_video_id: str | None = None

        try:
            await self.semaphore.acquire()
            acquired = True
            self._active_job_id = job_id
            self._active_backend = backend
            started = time.monotonic()

            record.state = "running"
            record.phase = "loading_model"
            record.elapsed_seconds = 0.0
            await self._persist(record)

            job_work_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

            async def on_progress(update: VideoProgressUpdate) -> None:
                record.phase = update.phase
                if update.total_steps > 0:
                    record.total_steps = update.total_steps
                record.current_step = max(0, update.current_step)
                if update.total_frames > 0:
                    record.total_frames = update.total_frames
                record.current_frame = max(0, update.current_frame)

                if update.progress is not None:
                    frac = max(0.0, min(1.0, float(update.progress)))
                    computed = round(min(0.85, frac * 0.85), 4)
                    record.progress = max(record.progress, computed)
                elif record.total_steps > 0 and record.current_step > 0:
                    computed = round(
                        min(0.85, (record.current_step / record.total_steps) * 0.85), 4
                    )
                    record.progress = max(record.progress, computed)
                elif record.total_frames > 0 and record.current_frame > 0:
                    computed = round(
                        min(0.85, (record.current_frame / record.total_frames) * 0.85), 4
                    )
                    record.progress = max(record.progress, computed)

                if started is not None:
                    record.elapsed_seconds = round(time.monotonic() - started, 3)
                if update.peak_vram_bytes is not None:
                    record.peak_vram_bytes = max(
                        record.peak_vram_bytes or 0, update.peak_vram_bytes
                    )
                    if backend.uses_local_gpu:
                        self.orchestrator.record_peak_vram(record.peak_vram_bytes, workload="video")
                if update.peak_ram_bytes is not None:
                    record.peak_ram_bytes = max(record.peak_ram_bytes or 0, update.peak_ram_bytes)
                await self._persist(record)

            ctx = VideoGenerationContext(
                job_id=job_id,
                parameters=record.parameters,
                resolved_seed=record.resolved_seed if record.resolved_seed is not None else 42,
                model_id=request.model_id,
                runner=request.runner,
            )

            # External providers (`uses_local_gpu=False`) and CPU-only runs NEVER acquire
            # `VRAMOrchestrator`, leaving loaded local LLM / Image models intact in VRAM.
            use_vram_orchestrator = backend.uses_local_gpu and record.parameters.device != "cpu"
            async with AsyncExitStack() as stack:
                if use_vram_orchestrator:
                    record.phase = "switching_vram"
                    record.elapsed_seconds = round(time.monotonic() - started, 3)
                    await self._persist(record)
                    keep_warm = (
                        bool(getattr(backend, "keeps_model_warm", False))
                        and self.config.video_idle_unload_seconds > 0
                    )
                    await stack.enter_async_context(
                        self.orchestrator.use(
                            "video",
                            model_name=request.model_id or backend.id,
                            keep_warm=keep_warm,
                            idle_unload_seconds=self.config.video_idle_unload_seconds,
                        )
                    )
                    self.orchestrator.reset_video_job_peak()
                    record.vram_freed_before_bytes = self.orchestrator.vram_freed_bytes
                    record.phase = "loading_model"
                    record.elapsed_seconds = round(time.monotonic() - started, 3)
                    await self._persist(record)

                artifact = await backend.generate(ctx, job_work_dir, on_progress=on_progress)

            if artifact.model_name:
                record.model_name = artifact.model_name
            record.model_load_seconds = artifact.model_load_seconds
            record.render_seconds = artifact.render_seconds
            record.execution_device = artifact.device
            if artifact.peak_vram_bytes is not None:
                record.peak_vram_bytes = max(record.peak_vram_bytes or 0, artifact.peak_vram_bytes)
                if backend.uses_local_gpu:
                    self.orchestrator.record_peak_vram(record.peak_vram_bytes, workload="video")
            if artifact.peak_ram_bytes is not None:
                record.peak_ram_bytes = max(record.peak_ram_bytes or 0, artifact.peak_ram_bytes)

            # Post-process frames/clip into normalized H.264 MP4 in the dedicated media dir.
            record.phase = "post_processing"
            record.progress = max(record.progress, 0.88)
            record.elapsed_seconds = round(time.monotonic() - started, 3)
            await self._persist(record)

            video_id = uuid.uuid4().hex
            post = await self.postprocessor.assemble(
                frames=artifact.frames or None,
                clip_path=artifact.clip_path,
                work_dir=job_work_dir,
                media_dir=self.media_dir,
                video_id=video_id,
                width=record.parameters.width,
                height=record.parameters.height,
                fps=record.parameters.fps,
                crf=record.parameters.crf,
            )
            final_output = post.output_path

            total_seconds = round(time.monotonic() - started, 3)
            filename = post.output_path.name
            video_url = f"/api/v1/videos/gallery/{video_id}/file"
            duration = (
                post.duration_seconds
                if post.duration_seconds is not None
                else (
                    record.parameters.duration_seconds
                    or round(record.parameters.resolved_frames / record.parameters.fps, 3)
                )
            )
            video_record = VideoRecord(
                id=video_id,
                job_id=record.id,
                filename=filename,
                url=video_url,
                prompt=record.parameters.prompt,
                negative_prompt=record.parameters.negative_prompt,
                backend_id=record.backend_id,
                backend_kind=record.backend_kind,
                model_name=record.model_name,
                width=record.parameters.width,
                height=record.parameters.height,
                fps=record.parameters.fps,
                num_frames=record.parameters.resolved_frames,
                duration_seconds=duration,
                steps=record.parameters.steps,
                cfg_scale=record.parameters.cfg_scale,
                seed=record.resolved_seed if record.resolved_seed is not None else 42,
                device=artifact.device,
                offload_to_cpu=record.parameters.offload_to_cpu,
                clip_on_cpu=record.parameters.clip_on_cpu,
                vae_tiling=record.parameters.vae_tiling,
                low_vram=record.parameters.low_vram,
                model_load_seconds=artifact.model_load_seconds,
                render_seconds=artifact.render_seconds,
                postprocess_seconds=post.postprocess_seconds,
                total_seconds=total_seconds,
                peak_vram_bytes=record.peak_vram_bytes,
                peak_ram_bytes=record.peak_ram_bytes,
                vram_freed_before_bytes=record.vram_freed_before_bytes,
                file_size_bytes=post.file_size_bytes,
                created_at=timestamp(),
            )
            sidecar_path = self.media_dir / f"{video_id}.json"
            tmp_sidecar = self.media_dir / f".tmp-{video_id}.json"
            sidecar_payload = json.dumps(
                video_record.model_dump(mode="json"), indent=2, ensure_ascii=False
            )

            def _write_sidecar() -> None:
                tmp_sidecar.write_text(sidecar_payload, encoding="utf-8")
                os.replace(tmp_sidecar, sidecar_path)

            try:
                await asyncio.to_thread(_write_sidecar)
            except BaseException:
                tmp_sidecar.unlink(missing_ok=True)
                raise
            await asyncio.to_thread(self.store.save_video, video_record)
            saved_video_id = video_id

            record.state = "completed"
            record.phase = "completed"
            record.current_step = record.parameters.steps
            record.total_steps = record.parameters.steps
            record.current_frame = record.parameters.resolved_frames
            record.total_frames = record.parameters.resolved_frames
            record.progress = 1.0
            record.postprocess_seconds = post.postprocess_seconds
            record.total_seconds = total_seconds
            record.elapsed_seconds = total_seconds
            record.video_id = video_id
            record.video_url = video_url
            record.output_filename = filename
            await self._persist(record)
            self._log_job_telemetry(record)

        except asyncio.CancelledError:
            record.state = "cancelled"
            record.phase = "cancelled"
            record.error_code = None
            if started is not None:
                record.elapsed_seconds = round(time.monotonic() - started, 3)
            if self._active_job_id == job_id:
                with suppress(Exception):
                    await backend.cancel(job_id)
                with suppress(Exception):
                    await self.postprocessor.cancel_active()
            if final_output is not None:
                final_output.unlink(missing_ok=True)
            if sidecar_path is not None:
                sidecar_path.unlink(missing_ok=True)
            if saved_video_id is not None:
                with suppress(Exception):
                    await asyncio.to_thread(self.store.delete_video, saved_video_id)
            await self._persist(record)
            self._log_job_telemetry(record)
            raise
        except VideoError as exc:
            record.state = "failed"
            record.phase = "failed"
            record.error_code = exc.code
            if started is not None:
                record.elapsed_seconds = round(time.monotonic() - started, 3)
            if final_output is not None:
                final_output.unlink(missing_ok=True)
            if sidecar_path is not None:
                sidecar_path.unlink(missing_ok=True)
            if saved_video_id is not None:
                with suppress(Exception):
                    await asyncio.to_thread(self.store.delete_video, saved_video_id)
            await self._persist(record)
            self._log_job_telemetry(record)
        except Exception:
            logger.exception("Unexpected error in video generation job %s", job_id)
            record.state = "failed"
            record.phase = "failed"
            record.error_code = "video_generation_failed"
            if started is not None:
                record.elapsed_seconds = round(time.monotonic() - started, 3)
            if final_output is not None:
                final_output.unlink(missing_ok=True)
            if sidecar_path is not None:
                sidecar_path.unlink(missing_ok=True)
            if saved_video_id is not None:
                with suppress(Exception):
                    await asyncio.to_thread(self.store.delete_video, saved_video_id)
            await self._persist(record)
            self._log_job_telemetry(record)
        finally:
            if job_work_dir.exists() and not job_work_dir.is_symlink():
                with suppress(OSError):
                    shutil.rmtree(job_work_dir, ignore_errors=True)
            if self._active_job_id == job_id:
                self._active_job_id = None
                self._active_backend = None
            if acquired:
                self.semaphore.release()
            self.tasks.pop(job_id, None)

    async def cancel(self, job_id: str) -> VideoGenerationRecord:
        async with self.cancellation_lock:
            record = self.store.job(job_id)
            if record.state in VIDEO_TERMINAL:
                return record
            task = self.tasks.get(job_id)
            if task and not task.done():
                task.cancel()
                if self._active_job_id == job_id:
                    if self._active_backend is not None:
                        with suppress(Exception):
                            await self._active_backend.cancel(job_id)
                    with suppress(Exception):
                        await self.postprocessor.cancel_active()
                completion = asyncio.gather(task, return_exceptions=True)
                try:
                    await asyncio.shield(completion)
                except asyncio.CancelledError:
                    await completion
                    raise
            record = self.store.job(job_id)
            if record.state not in VIDEO_TERMINAL:
                record.state = "cancelled"
                record.phase = "cancelled"
                await self._persist(record)
            return record

    def stats(self) -> VideoStats:
        agg = self.store.aggregate_stats()
        queued = [jid for jid in list(self.tasks) if jid != self._active_job_id]
        return VideoStats(
            **agg,
            active_job_id=self._active_job_id,
            queue_depth=len(queued),
        )

    def _safe_media_path(self, filename: str) -> Path:
        if not filename or "/" in filename or "\\" in filename or ".." in filename:
            raise VideoError("invalid_path", 403)
        root = self.media_dir.resolve()
        candidate = root / filename
        if candidate.is_symlink():
            raise VideoError("invalid_path", 403)
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root):
            raise VideoError("invalid_path", 403)
        return resolved

    def video_file_path(self, video_id: str) -> tuple[VideoRecord, Path]:
        record = self.store.video(video_id)
        path = self._safe_media_path(record.filename)
        if not path.is_file():
            raise VideoError("not_found", 404)
        return record, path

    def delete_video(self, video_id: str) -> VideoRecord:
        record = self.store.delete_video(video_id)
        with suppress(VideoError, OSError):
            mp4 = self._safe_media_path(record.filename)
            mp4.unlink(missing_ok=True)
        with suppress(VideoError, OSError):
            sidecar = self._safe_media_path(f"{record.id}.json")
            sidecar.unlink(missing_ok=True)
        return record

    async def close(self) -> None:
        for job_id in list(self.tasks):
            await self.cancel(job_id)
        await self.postprocessor.cancel_active()
        await self.registry.stop_all()
