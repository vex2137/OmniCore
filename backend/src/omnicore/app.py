"""Functional foundation API; no generation routes until real adapters exist."""

import asyncio
import json
import logging
import socket
import sqlite3
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import anyio
from fastapi import FastAPI, Query, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.websockets import WebSocketDisconnect

from omnicore import __version__
from omnicore.adapters import AdapterRegistry
from omnicore.agents.api import routes as agent_routes
from omnicore.audio.api import AudioService, audio_routes
from omnicore.config import RuntimeConfig, is_loopback
from omnicore.database import Database
from omnicore.events import EventHub
from omnicore.image.api import ImageService, image_routes, vram_routes
from omnicore.localization import catalog, message
from omnicore.schemas import (
    BackendInfo,
    ClientEvent,
    ErrorDetail,
    ErrorResponse,
    Health,
    Locale,
    LocaleCatalog,
    Preferences,
    ServerEvent,
    WireModel,
)
from omnicore.security import SecurityBoundary, error_response
from omnicore.text.api import GenerationWatch, TextService, artifact_routes, routes
from omnicore.text.attachments import routes as attachment_routes
from omnicore.text.types import TextError
from omnicore.video.api import VideoService, video_routes
from omnicore.vram import VRAMOrchestrator
from omnicore.web.routes import web_routes

logger = logging.getLogger(__name__)


def _detect_lan_ipv4() -> str | None:
    """Detect primary non-loopback LAN IPv4 without sending network traffic."""
    with suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect(("192.0.2.1", 80))
        ip = sock.getsockname()[0]
        if ip and not is_loopback(ip):
            return ip
    return None


def _startup_urls(config: RuntimeConfig) -> list[str]:
    urls: list[str] = []
    if config.host in {"0.0.0.0", "::"}:  # noqa: S104 — display formatting, not binding.
        urls.append(f"http://127.0.0.1:{config.port}")
        lan_ip = _detect_lan_ipv4()
        if lan_ip:
            urls.append(f"http://{lan_ip}:{config.port}")
    else:
        host = f"[{config.host}]" if ":" in config.host else config.host
        urls.append(f"http://{host}:{config.port}")
        if not is_loopback(config.host):
            local = f"http://127.0.0.1:{config.port}"
            if local not in urls:
                urls.insert(0, local)
    return urls


class FolderEntry(WireModel):
    name: str
    path: str


class FolderBrowseResponse(WireModel):
    current: str
    parent: str | None = None
    home: str
    entries: list[FolderEntry]


def _allowed_browse_roots(config: RuntimeConfig) -> tuple[Path, ...]:
    roots: list[Path] = []
    for candidate in (Path.home(), config.data_dir, *config.model_roots):
        with suppress(OSError):
            resolved = candidate.expanduser().resolve()
            if resolved.is_dir() and resolved not in roots:
                roots.append(resolved)
    return tuple(roots)


def _browse_directory(
    config: RuntimeConfig, raw_path: str | None, *, show_hidden: bool = False
) -> FolderBrowseResponse:
    roots = _allowed_browse_roots(config)
    home = Path.home().expanduser().resolve()
    if raw_path is None or not raw_path.strip():
        target = home
    else:
        candidate = Path(raw_path.strip()).expanduser()
        if not candidate.is_absolute() or ".." in candidate.parts or candidate.is_symlink():
            raise TextError("invalid_path", 403)
        try:
            target = candidate.resolve(strict=True)
        except OSError:
            raise TextError("not_found", 404) from None
        if not target.is_dir():
            raise TextError("invalid_path", 403)
    if not any(target == root or target.is_relative_to(root) for root in roots):
        raise TextError("invalid_path", 403)

    parent: str | None = None
    cand_parent = target.parent
    if cand_parent != target and any(
        cand_parent == root or cand_parent.is_relative_to(root) for root in roots
    ):
        parent = str(cand_parent)

    entries: list[FolderEntry] = []
    try:
        children = sorted(target.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        raise TextError("invalid_path", 403) from None
    for child in children:
        if not show_hidden and child.name.startswith("."):
            continue
        if child.is_symlink():
            continue
        with suppress(OSError):
            if child.is_dir():
                entries.append(FolderEntry(name=child.name, path=str(child)))
                if len(entries) >= 250:
                    break
    return FolderBrowseResponse(
        current=str(target),
        parent=parent,
        home=str(home),
        entries=entries,
    )


def create_app(config: RuntimeConfig | None = None) -> FastAPI:
    config = config or RuntimeConfig.from_env()
    db = Database(config.data_dir)
    hub = EventHub()
    registry = AdapterRegistry()
    settings_lock = asyncio.Lock()
    vram = VRAMOrchestrator(hub, idle_unload_seconds=config.image_idle_unload_seconds)
    text = TextService(db, config, hub, orchestrator=vram)
    image = ImageService(db, config, hub, vram)
    video = VideoService(db, config, hub, vram)
    audio = AudioService(db, config, hub, vram)
    text.image_stats_provider = image.generations.stats

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await run_in_threadpool(db.initialize)
        try:
            await run_in_threadpool(text.initialize)
            await text.start_managed_engines()
            await run_in_threadpool(image.initialize)
            await run_in_threadpool(video.initialize)
            await run_in_threadpool(audio.initialize)
            urls = _startup_urls(config)
            print("\n  OmniCore Web UI ready:", flush=True)
            for url in urls:
                print(f"    {url}", flush=True)
            print("", flush=True)
            yield
        finally:
            await audio.close()
            await video.close()
            await image.close()
            await text.close()
            await vram.close()

    errors = {
        code: {"model": ErrorResponse}
        for code in [401, 403, 404, 405, 409, 413, 422, 429, 500, 502, 503, 504]
    }
    app = FastAPI(
        title="OmniCore",
        version=__version__,
        description=(
            "Local Text, Image, Video, Audio, and Agent AI backend with "
            "llama.cpp, Strata, Ollama, and stable-diffusion.cpp."
        ),
        lifespan=lifespan,
        responses=errors,
        docs_url=None,
        redoc_url=None,
    )
    app.state.db = db
    app.state.registry = registry
    app.state.hub = hub
    app.state.vram = vram
    app.state.text = text
    app.state.image = image
    app.state.video = video
    app.state.audio = audio
    app.include_router(routes(text))
    app.include_router(artifact_routes(text))
    app.include_router(agent_routes(text))
    app.include_router(attachment_routes())
    app.include_router(image_routes(image))
    app.include_router(video_routes(video))
    app.include_router(audio_routes(audio))
    app.include_router(vram_routes(vram))
    app.include_router(web_routes())

    def openapi():
        if app.openapi_schema is None:
            spec = get_openapi(
                title=app.title, version=app.version, description=app.description, routes=app.routes
            )
            spec["components"]["securitySchemes"] = {
                "BearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": (
                        "Required remotely and whenever a runtime API token is configured."
                    ),
                }
            }
            spec["security"] = [{}, {"BearerAuth": []}]
            app.openapi_schema = spec
        return app.openapi_schema

    app.openapi = openapi
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(config.allowed_origins),
        allow_methods=["GET", "PUT", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Accept-Language"],
    )
    app.add_middleware(SecurityBoundary, config=config)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        # Never echo rejected user input values; report only schema field paths and constraint text.
        parts: list[str] = []
        for err in exc.errors()[:4]:
            loc = ".".join(str(p) for p in err.get("loc", ()) if p != "body")
            err_msg = str(err.get("msg") or err.get("type") or "invalid")
            parts.append(f"{loc}: {err_msg}" if loc else err_msg)
        detail = "; ".join(parts) if parts else None
        return error_response(
            "validation_error", 422, request.headers.get("accept-language"), detail=detail
        )

    @app.exception_handler(TextError)
    async def text_error(request: Request, exc: TextError):
        return error_response(
            exc.code,
            exc.status,
            request.headers.get("accept-language"),
            detail=exc.detail,
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "internal_error")
        return error_response(code, exc.status_code, request.headers.get("accept-language"))

    @app.exception_handler(sqlite3.Error)
    async def database_error(request: Request, exc: sqlite3.Error):
        return error_response("database_unavailable", 503, request.headers.get("accept-language"))

    @app.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception):
        logger.exception("Unhandled error in %s %s", request.method, request.url.path)
        return error_response("internal_error", 500, request.headers.get("accept-language"))

    @app.get("/api/v1/health", response_model=Health, operation_id="getHealth")
    def health():
        return Health(version=__version__, database_version=db.version())

    @app.get("/api/v1/settings", response_model=Preferences, operation_id="getSettings")
    def get_settings():
        return db.preferences()

    @app.put("/api/v1/settings", response_model=Preferences, operation_id="replaceSettings")
    async def replace_settings(preferences: Preferences):
        async with settings_lock:
            saved = await run_in_threadpool(db.save_preferences, preferences)
            hub.publish(ServerEvent(type="settings.updated", settings=saved))
        return saved

    @app.get("/api/v1/locales", response_model=list[Locale], operation_id="listLocales")
    def list_locales():
        return list(Locale)

    @app.get("/api/v1/locales/{locale}", response_model=LocaleCatalog, operation_id="getLocale")
    def get_locale(locale: Locale):
        return LocaleCatalog(locale=locale, messages=catalog(locale))

    @app.get(
        "/api/v1/files/browse",
        response_model=FolderBrowseResponse,
        operation_id="browseDirectories",
    )
    async def browse_directories(
        path: str | None = Query(default=None, max_length=4096),
        show_hidden: bool = False,
    ):
        return await run_in_threadpool(_browse_directory, config, path, show_hidden=show_hidden)

    @app.get("/api/v1/backends", response_model=list[BackendInfo], operation_id="listBackends")
    async def list_backends():
        records = await registry.discover()
        for engine in text.engines.values():
            info = await engine.probe()
            if info.available:
                records.append(info)
        image_info = await image.engine.probe()
        if image_info.available:
            records.append(image_info)
        for video_status in await video.registry.probe_all():
            if video_status.available:
                records.append(video_status.info)
        for audio_status in await audio.registry.probe_all():
            if audio_status.available:
                records.append(audio_status.info)
        return records

    @app.websocket("/api/v1/events")
    async def events(websocket: WebSocket):
        subprotocol = "omnicore.v1" if "omnicore.v1" in websocket.scope["subprotocols"] else None
        await websocket.accept(subprotocol=subprotocol)
        watched: set[str] = set()

        async def sender(queue):
            while True:
                event = await queue.get()
                await websocket.send_text(event.model_dump_json(exclude_none=True))

        async def receiver(queue):
            while True:
                event = await websocket.receive()
                if event["type"] == "websocket.disconnect":
                    return
                text = event.get("text")
                if text is None:
                    await websocket.close(code=1003)
                    return
                if len(text.encode()) > config.max_body_bytes:
                    await websocket.close(code=1009)
                    return
                try:
                    data = json.loads(text)
                    if isinstance(data, dict) and data.get("type") == "generation.watch":
                        watch = GenerationWatch.model_validate(data)
                        record = await run_in_threadpool(
                            app.state.text.generations.record, watch.job_id
                        )
                        if watch.cancel_on_disconnect:
                            watched.add(watch.job_id)
                        else:
                            watched.discard(watch.job_id)
                        hub.enqueue(
                            queue,
                            ServerEvent(
                                type="generation.updated", task=record.model_dump(mode="json")
                            ),
                        )
                        continue
                    ClientEvent.model_validate(data)
                except (ValidationError, TextError, json.JSONDecodeError):
                    hub.enqueue(
                        queue,
                        ServerEvent(
                            type="error",
                            error=ErrorDetail(
                                code="validation_error",
                                message=message(
                                    "validation_error", websocket.headers.get("accept-language")
                                ),
                            ),
                        ),
                    )
                else:
                    hub.enqueue(queue, ServerEvent(type="pong"))

        with hub.subscribe() as queue:
            try:
                async with settings_lock:
                    # The initial snapshot supersedes changes queued while acquiring the lock.
                    while not queue.empty():
                        queue.get_nowait()
                    preferences = await run_in_threadpool(db.preferences)
                    # Generation events can arrive while SQLite is read; send the greeting
                    # directly before starting the queue sender so it is always first.
                    await websocket.send_text(
                        ServerEvent(type="hello", settings=preferences).model_dump_json(
                            exclude_none=True
                        )
                    )
            except sqlite3.Error:
                await websocket.send_text(
                    ServerEvent(
                        type="error",
                        error=ErrorDetail(
                            code="database_unavailable",
                            message=message(
                                "database_unavailable", websocket.headers.get("accept-language")
                            ),
                        ),
                    ).model_dump_json(exclude_none=True)
                )
                await websocket.close(code=1011)
                return
            try:
                async with anyio.create_task_group() as group:

                    async def send_events():
                        try:
                            await sender(queue)
                        except WebSocketDisconnect:
                            pass
                        finally:
                            group.cancel_scope.cancel()

                    group.start_soon(send_events)
                    try:
                        await receiver(queue)
                    except WebSocketDisconnect:
                        pass
                    finally:
                        group.cancel_scope.cancel()
            finally:
                with anyio.CancelScope(shield=True):
                    for job_id in list(watched):
                        try:
                            await app.state.text.generations.cancel(job_id)
                        except Exception as exc:
                            logger.debug(
                                "Skipping cancel for watched job %s on disconnect: %s",
                                job_id,
                                exc,
                            )

    return app
