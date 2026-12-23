"""Async audio generation queue with VRAM coordination, post-processing, and telemetry."""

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

from omnicore.audio.backends import (
    AudioBackend,
    AudioBackendRegistry,
    AudioGenerationContext,
    AudioProgressUpdate,
    _modes_for_runner,
)
from omnicore.audio.postprocess import AudioPostProcessor
from omnicore.audio.store import AudioStore
from omnicore.audio.types import (
    AUDIO_MIME_TYPES,
    AUDIO_PRESET_MAP,
    AUDIO_TERMINAL,
    AudioError,
    AudioGenerationRequest,
    AudioJobRecord,
    AudioParameters,
    AudioStats,
)
from omnicore.config import RuntimeConfig
from omnicore.events import EventHub
from omnicore.jobs import start_job
from omnicore.schemas import ServerEvent
from omnicore.text.store import timestamp
from omnicore.vram import VRAMOrchestrator

logger = logging.getLogger(__name__)

QUEUE_LIMIT = 16


def _bytes_to_mib(value: int | None) -> str:
    if value is None:
        return "n/a"
    return f"{value / (1024 * 1024):.1f} MiB"


class AudioGenerationManager:
    def __init__(
        self,
        store: AudioStore,
        registry: AudioBackendRegistry,
        postprocessor: AudioPostProcessor,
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
        self._active_backend: AudioBackend | None = None

    def initialize(self) -> None:
        if self.media_dir.is_symlink():
            raise ValueError("Audio media directory must not be a symlink")
        self.media_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.work_root.is_dir() and not self.work_root.is_symlink():
            shutil.rmtree(self.work_root, ignore_errors=True)
        for job in self.store.jobs(limit=500):
            if job.state not in AUDIO_TERMINAL:
                job.state = "interrupted"
                job.phase = "interrupted"
                job.error_code = "backend_restarted"
                job.updated_at = timestamp()
                job.sequence += 1
                self.store.save_job(job)

    def record(self, job_id: str) -> AudioJobRecord:
        return self.store.job(job_id)

    async def _persist(self, record: AudioJobRecord) -> None:
        record.updated_at = timestamp()
        record.sequence += 1
        snapshot = record.model_copy(deep=True)
        writer = asyncio.create_task(asyncio.to_thread(self.store.save_job, snapshot))
        try:
            await asyncio.shield(writer)
        except asyncio.CancelledError:
            await writer
            raise
        self.hub.publish(ServerEvent(type="audio.updated", task=snapshot.model_dump(mode="json")))

    def _apply_preset_defaults(self, request: AudioGenerationRequest) -> AudioParameters:
        raw = request.model_dump(exclude={"backend_id", "model_id", "runner", "preset_id"})
        if request.preset_id:
            preset = AUDIO_PRESET_MAP.get(request.preset_id)
            if preset is None:
                raise AudioError(
                    "validation_error", 422, detail=f"Unknown preset_id: {request.preset_id}"
                )
            fields_set = request.model_fields_set
            if "mode" not in fields_set:
                raw["mode"] = preset.mode
            if "output_format" not in fields_set:
                raw["output_format"] = preset.output_format
            if "sample_rate" not in fields_set:
                raw["sample_rate"] = preset.sample_rate
            if "channels" not in fields_set:
                raw["channels"] = preset.channels
            if "duration_seconds" not in fields_set and preset.duration_seconds is not None:
                raw["duration_seconds"] = preset.duration_seconds
            if "voice" not in fields_set and preset.voice is not None:
                raw["voice"] = preset.voice
            if "speed" not in fields_set and preset.speed is not None:
                raw["speed"] = preset.speed
            if "bpm" not in fields_set and preset.bpm is not None:
                raw["bpm"] = preset.bpm
            if "style" not in fields_set and "style_tags" not in fields_set and preset.style_tags:
                raw["style"] = preset.style_tags
                raw["style_tags"] = preset.style_tags
            if "device" not in fields_set:
                raw["device"] = preset.recommended_device
            if "offload_to_cpu" not in fields_set:
                raw["offload_to_cpu"] = preset.recommended_offload_to_cpu
            if "low_vram" not in fields_set:
                raw["low_vram"] = preset.recommended_low_vram
        return AudioParameters.model_validate(raw)

    def _log_job_telemetry(self, record: AudioJobRecord) -> None:
        logger.info(
            "audio_job_finished job_id=%s mode=%s state=%s backend=%s(%s) fmt=%s "
            "gen_s=%s post_s=%s total_s=%s peak_vram=%s peak_ram=%s fallback=%s error=%s",
            record.id,
            record.mode,
            record.state,
            record.backend_id,
            record.backend_kind,
            record.output_format or record.parameters.output_format,
            record.generation_seconds,
            record.postprocess_seconds,
            record.total_seconds or record.elapsed_seconds,
            _bytes_to_mib(record.peak_vram_bytes),
            _bytes_to_mib(record.peak_ram_bytes),
            record.postprocess_fallback,
            record.error_code or "none",
        )

    async def submit(self, request: AudioGenerationRequest) -> AudioJobRecord:
        async with self.submission_lock:
            if len(self.tasks) >= QUEUE_LIMIT:
                raise AudioError("queue_full", 429)

            params = self._apply_preset_defaults(request)
            if params.duration_seconds > self.config.audio_max_duration_seconds:
                raise AudioError(
                    "validation_error",
                    422,
                    detail=(
                        f"duration_seconds exceeds configured limit "
                        f"({self.config.audio_max_duration_seconds}s)"
                    ),
                )

            backend = await self.registry.resolve(request.backend_id, mode=params.mode)
            if (
                backend.kind == "local"
                and request.runner not in (None, "auto")
                and not getattr(backend, "command_template", None)
                and params.mode not in _modes_for_runner(request.runner)
            ):
                raise AudioError("audio_mode_unsupported", 422)
            resolved_seed = params.seed if params.seed >= 0 else secrets.randbelow(2**31 - 1) + 1
            now = timestamp()
            record = AudioJobRecord(
                id=uuid.uuid4().hex,
                mode=params.mode,
                backend_id=backend.id,
                backend_kind=backend.kind,
                model_name=request.model_id,
                state="queued",
                phase="queued",
                parameters=params,
                resolved_seed=resolved_seed,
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
        backend: AudioBackend,
        request: AudioGenerationRequest,
    ) -> None:
        record = self.store.job(job_id)
        acquired = False
        started: float | None = None
        job_work_dir = self.work_root / job_id
        final_output: Path | None = None
        sidecar_path: Path | None = None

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

            async def on_progress(update: AudioProgressUpdate) -> None:
                record.phase = update.phase
                if update.phase_detail is not None:
                    record.phase_detail = update.phase_detail
                if update.progress is not None:
                    frac = max(0.0, min(1.0, float(update.progress)))
                    record.progress = max(record.progress, round(min(0.85, frac * 0.85), 4))
                if started is not None:
                    record.elapsed_seconds = round(time.monotonic() - started, 3)
                if update.peak_vram_bytes is not None:
                    record.peak_vram_bytes = max(
                        record.peak_vram_bytes or 0, update.peak_vram_bytes
                    )
                    if backend.uses_local_gpu:
                        self.orchestrator.record_peak_vram(record.peak_vram_bytes, workload="audio")
                if update.peak_ram_bytes is not None:
                    record.peak_ram_bytes = max(record.peak_ram_bytes or 0, update.peak_ram_bytes)
                await self._persist(record)

            ctx = AudioGenerationContext(
                job_id=job_id,
                parameters=record.parameters,
                resolved_seed=record.resolved_seed if record.resolved_seed is not None else 42,
                model_id=request.model_id,
                runner=request.runner,
            )

            # External HTTP backends (`uses_local_gpu=False`) and CPU-only runs NEVER acquire
            # `VRAMOrchestrator`, leaving loaded local LLM / Image / Video models intact in VRAM.
            use_vram_orchestrator = backend.uses_local_gpu and record.parameters.device != "cpu"
            async with AsyncExitStack() as stack:
                if use_vram_orchestrator:
                    record.phase = "switching_vram"
                    record.elapsed_seconds = round(time.monotonic() - started, 3)
                    await self._persist(record)
                    keep_warm = (
                        bool(getattr(backend, "keeps_model_warm", False))
                        and self.config.audio_idle_unload_seconds > 0
                    )
                    await stack.enter_async_context(
                        self.orchestrator.use(
                            "audio",
                            model_name=request.model_id or backend.id,
                            keep_warm=keep_warm,
                            idle_unload_seconds=self.config.audio_idle_unload_seconds,
                        )
                    )
                    self.orchestrator.reset_audio_job_peak()
                    record.vram_freed_before_bytes = self.orchestrator.vram_freed_bytes
                    record.phase = "generating"
                    record.elapsed_seconds = round(time.monotonic() - started, 3)
                    await self._persist(record)
                else:
                    record.phase = "generating"
                    record.elapsed_seconds = round(time.monotonic() - started, 3)
                    await self._persist(record)

                artifact = await backend.generate(ctx, job_work_dir, on_progress=on_progress)

            if artifact.model_name:
                record.model_name = artifact.model_name
            record.generation_seconds = artifact.generation_seconds
            record.execution_device = artifact.device
            if artifact.peak_vram_bytes is not None:
                record.peak_vram_bytes = max(record.peak_vram_bytes or 0, artifact.peak_vram_bytes)
                if backend.uses_local_gpu:
                    self.orchestrator.record_peak_vram(record.peak_vram_bytes, workload="audio")
            if artifact.peak_ram_bytes is not None:
                record.peak_ram_bytes = max(record.peak_ram_bytes or 0, artifact.peak_ram_bytes)

            record.phase = "post_processing"
            record.phase_detail = None
            record.progress = max(record.progress, 0.88)
            record.elapsed_seconds = round(time.monotonic() - started, 3)
            await self._persist(record)

            post = await self.postprocessor.process(
                input_path=artifact.audio_path,
                work_dir=job_work_dir,
                media_dir=self.media_dir,
                job_id=job_id,
                requested_format=record.parameters.output_format,
                source_format_hint=artifact.source_format,
                sample_rate=record.parameters.sample_rate,
                channels=record.parameters.channels,
                normalize=record.parameters.normalize_audio,
            )
            final_output = post.output_path

            total_seconds = round(time.monotonic() - started, 3)
            filename = post.output_path.name
            audio_url = f"/api/v1/audio/jobs/{job_id}/file"

            record.state = "completed"
            record.phase = "completed"
            record.phase_detail = None
            record.progress = 1.0
            record.postprocess_seconds = post.postprocess_seconds
            record.total_seconds = total_seconds
            record.elapsed_seconds = total_seconds
            record.output_filename = filename
            record.output_format = post.output_format
            record.mime_type = post.mime_type
            record.audio_url = audio_url
            record.file_size_bytes = post.file_size_bytes
            record.duration_seconds = post.duration_seconds
            record.sample_rate = post.sample_rate
            record.channels = post.channels
            record.postprocess_fallback = post.fallback_used

            sidecar_path = self.media_dir / f"{job_id}.json"
            tmp_sidecar = self.media_dir / f".tmp-{job_id}.json"
            sidecar_payload = json.dumps(
                record.model_dump(mode="json"), indent=2, ensure_ascii=False
            )

            def _write_sidecar() -> None:
                tmp_sidecar.write_text(sidecar_payload, encoding="utf-8")
                os.replace(tmp_sidecar, sidecar_path)

            try:
                await asyncio.to_thread(_write_sidecar)
            except BaseException:
                tmp_sidecar.unlink(missing_ok=True)
                raise

            await self._persist(record)
            self._log_job_telemetry(record)

        except asyncio.CancelledError:
            record.state = "cancelled"
            record.phase = "cancelled"
            record.error_code = None
            record.error_detail = None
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
            await self._persist(record)
            self._log_job_telemetry(record)
            raise
        except AudioError as exc:
            record.state = "failed"
            record.phase = "failed"
            record.error_code = exc.code
            record.error_detail = exc.detail
            if started is not None:
                record.elapsed_seconds = round(time.monotonic() - started, 3)
            if final_output is not None:
                final_output.unlink(missing_ok=True)
            if sidecar_path is not None:
                sidecar_path.unlink(missing_ok=True)
            await self._persist(record)
            self._log_job_telemetry(record)
        except Exception as exc:
            logger.exception("Unexpected error in audio generation job %s", job_id)
            record.state = "failed"
            record.phase = "failed"
            record.error_code = "audio_generation_failed"
            record.error_detail = str(exc)[:300] or None
            if started is not None:
                record.elapsed_seconds = round(time.monotonic() - started, 3)
            if final_output is not None:
                final_output.unlink(missing_ok=True)
            if sidecar_path is not None:
                sidecar_path.unlink(missing_ok=True)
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

    async def cancel(self, job_id: str) -> AudioJobRecord:
        async with self.cancellation_lock:
            record = self.store.job(job_id)
            if record.state in AUDIO_TERMINAL:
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
            if record.state not in AUDIO_TERMINAL:
                record.state = "cancelled"
                record.phase = "cancelled"
                await self._persist(record)
            return record

    def _safe_media_path(self, filename: str) -> Path:
        if not filename or "/" in filename or "\\" in filename or ".." in filename:
            raise AudioError("invalid_path", 403)
        if self.media_dir.is_symlink():
            raise AudioError("invalid_path", 403)
        root = self.media_dir.resolve()
        candidate = root / filename
        if candidate.is_symlink():
            raise AudioError("invalid_path", 403)
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root):
            raise AudioError("invalid_path", 403)
        return resolved

    def audio_file_path(self, job_id: str) -> tuple[AudioJobRecord, Path, str]:
        record = self.store.job(job_id)
        if not record.output_filename:
            raise AudioError("not_found", 404)
        path = self._safe_media_path(record.output_filename)
        if not path.is_file():
            raise AudioError("not_found", 404)
        mime = record.mime_type or AUDIO_MIME_TYPES.get(
            record.output_format or "wav", "application/octet-stream"
        )
        return record, path, mime

    async def delete_job(self, job_id: str) -> AudioJobRecord:
        record = self.store.job(job_id)
        if record.state not in AUDIO_TERMINAL:
            await self.cancel(job_id)
        deleted = await asyncio.to_thread(self.store.delete_job, job_id)
        if deleted.output_filename:
            with suppress(AudioError, OSError):
                audio_file = self._safe_media_path(deleted.output_filename)
                audio_file.unlink(missing_ok=True)
        with suppress(AudioError, OSError):
            sidecar = self._safe_media_path(f"{deleted.id}.json")
            sidecar.unlink(missing_ok=True)
        return deleted

    def stats(self) -> AudioStats:
        agg = self.store.aggregate_stats()
        queued = [jid for jid in list(self.tasks) if jid != self._active_job_id]
        return AudioStats(
            **agg,
            active_job_id=self._active_job_id,
            queue_depth=len(queued),
        )

    async def close(self) -> None:
        for job_id in list(self.tasks):
            await self.cancel(job_id)
        await self.postprocessor.cancel_active()
        await self.registry.stop_all()
