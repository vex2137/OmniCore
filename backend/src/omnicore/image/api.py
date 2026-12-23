"""REST & SSE routes for local Image Generation and centralized VRAM Orchestrator."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import anyio
from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from omnicore.config import RuntimeConfig
from omnicore.database import Database
from omnicore.events import EventHub
from omnicore.image.engine import StableDiffusionEngine
from omnicore.image.generation import ImageGenerationManager
from omnicore.image.models import ImageModelManager
from omnicore.image.store import ImageStore
from omnicore.image.types import (
    IMAGE_TERMINAL,
    ImageDirectoriesResponse,
    ImageDirectoryRequest,
    ImageEngineDiagnostic,
    ImageError,
    ImageGenerationRecord,
    ImageGenerationRequest,
    ImageModelImport,
    ImageModelRecord,
    ImageModelUpdate,
    ImageRecord,
    ImageStats,
)
from omnicore.text.files import FilePolicy
from omnicore.vram import VRAMConfigUpdate, VRAMOrchestrator, VRAMStatus


class ImageService:
    def __init__(
        self,
        db: Database,
        config: RuntimeConfig,
        hub: EventHub,
        orchestrator: VRAMOrchestrator,
    ):
        self.config = config
        self.hub = hub
        self.orchestrator = orchestrator
        self.store = ImageStore(db)
        model_dir = config.data_dir.absolute() / "image_models"
        gallery_dir = config.data_dir.absolute() / "images"
        self.models = ImageModelManager(
            self.store,
            FilePolicy((*config.image_model_roots, model_dir)),
            model_dir,
        )
        self.engine = StableDiffusionEngine(
            config.sd_cli,
            server_executable=config.sd_server,
            request_timeout=config.image_generation_timeout,
        )
        self.generations = ImageGenerationManager(
            self.store,
            self.models,
            self.engine,
            orchestrator,
            hub,
            gallery_dir,
        )
        self.orchestrator.register_image(
            self.engine.unload,
            lambda: self.engine.loaded_model,
        )

    def initialize(self) -> None:
        self.store.initialize()
        self.models.ensure_dir()
        self.generations.initialize()

    async def close(self) -> None:
        await self.generations.close()


def image_routes(service: ImageService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/images", tags=["Image AI"])

    @router.get("/engines", response_model=ImageEngineDiagnostic)
    async def engines():
        info = await service.engine.probe()
        return ImageEngineDiagnostic(
            info=info,
            executable=str(service.engine.executable) if service.engine.executable else None,
            mode=service.engine.mode,
            execution_mode="one_shot_cli" if info.available else None,
            cuda_supported=service.engine.cuda_supported,
            candidates=service.engine.candidates,
        )

    @router.get("/directories", response_model=ImageDirectoriesResponse)
    def list_directories():
        return ImageDirectoriesResponse.model_validate(service.models.scan_directories())

    @router.post("/directories", response_model=ImageDirectoriesResponse, status_code=201)
    async def add_directory(body: ImageDirectoryRequest):
        def _add_and_scan():
            dirs = service.models.add_scan_directory(Path(body.path))
            service.models.scan(import_all_roots=True)
            return dirs

        return ImageDirectoriesResponse.model_validate(await run_in_threadpool(_add_and_scan))

    @router.delete("/directories", response_model=ImageDirectoriesResponse)
    async def remove_directory(path: str = Query(min_length=1, max_length=4096)):
        dirs = await run_in_threadpool(service.models.remove_scan_directory, Path(path))
        return ImageDirectoriesResponse.model_validate(dirs)

    @router.get("/models", response_model=list[ImageModelRecord])
    def list_models(query: str = Query(default="", max_length=256)):
        service.models.scan(import_all_roots=False)
        return service.store.models(query)

    @router.post("/models/scan", response_model=list[ImageModelRecord])
    async def scan_models():
        return await run_in_threadpool(service.models.scan, import_all_roots=True)

    @router.post("/models/import", response_model=ImageModelRecord, status_code=201)
    async def import_model(body: ImageModelImport):
        return await run_in_threadpool(
            service.models.import_file,
            Path(body.path),
            name=body.name,
            architecture=body.architecture,
            vae_path=body.vae_path,
            llm_path=body.llm_path,
            t5xxl_path=body.t5xxl_path,
            clip_l_path=body.clip_l_path,
            use_diffusion_model=body.use_diffusion_model,
            refresh_existing=body.refresh_existing,
        )

    @router.put("/models/{model_id}", response_model=ImageModelRecord)
    async def update_model(model_id: str, body: ImageModelUpdate):
        if service.generations.active_for(model_id=model_id):
            raise ImageError("conversation_busy", 409)
        return await run_in_threadpool(
            service.models.update_model,
            model_id,
            name=body.name,
            architecture=body.architecture,
            vae_path=body.vae_path,
            llm_path=body.llm_path,
            t5xxl_path=body.t5xxl_path,
            clip_l_path=body.clip_l_path,
            use_diffusion_model=body.use_diffusion_model,
            fields_set=set(body.model_fields_set),
        )

    @router.delete("/models/{model_id}", response_model=dict[str, str])
    async def delete_model(model_id: str, delete_file: bool = False):
        if service.generations.active_for(model_id=model_id):
            raise ImageError("conversation_busy", 409)
        await run_in_threadpool(service.models.remove, model_id, delete_file=delete_file)
        return {"status": "removed"}

    @router.post("/generations", response_model=ImageGenerationRecord, status_code=202)
    async def create_generation(body: ImageGenerationRequest):
        return await service.generations.submit(body)

    @router.get("/generations", response_model=list[ImageGenerationRecord])
    def list_generations(limit: int = Query(default=50, ge=1, le=200)):
        return service.store.jobs(limit=limit)

    @router.get("/generations/{job_id}", response_model=ImageGenerationRecord)
    def get_generation(job_id: str):
        return service.generations.record(job_id)

    @router.post("/generations/{job_id}/cancel", response_model=ImageGenerationRecord)
    async def cancel_generation(job_id: str):
        return await service.generations.cancel(job_id)

    @router.get(
        "/generations/{job_id}/stream",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {}}}},
    )
    async def stream_generation(job_id: str, request: Request, cancel_on_disconnect: bool = False):
        service.generations.record(job_id)

        async def snapshots():
            previous = -1
            try:
                while True:
                    record = await run_in_threadpool(service.generations.record, job_id)
                    if record.sequence != previous:
                        previous = record.sequence
                        yield (
                            "data: "
                            + json.dumps(record.model_dump(mode="json"), ensure_ascii=False)
                            + "\n\n"
                        )
                    if record.state in IMAGE_TERMINAL:
                        break
                    if await request.is_disconnected():
                        break
                    await asyncio.sleep(0.1)
            finally:
                if cancel_on_disconnect:
                    with anyio.CancelScope(shield=True):
                        await service.generations.cancel(job_id)

        return StreamingResponse(
            snapshots(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/gallery", response_model=list[ImageRecord])
    def list_gallery(
        query: str = Query(default="", max_length=256),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ):
        return service.store.images(query=query, limit=limit, offset=offset)

    @router.get("/gallery/{image_id}", response_model=ImageRecord)
    def get_image(image_id: str):
        return service.store.image(image_id)

    @router.get("/gallery/{image_id}/file")
    def get_image_file(image_id: str, download: bool = False):
        record, path = service.generations.image_file_path(image_id)
        disposition = "attachment" if download else "inline"
        return FileResponse(
            path,
            media_type="image/png",
            headers={
                "Content-Disposition": f'{disposition}; filename="{record.filename}"',
                "Cache-Control": "private, max-age=3600",
            },
        )

    @router.delete("/gallery/{image_id}", response_model=dict[str, str])
    async def delete_image(image_id: str):
        await run_in_threadpool(service.generations.delete_image, image_id)
        return {"status": "removed"}

    @router.get("/stats", response_model=ImageStats)
    def stats():
        return service.generations.stats()

    return router


def vram_routes(orchestrator: VRAMOrchestrator) -> APIRouter:
    router = APIRouter(prefix="/api/v1/vram", tags=["VRAM Orchestrator"])

    @router.get("/status", response_model=VRAMStatus)
    async def vram_status():
        return await orchestrator.status()

    @router.put("/config", response_model=VRAMStatus)
    async def update_vram_config(body: VRAMConfigUpdate):
        return await orchestrator.update_config(body)

    @router.post("/unload", response_model=VRAMStatus)
    async def unload_vram():
        return await orchestrator.unload_all()

    return router
