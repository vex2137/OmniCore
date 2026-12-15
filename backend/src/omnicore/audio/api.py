"""Service facade and REST/SSE routes for isolated audio generation (TTS, SFX, Music)."""

from __future__ import annotations

import asyncio
import json
import logging

import anyio
from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from omnicore.audio.backends import (
    AudioBackendRegistry,
    ExternalHttpAudioBackend,
    LocalSubprocessAudioBackend,
)
from omnicore.audio.generation import AudioGenerationManager
from omnicore.audio.postprocess import AudioPostProcessor
from omnicore.audio.store import AudioStore
from omnicore.audio.types import (
    AUDIO_PRESETS,
    AUDIO_TERMINAL,
    AudioCapabilitiesResponse,
    AudioError,
    AudioExternalApiStyle,
    AudioExternalConfigResponse,
    AudioExternalConfigUpdate,
    AudioGenerationRequest,
    AudioJobRecord,
    AudioStats,
)
from omnicore.config import RuntimeConfig
from omnicore.database import Database
from omnicore.events import EventHub
from omnicore.text.files import FilePolicy
from omnicore.vram import VRAMOrchestrator

logger = logging.getLogger(__name__)


class AudioService:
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
        self.store = AudioStore(db)
        self.media_dir = (
            config.audio_media_dir.expanduser().absolute()
            if config.audio_media_dir is not None
            else (config.data_dir.absolute() / "media" / "audio")
        )
        audio_models_dir = config.data_dir.absolute() / "audio_models"
        model_roots = (
            *config.model_roots,
            audio_models_dir,
        )
        self.registry = AudioBackendRegistry()
        self.local_backend = LocalSubprocessAudioBackend(
            config.audio_cli,
            runner=config.audio_runner,  # type: ignore[arg-type]
            command_template=config.audio_command_template,
            default_model=config.audio_model,
            model_policy=FilePolicy(model_roots),
            request_timeout=config.audio_generation_timeout,
        )
        self.registry.register(self.local_backend)
        self.external_backend = ExternalHttpAudioBackend(
            config.audio_external_url,
            api_key=config.audio_external_api_key,
            api_style=config.audio_external_api_style,  # type: ignore[arg-type]
            allow_private_network=config.audio_external_allow_private,
            poll_interval=config.audio_external_poll_interval,
            request_timeout=config.audio_generation_timeout,
        )
        self.registry.register(self.external_backend)
        self.postprocessor = AudioPostProcessor(
            config.ffmpeg_bin,
            timeout=config.audio_postprocess_timeout,
        )
        self.generations = AudioGenerationManager(
            self.store,
            self.registry,
            self.postprocessor,
            orchestrator,
            hub,
            config,
            self.media_dir,
        )
        self.orchestrator.register_audio(
            self.registry.unload_local,
            self.registry.loaded_local_model,
        )
        self._external_config_source: str = "env" if config.audio_external_url else "none"

    def initialize(self) -> None:
        self.store.initialize()
        self._apply_stored_external_config()
        self.generations.initialize()

    def _apply_stored_external_config(self) -> None:
        saved = self.store.get_external_config()
        if saved is None:
            self._external_config_source = "env" if self.config.audio_external_url else "none"
            return
        saved_url = saved.get("external_url")
        saved_style = str(saved.get("api_style") or "auto")
        if saved_style not in {"auto", "openai", "generic"}:
            saved_style = "auto"
        saved_allow_private = bool(saved.get("allow_private_network")) and bool(
            self.config.audio_external_allow_private
        )
        try:
            self.external_backend.configure(
                str(saved_url) if saved_url else None,
                api_style=saved_style,  # type: ignore[arg-type]
                allow_private_network=saved_allow_private,
            )
            self._external_config_source = "saved"
        except Exception as exc:
            logger.warning("Ignoring invalid persisted external audio config: %s", exc)
            self._external_config_source = "env" if self.config.audio_external_url else "none"

    def external_config_snapshot(self) -> AudioExternalConfigResponse:
        source = (
            "saved"
            if self._external_config_source == "saved"
            else ("env" if self.external_backend.endpoint_url else "none")
        )
        return AudioExternalConfigResponse(
            external_url=self.external_backend.endpoint_url,
            api_style=self.external_backend.api_style,
            allow_private_network=self.external_backend.allow_private_network,
            source=source,
            env_external_url=self.config.audio_external_url,
        )

    async def update_external_config(
        self, payload: AudioExternalConfigUpdate
    ) -> AudioExternalConfigResponse:
        if payload.reset_to_env:
            await run_in_threadpool(self.store.clear_external_config)
            self.external_backend.configure(
                self.config.audio_external_url,
                api_style=self.config.audio_external_api_style,  # type: ignore[arg-type]
                allow_private_network=self.config.audio_external_allow_private,
            )
            self._external_config_source = "env" if self.config.audio_external_url else "none"
        else:
            if payload.allow_private_network and not self.config.audio_external_allow_private:
                raise AudioError(
                    "audio_invalid_endpoint",
                    403,
                    detail=(
                        "Private network audio endpoints require "
                        "OMNICORE_AUDIO_EXTERNAL_ALLOW_PRIVATE=1 on the server."
                    ),
                )
            raw_url = (payload.external_url or "").strip() or None
            api_style: AudioExternalApiStyle = payload.api_style
            effective_allow_private = bool(
                payload.allow_private_network and self.config.audio_external_allow_private
            )
            cleaned = self.external_backend.configure(
                raw_url,
                api_style=api_style,
                allow_private_network=effective_allow_private,
            )
            await run_in_threadpool(
                self.store.save_external_config,
                external_url=cleaned,
                api_style=api_style,
                allow_private_network=effective_allow_private,
            )
            self._external_config_source = "saved"
        status = await self.external_backend.probe()
        snap = self.external_config_snapshot()
        snap.status = status
        return snap

    async def close(self) -> None:
        await self.generations.close()


def audio_routes(service: AudioService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/audio", tags=["Audio AI"])

    @router.get("/capabilities", response_model=AudioCapabilitiesResponse)
    async def get_audio_capabilities():
        statuses = await service.registry.probe_all()
        default_id = next((s.id for s in statuses if s.available), None)
        ffmpeg = service.postprocessor.executable()
        return AudioCapabilitiesResponse(
            default_backend=default_id,
            modes=["tts", "sfx", "music"],
            formats=["wav", "mp3", "ogg", "flac"],
            ffmpeg_available=ffmpeg is not None,
            ffmpeg_path=str(ffmpeg) if ffmpeg else None,
            media_dir=str(service.media_dir),
            max_duration_seconds=service.config.audio_max_duration_seconds,
            backends=statuses,
            presets=list(AUDIO_PRESETS),
        )

    @router.post("/jobs", response_model=AudioJobRecord, status_code=202)
    async def create_audio_job(body: AudioGenerationRequest):
        return await service.generations.submit(body)

    @router.get("/jobs", response_model=list[AudioJobRecord])
    def list_audio_jobs(
        mode: str = Query(default="", max_length=32),
        state: str = Query(default="", max_length=32),
        query: str = Query(default="", max_length=256),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ):
        return service.store.jobs(
            mode=mode,
            state=state,
            query=query,
            limit=limit,
            offset=offset,
        )

    @router.get("/jobs/{job_id}", response_model=AudioJobRecord)
    def get_audio_job(job_id: str):
        return service.generations.record(job_id)

    @router.post("/jobs/{job_id}/cancel", response_model=AudioJobRecord)
    async def cancel_audio_job(job_id: str):
        return await service.generations.cancel(job_id)

    @router.delete("/jobs/{job_id}", response_model=dict[str, str])
    async def delete_audio_job(job_id: str):
        await service.generations.delete_job(job_id)
        return {"status": "removed"}

    @router.get("/jobs/{job_id}/file")
    def get_audio_job_file(job_id: str, download: bool = False):
        record, path, mime_type = service.generations.audio_file_path(job_id)
        disposition = "attachment" if download else "inline"
        return FileResponse(
            path,
            media_type=mime_type,
            headers={
                "Content-Disposition": f'{disposition}; filename="{record.output_filename}"',
                "Accept-Ranges": "bytes",
                "Cache-Control": "private, max-age=3600",
            },
        )

    @router.get(
        "/events",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {}}}},
    )
    async def stream_audio_events(
        request: Request,
        job_id: str | None = Query(default=None, min_length=1, max_length=128),
        cancel_on_disconnect: bool = False,
        once: bool = False,
    ):
        if job_id is not None:
            service.generations.record(job_id)

            async def job_snapshots():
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
                        if once or record.state in AUDIO_TERMINAL:
                            break
                        if await request.is_disconnected():
                            break
                        await asyncio.sleep(0.1)
                finally:
                    if cancel_on_disconnect:
                        with anyio.CancelScope(shield=True):
                            await service.generations.cancel(job_id)

            return StreamingResponse(
                job_snapshots(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        async def global_stream():
            with service.hub.subscribe() as queue:
                recent = await run_in_threadpool(service.store.jobs, limit=10)
                initial = {
                    "type": "audio.ready",
                    "jobs": [item.model_dump(mode="json") for item in recent],
                }
                yield f"data: {json.dumps(initial, ensure_ascii=False)}\n\n"
                if once:
                    return
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=1.0)
                    except TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    if event.type == "audio.updated" and event.task is not None:
                        yield f"data: {json.dumps(event.task, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            global_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/stats", response_model=AudioStats)
    def get_audio_stats():
        return service.generations.stats()

    @router.get("/config", response_model=AudioExternalConfigResponse)
    async def get_audio_config():
        snap = service.external_config_snapshot()
        snap.status = await service.external_backend.probe()
        return snap

    @router.put("/config", response_model=AudioExternalConfigResponse)
    async def update_audio_config(body: AudioExternalConfigUpdate):
        return await service.update_external_config(body)

    return router
