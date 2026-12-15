"""Async image generation queue with VRAM coordination, SSE/WS progress, and cancel."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
import uuid
from contextlib import suppress
from pathlib import Path

from omnicore.events import EventHub
from omnicore.image.engine import StableDiffusionEngine
from omnicore.image.models import ImageModelManager
from omnicore.image.store import ImageStore
from omnicore.image.types import (
    IMAGE_TERMINAL,
    ImageError,
    ImageGenerationRecord,
    ImageGenerationRequest,
    ImageParameters,
    ImageRecord,
    ImageStats,
)
from omnicore.schemas import ServerEvent
from omnicore.text.store import timestamp
from omnicore.vram import VRAMOrchestrator

logger = logging.getLogger(__name__)
QUEUE_LIMIT = 16


class ImageGenerationManager:
    def __init__(
        self,
        store: ImageStore,
        models: ImageModelManager,
        engine: StableDiffusionEngine,
        orchestrator: VRAMOrchestrator,
        hub: EventHub,
        gallery_dir: Path,
    ):
        self.store = store
        self.models = models
        self.engine = engine
        self.orchestrator = orchestrator
        self.hub = hub
        self.gallery_dir = gallery_dir
        self.semaphore = asyncio.Semaphore(1)
        self.submission_lock = asyncio.Lock()
        self.cancellation_lock = asyncio.Lock()
        self.tasks: dict[str, asyncio.Task] = {}
        self._active_job_id: str | None = None

    def initialize(self) -> None:
        self.gallery_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for job in self.store.jobs(limit=200):
            if job.state not in IMAGE_TERMINAL:
                job.state = "interrupted"
                job.error_code = "backend_restarted"
                job.updated_at = timestamp()
                job.sequence += 1
                self.store.save_job(job)

    def record(self, job_id: str) -> ImageGenerationRecord:
        return self.store.job(job_id)

    def active_for(self, *, model_id: str | None = None) -> bool:
        for job_id in list(self.tasks):
            try:
                rec = self.store.job(job_id)
            except ImageError:
                continue
            if rec.state not in IMAGE_TERMINAL and (model_id is None or rec.model_id == model_id):
                return True
        return False

    async def _persist(self, record: ImageGenerationRecord) -> None:
        record.updated_at = timestamp()
        record.sequence += 1
        snapshot = record.model_copy(deep=True)
        writer = asyncio.create_task(asyncio.to_thread(self.store.save_job, snapshot))
        try:
            await asyncio.shield(writer)
        except asyncio.CancelledError:
            await writer
            raise
        self.hub.publish(ServerEvent(type="image.updated", task=snapshot.model_dump(mode="json")))

    async def submit(self, request: ImageGenerationRequest) -> ImageGenerationRecord:
        async with self.submission_lock:
            if len(self.tasks) >= QUEUE_LIMIT:
                raise ImageError("queue_full", 429)
            model = await asyncio.to_thread(self.store.model, request.model_id)
            params = ImageParameters.model_validate(request.model_dump(exclude={"model_id"}))
            resolved_seed = params.seed if params.seed >= 0 else secrets.randbelow(2**31 - 1) + 1
            now = timestamp()
            record = ImageGenerationRecord(
                id=uuid.uuid4().hex,
                model_id=model.id,
                model_name=model.name,
                state="queued",
                parameters=params,
                resolved_seed=resolved_seed,
                current_step=0,
                total_steps=params.steps,
                progress=0.0,
                elapsed_seconds=0.0,
                created_at=now,
                updated_at=now,
            )
            await self._persist(record)
            self.tasks[record.id] = asyncio.create_task(self._run(record.id))
            return record

    async def _run(self, job_id: str) -> None:
        record = self.store.job(job_id)
        acquired = False
        started: float | None = None
        output_path: Path | None = None
        sidecar_path: Path | None = None
        saved_image_id: str | None = None

        try:
            await self.semaphore.acquire()
            acquired = True
            self._active_job_id = job_id
            started = time.monotonic()

            model, model_path = await asyncio.to_thread(
                self.models.validated_reference, record.model_id
            )
            record.model_name = model.name

            # Phase 1: Acquire exclusive GPU via VRAM Orchestrator (unloads LLM if active)
            record.state = "switching_vram"
            record.elapsed_seconds = round(time.monotonic() - started, 3)
            await self._persist(record)

            keep_warm = self.orchestrator.idle_unload_seconds > 0
            async with self.orchestrator.use("image", model_name=model.name, keep_warm=keep_warm):
                self.orchestrator.reset_image_job_peak()
                record.vram_freed_before_bytes = self.orchestrator.vram_freed_bytes
                record.state = "loading_model"
                record.elapsed_seconds = round(time.monotonic() - started, 3)
                await self._persist(record)

                image_id = uuid.uuid4().hex
                filename = f"{image_id}.png"
                self.gallery_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                output_path = self.gallery_dir / filename

                async def on_progress(
                    phase: str, step: int, total: int, peak_vram: int | None
                ) -> None:
                    if phase in {"loading_model", "running", "decoding"}:
                        record.state = phase
                    record.current_step = max(0, step)
                    record.total_steps = max(1, total) if total > 0 else record.parameters.steps
                    if phase == "decoding":
                        record.progress = 0.96
                    elif record.total_steps > 0:
                        record.progress = round(
                            min(0.95, record.current_step / record.total_steps), 4
                        )
                    if started is not None:
                        record.elapsed_seconds = round(time.monotonic() - started, 3)
                    if peak_vram is not None:
                        record.peak_vram_bytes = peak_vram
                        self.orchestrator.record_peak_vram(peak_vram, workload="image")
                    await self._persist(record)

                result = await self.engine.generate(
                    model,
                    model_path,
                    record.parameters,
                    record.resolved_seed or 42,
                    output_path,
                    on_progress=on_progress,
                )

                file_size = output_path.stat().st_size if output_path.is_file() else 0
                if result.peak_vram_bytes is not None:
                    self.orchestrator.record_peak_vram(result.peak_vram_bytes, workload="image")

                image_url = f"/api/v1/images/gallery/{image_id}/file"
                image_record = ImageRecord(
                    id=image_id,
                    job_id=record.id,
                    filename=filename,
                    url=image_url,
                    prompt=record.parameters.prompt,
                    negative_prompt=record.parameters.negative_prompt,
                    model_id=model.id,
                    model_name=model.name,
                    width=record.parameters.width,
                    height=record.parameters.height,
                    steps=record.parameters.steps,
                    cfg_scale=record.parameters.cfg_scale,
                    seed=record.resolved_seed or 42,
                    sampler=record.parameters.sampler,
                    device=result.device,
                    generation_seconds=result.generation_seconds,
                    model_load_seconds=result.model_load_seconds,
                    peak_vram_bytes=result.peak_vram_bytes,
                    vram_freed_before_bytes=record.vram_freed_before_bytes,
                    file_size_bytes=file_size,
                    created_at=timestamp(),
                )
                # Write JSON sidecar metadata atomically alongside PNG
                sidecar_path = self.gallery_dir / f"{image_id}.json"
                tmp_sidecar = self.gallery_dir / f".tmp-{image_id}.json"
                sidecar_payload = json.dumps(
                    image_record.model_dump(mode="json"), indent=2, ensure_ascii=False
                )

                def _write_sidecar() -> None:
                    tmp_sidecar.write_text(sidecar_payload, encoding="utf-8")
                    os.replace(tmp_sidecar, sidecar_path)

                try:
                    await asyncio.to_thread(_write_sidecar)
                except BaseException:
                    tmp_sidecar.unlink(missing_ok=True)
                    raise
                await asyncio.to_thread(self.store.save_image, image_record)
                saved_image_id = image_id

                record.state = "completed"
                record.current_step = record.parameters.steps
                record.total_steps = record.parameters.steps
                record.progress = 1.0
                record.elapsed_seconds = round(time.monotonic() - started, 3)
                record.generation_seconds = result.generation_seconds
                record.model_load_seconds = result.model_load_seconds
                record.peak_vram_bytes = result.peak_vram_bytes
                record.execution_device = result.device
                record.image_id = image_id
                record.image_url = image_url
                await self._persist(record)

        except asyncio.CancelledError:
            record.state = "cancelled"
            record.error_code = None
            if started is not None:
                record.elapsed_seconds = round(time.monotonic() - started, 3)
            await self.engine.unload()
            if output_path:
                output_path.unlink(missing_ok=True)
            if sidecar_path:
                sidecar_path.unlink(missing_ok=True)
            if saved_image_id:
                with suppress(Exception):
                    await asyncio.to_thread(self.store.delete_image, saved_image_id)
            await self._persist(record)
            raise
        except ImageError as exc:
            record.state = "failed"
            record.error_code = exc.code
            if started is not None:
                record.elapsed_seconds = round(time.monotonic() - started, 3)
            if output_path:
                output_path.unlink(missing_ok=True)
            if sidecar_path:
                sidecar_path.unlink(missing_ok=True)
            if saved_image_id:
                with suppress(Exception):
                    await asyncio.to_thread(self.store.delete_image, saved_image_id)
            await self._persist(record)
        except Exception:
            logger.exception("Unexpected error in image generation job %s", job_id)
            record.state = "failed"
            record.error_code = "image_generation_failed"
            if started is not None:
                record.elapsed_seconds = round(time.monotonic() - started, 3)
            if output_path:
                output_path.unlink(missing_ok=True)
            if sidecar_path:
                sidecar_path.unlink(missing_ok=True)
            if saved_image_id:
                with suppress(Exception):
                    await asyncio.to_thread(self.store.delete_image, saved_image_id)
            await self._persist(record)
        finally:
            if self._active_job_id == job_id:
                self._active_job_id = None
            if acquired:
                self.semaphore.release()
            self.tasks.pop(job_id, None)

    async def cancel(self, job_id: str) -> ImageGenerationRecord:
        async with self.cancellation_lock:
            record = self.store.job(job_id)
            if record.state in IMAGE_TERMINAL:
                return record
            task = self.tasks.get(job_id)
            if task and not task.done():
                task.cancel()
                # Also proactively terminate subprocess if currently running this job
                if self._active_job_id == job_id:
                    await self.engine.unload()
                completion = asyncio.gather(task, return_exceptions=True)
                try:
                    await asyncio.shield(completion)
                except asyncio.CancelledError:
                    await completion
                    raise
            record = self.store.job(job_id)
            if record.state not in IMAGE_TERMINAL:
                record.state = "cancelled"
                await self._persist(record)
            return record

    def stats(self) -> ImageStats:
        agg = self.store.aggregate_stats()
        active_tasks = [jid for jid in list(self.tasks) if jid != self._active_job_id]
        return ImageStats(
            **agg,
            active_job_id=self._active_job_id,
            queue_depth=len(active_tasks),
        )

    def image_file_path(self, image_id: str) -> tuple[ImageRecord, Path]:
        record = self.store.image(image_id)
        if not record.filename or "/" in record.filename or "\\" in record.filename:
            raise ImageError("invalid_path", 403)
        if self.gallery_dir.is_symlink():
            raise ImageError("invalid_path", 403)
        root = self.gallery_dir.resolve()
        candidate = root / record.filename
        if candidate.is_symlink():
            raise ImageError("invalid_path", 403)
        path = candidate.resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ImageError("not_found", 404)
        return record, path

    def delete_image(self, image_id: str) -> ImageRecord:
        record = self.store.delete_image(image_id)
        png = (self.gallery_dir / record.filename).resolve()
        sidecar = (self.gallery_dir / f"{record.id}.json").resolve()
        root = self.gallery_dir.resolve()
        with suppress(OSError):
            if png.is_relative_to(root):
                png.unlink(missing_ok=True)
            if sidecar.is_relative_to(root):
                sidecar.unlink(missing_ok=True)
        return record

    async def close(self) -> None:
        for job_id in list(self.tasks):
            await self.cancel(job_id)
        await self.engine.stop()
