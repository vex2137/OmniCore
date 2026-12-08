"""Service facade and REST/SSE routes for isolated video generation."""

from __future__ import annotations

import asyncio
import json

import anyio
from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from omnicore.config import RuntimeConfig
from omnicore.database import Database
from omnicore.events import EventHub
from omnicore.text.files import FilePolicy
from omnicore.video.backends import (
    ExternalHttpVideoBackend,
    LocalSubprocessVideoBackend,
    VideoBackendRegistry,
)
from omnicore.video.generation import VideoGenerationManager
from omnicore.video.postprocess import FfmpegPostProcessor
from omnicore.video.store import VideoStore
from omnicore.video.types import (
    VIDEO_PRESETS,
    VIDEO_TERMINAL,
    VideoBackendsResponse,
    VideoGenerationRecord,
    VideoGenerationRequest,
    VideoPreset,
    VideoRecord,
    VideoStats,
)
from omnicore.vram import VRAMOrchestrator


class VideoService:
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
        self.store = VideoStore(db)
        self.media_dir = (
            config.video_media_dir.expanduser().absolute()
            if config.video_media_dir is not None
            else (config.data_dir.absolute() / "media" / "videos")
        )
        video_models_dir = config.data_dir.absolute() / "video_models"
        model_roots = (
            *config.model_roots,
            *config.image_model_roots,
            config.data_dir.absolute() / "image_models",
            video_models_dir,
        )
        self.registry = VideoBackendRegistry()
        self.local_backend = LocalSubprocessVideoBackend(
            config.video_cli,
            sd_cli_fallback=config.sd_cli,
            runner=config.video_runner,  # type: ignore[arg-type]
            default_model=config.video_model,
            vae_path=config.video_vae,
            t5xxl_path=config.video_t5xxl,
            clip_l_path=config.video_clip_l,
            model_policy=FilePolicy(model_roots),
            request_timeout=config.video_generation_timeout,
        )
        self.registry.register(self.local_backend)
        self.external_backend = ExternalHttpVideoBackend(
            config.video_external_url,
            api_key=config.video_external_api_key,
            poll_interval=config.video_external_poll_interval,
            request_timeout=config.video_generation_timeout,
        )
        self.registry.register(self.external_backend)
        self.postprocessor = FfmpegPostProcessor(
            config.ffmpeg_bin,
            timeout=config.video_postprocess_timeout,
        )
        self.generations = VideoGenerationManager(
            self.store,
            self.registry,
            self.postprocessor,
            orchestrator,
            hub,
            config,
            self.media_dir,
        )
        self.orchestrator.register_video(
            self.registry.unload_local,
            self.registry.loaded_local_model,
        )

    def initialize(self) -> None:
        self.store.initialize()
        self.generations.initialize()

    async def close(self) -> None:
        await self.generations.close()


def video_routes(service: VideoService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/videos", tags=["Video AI"])

    @router.get("/backends", response_model=VideoBackendsResponse)
    async def list_video_backends():
        statuses = await service.registry.probe_all()
        default_id = next((s.id for s in statuses if s.available), None)
        ffmpeg = service.postprocessor.executable()
        return VideoBackendsResponse(
            default_backend=default_id,
            ffmpeg_available=ffmpeg is not None,
            ffmpeg_path=str(ffmpeg) if ffmpeg else None,
            media_dir=str(service.media_dir),
            max_frames=service.config.video_max_frames,
            max_pixel_frames=service.config.video_max_pixel_frames,
            backends=statuses,
            presets=list(VIDEO_PRESETS),
        )

    @router.get("/presets", response_model=list[VideoPreset])
    def list_video_presets():
        return list(VIDEO_PRESETS)

    @router.post("/generations", response_model=VideoGenerationRecord, status_code=202)
    async def create_video_generation(body: VideoGenerationRequest):
        return await service.generations.submit(body)

    @router.get("/generations", response_model=list[VideoGenerationRecord])
    def list_video_generations(limit: int = Query(default=50, ge=1, le=200)):
        return service.store.jobs(limit=limit)

    @router.get("/generations/{job_id}", response_model=VideoGenerationRecord)
    def get_video_generation(job_id: str):
        return service.generations.record(job_id)

    @router.post("/generations/{job_id}/cancel", response_model=VideoGenerationRecord)
    async def cancel_video_generation(job_id: str):
        return await service.generations.cancel(job_id)

    @router.get(
        "/generations/{job_id}/stream",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {}}}},
    )
    async def stream_video_generation(
        job_id: str, request: Request, cancel_on_disconnect: bool = False
    ):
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
                    if record.state in VIDEO_TERMINAL:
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

    @router.get("/gallery", response_model=list[VideoRecord])
    def list_video_gallery(
        query: str = Query(default="", max_length=256),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ):
        return service.store.videos(query=query, limit=limit, offset=offset)

    @router.get("/gallery/{video_id}", response_model=VideoRecord)
    def get_video(video_id: str):
        return service.store.video(video_id)

    @router.get("/gallery/{video_id}/file")
    def get_video_file(video_id: str, download: bool = False):
        record, path = service.generations.video_file_path(video_id)
        disposition = "attachment" if download else "inline"
        return FileResponse(
            path,
            media_type="video/mp4",
            headers={
                "Content-Disposition": f'{disposition}; filename="{record.filename}"',
                "Cache-Control": "private, max-age=3600",
            },
        )

    @router.delete("/gallery/{video_id}", response_model=dict[str, str])
    async def delete_video(video_id: str):
        await run_in_threadpool(service.generations.delete_video, video_id)
        return {"status": "removed"}

    @router.get("/stats", response_model=VideoStats)
    def video_stats():
        return service.generations.stats()

    return router
