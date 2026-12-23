"""Additive Text AI routes. Process configuration is never accepted from API clients."""

import asyncio
import json
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from typing import Literal

import anyio
from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field, field_validator
from starlette.concurrency import run_in_threadpool

from omnicore.agents.service import Agents
from omnicore.config import RuntimeConfig
from omnicore.diagnostics import HardwareSnapshot, hardware_snapshot
from omnicore.events import EventHub
from omnicore.image.types import ImageStats
from omnicore.schemas import BackendInfo, ServerEvent, WireModel
from omnicore.text import nvidia
from omnicore.text.artifacts import (
    ArtifactCreateRequest,
    ArtifactDetail,
    ArtifactPatchRequest,
    ArtifactStore,
    ArtifactSummary,
)
from omnicore.text.context import context_settings, model_context_limit
from omnicore.text.conversations import (
    AllConversationsExport,
    Conversation,
    ConversationExport,
    Conversations,
    MessageRecord,
)
from omnicore.text.downloads import (
    DownloadManager,
    DownloadRecord,
    HuggingFace,
    RemoteFile,
    is_multipart_gguf,
)
from omnicore.text.engines import LlamaEngine, LlamaServerEngine, OllamaEngine, StrataEngine
from omnicore.text.files import FilePolicy
from omnicore.text.generation import (
    TERMINAL,
    ContextPreview,
    ContextPreviewRequest,
    GenerationManager,
    GenerationRecord,
    GenerationRequest,
)
from omnicore.text.gguf import (
    discover_companion_draft,
    discover_companion_mmproj,
    discover_companion_small_draft,
)
from omnicore.text.llama_server import LlamaServerStatus, is_moe_model, should_enable_cpu_moe
from omnicore.text.models import ModelManager
from omnicore.text.offload import (
    estimate_kv_cache_bytes,
    estimate_ssm_state_bytes,
    inspect_gguf_layout,
    layout_from_metadata,
)
from omnicore.text.store import ModelRecord, TextStore
from omnicore.text.strata import (
    StrataPresetConfig,
    StrataStatus,
    discover_strata_profiles,
    list_strata_presets,
    resolve_strata_binary,
    validate_strata_profile_path,
)
from omnicore.text.types import GenerationParameters, TextError
from omnicore.vram import VRAMStatus


class ModelImport(WireModel):
    refresh_existing: bool = False
    path: str = Field(min_length=1, max_length=4096)


class ModelDelete(WireModel):
    delete_file: bool = False
    confirm_name: str | None = Field(default=None, max_length=256)


class ModelContext(WireModel):
    mode: Literal["auto", "manual"]
    manual_tokens: int = Field(default=2048, ge=128, le=1_048_576)
    rope_scaling: Literal["auto", "none", "linear", "yarn"] | None = None


class StrataStartRequest(WireModel):
    profile_path: str | None = Field(default=None, max_length=4096)
    max_context: int | None = Field(default=None, ge=512, le=262_144)


class ModelGpuSettings(WireModel):
    gpu_offload_mode: Literal["auto", "max", "manual", "cpu"] = "auto"
    gpu_layers: int = Field(default=99, ge=0, le=999)
    device: str = Field(
        default="auto",
        pattern=r"^(cpu|auto|[A-Za-z0-9][A-Za-z0-9_.:-]{0,63})$",
    )


class ConversationCreate(WireModel):
    title: str = Field(default="", max_length=256)
    model_id: str | None = None
    parameters: GenerationParameters | None = None


class ConversationUpdate(WireModel):
    pinned: bool = False
    title: str | None = Field(default=None, max_length=256)
    model_id: str | None = None
    parameters: GenerationParameters | None = None

    @field_validator("title", "parameters")
    @classmethod
    def non_null_when_provided(cls, value):
        if value is None:
            raise ValueError("This field cannot be null")
        return value


class MessageCreate(WireModel):
    role: Literal["system", "user", "assistant"] = "user"
    content: str = Field(min_length=1, max_length=60000)


class MessageUpdate(WireModel):
    content: str = Field(min_length=1, max_length=60000)
    truncate_after: bool = False


class ConversationBranch(WireModel):
    up_to_message_id: str | None = Field(default=None, max_length=128)
    title: str | None = Field(default=None, max_length=256)


class DownloadCreate(WireModel):
    repository: str = Field(min_length=1, max_length=256)
    filename: str = Field(min_length=1, max_length=2048)
    revision: str = Field(default="main", max_length=128)
    confirmed: bool = False
    expected_size: int = Field(gt=0)


class GenerationWatch(WireModel):
    type: Literal["generation.watch"]
    job_id: str = Field(min_length=1, max_length=128)
    cancel_on_disconnect: bool = True


class EngineCandidate(WireModel):
    path: str
    available: bool
    version: str | None = None
    devices: list[str] = Field(default_factory=list)
    error_code: str | None = None


class NvidiaDevice(WireModel):
    index: int
    name: str
    total_bytes: int
    free_bytes: int
    driver_version: str


class EngineDiagnostic(WireModel):
    candidates: list[EngineCandidate] = Field(default_factory=list)
    nvidia_devices: list[NvidiaDevice] = Field(default_factory=list)
    execution_device: str | None = None
    gpu_offloaded_layers: int | None = None
    fallback_reason: str | None = None
    info: BackendInfo
    executable: str | None = None
    gpu_devices: list[str] = Field(default_factory=list)


class TaskDiagnostic(WireModel):
    id: str
    model_id: str
    state: str
    error_code: str | None = None


class TextDiagnostic(WireModel):
    hardware: HardwareSnapshot
    generations: list[TaskDiagnostic]
    vram: VRAMStatus | None = None
    image_stats: ImageStats | None = None


class TextService:
    def __init__(self, db, config: RuntimeConfig, hub: EventHub, orchestrator=None):
        self.config = config
        self.orchestrator = orchestrator
        self.image_stats_provider = None
        self.store = TextStore(db)
        self.artifacts = ArtifactStore(db)
        self.hub = hub
        directory = config.data_dir.absolute() / "models"
        self.models = ModelManager(self.store, FilePolicy((*config.model_roots, directory)))
        self.llama = LlamaEngine(
            config.llama_server or config.llama_server_binary,
            cuda_executable=config.llama_cuda_server,
            chat_template=config.llama_chat_template,
            request_timeout=config.generation_timeout,
        )
        self.engines = {"llama.cpp": self.llama}
        if config.ollama_enabled:
            self.engines["ollama"] = OllamaEngine(
                config.ollama_url, timeout=config.generation_timeout
            )
        self.strata: StrataEngine | None = None
        if config.strata_enabled:
            self.strata = StrataEngine(
                config.strata_url,
                preset=config.strata_preset,
                binary=config.strata_binary,
                profile_path=config.strata_profile,
            )
            self.engines["strata"] = self.strata
        else:
            strata_bin = resolve_strata_binary(config.strata_binary)
            strata_profiles = discover_strata_profiles() if strata_bin is not None else []
            default_profile = config.strata_profile or (
                Path(strata_profiles[0]["path"]) if strata_profiles else None
            )
            if strata_bin is not None and default_profile is not None:
                self.strata = StrataEngine(
                    f"http://127.0.0.1:{config.strata_port}/v1",
                    preset=config.strata_preset,
                    binary=strata_bin,
                    profile_path=default_profile,
                    port=config.strata_port,
                )
                self.engines["strata"] = self.strata
        self.llama_server_engine: LlamaServerEngine | None = None
        if (
            config.llama_server_enabled
            or config.llama_server_autostart
            or config.llama_server_model is not None
        ):
            ls_cfg = config.to_llama_server_config()
            ls_url = (
                ls_cfg.endpoint_url
                if ls_cfg is not None
                else f"http://{config.llama_server_host}:{config.llama_server_port}/v1"
            )
            self.llama_server_engine = LlamaServerEngine(
                config=ls_cfg,
                url=ls_url,
                defaults=config,
                model_policy=self.models.policy,
            )
            self.engines["llama-server"] = self.llama_server_engine
        self.downloads = DownloadManager(
            self.store, HuggingFace(config.hf_token), directory, self.models.import_gguf
        )
        self.generations = GenerationManager(
            self.store,
            self.models,
            self.engines,
            hub,
            timeout=config.generation_timeout,
            orchestrator=orchestrator,
            gguf_engine_resolver=self.resolve_gguf_engine,
            artifacts=self.artifacts,
        )
        self.history = Conversations(self.store)
        self.agents = Agents(self)
        self.generations.external_busy = self.agents.active_for
        if self.orchestrator is not None:
            self.orchestrator.register_text(
                self._unload_all_text_engines,
                self._active_text_model_name,
            )

    def ensure_llama_server_engine(self) -> LlamaServerEngine:
        if self.llama_server_engine is None:
            ls_cfg = self.config.to_llama_server_config()
            ls_url = (
                ls_cfg.endpoint_url
                if ls_cfg is not None
                else f"http://{self.config.llama_server_host}:{self.config.llama_server_port}/v1"
            )
            self.llama_server_engine = LlamaServerEngine(
                config=ls_cfg,
                url=ls_url,
                defaults=self.config,
                model_policy=self.models.policy,
            )
            self.engines["llama-server"] = self.llama_server_engine
        return self.llama_server_engine

    def should_use_llama_server(self, path: Path | None = None, record=None) -> bool:
        if self.llama_server_engine is not None:
            return True
        if path is not None and is_multipart_gguf(path.name):
            return True
        if path is not None and is_moe_model(path) and should_enable_cpu_moe(path):
            return True
        if record is not None:
            meta = record.metadata if isinstance(record.metadata, dict) else {}
            split_count = meta.get("split_count")
            if isinstance(split_count, int) and split_count > 1:
                return True
        return False

    def resolve_gguf_engine(self, path: Path | None = None, record=None):
        if self.should_use_llama_server(path, record):
            return self.ensure_llama_server_engine()
        return self.engines.get("llama.cpp")

    async def start_managed_engines(self) -> None:
        if (
            self.config.llama_server_autostart
            and self.llama_server_engine is not None
            and self.llama_server_engine.config is not None
        ):
            await self.llama_server_engine.start()

    def _active_text_model_name(self) -> str | None:
        if self.strata is not None and self.strata.is_running:
            return self.strata.model or "strata"
        model = getattr(self.llama, "model", None)
        proc = getattr(self.llama, "process", None)
        if model and proc is not None and getattr(proc, "returncode", None) is None:
            return Path(model).name
        if (
            self.llama_server_engine is not None
            and self.llama_server_engine.is_running
            and self.llama_server_engine.config is not None
        ):
            return Path(self.llama_server_engine.config.model_path).name
        return None

    async def _unload_all_text_engines(self) -> list[int]:
        pids: list[int] = []
        if self.strata is not None:
            s_proc = self.strata.process
            if s_proc is not None and isinstance(getattr(s_proc, "pid", None), int):
                pids.append(s_proc.pid)
            stopped = await self.strata.stop_process()
            if isinstance(stopped, list):
                pids.extend(stopped)
        proc = getattr(self.llama, "process", None)
        if proc is not None and getattr(proc, "returncode", None) is None:
            pid = getattr(proc, "pid", None)
            if isinstance(pid, int):
                pids.append(pid)
        unload_fn = getattr(self.llama, "unload", None)
        if callable(unload_fn):
            await unload_fn()
        if self.llama_server_engine is not None:
            ls_proc = self.llama_server_engine.process
            if ls_proc is not None and isinstance(getattr(ls_proc, "pid", None), int):
                pids.append(ls_proc.pid)
            stopped_ls = await self.llama_server_engine.stop_process()
            if isinstance(stopped_ls, list):
                pids.extend(stopped_ls)
        ollama = self.engines.get("ollama")
        if ollama is not None:
            with suppress(Exception):
                resp = await ollama.client.get("/api/ps", timeout=2)
                if resp.status_code == 200:
                    for item in resp.json().get("models", []):
                        name = item.get("name") or item.get("model")
                        if name:
                            with suppress(Exception):
                                await ollama.unload(name)
        return list(dict.fromkeys(pids))

    def initialize(self):
        self.store.initialize()
        self.artifacts.initialize()
        self.downloads.initialize()
        self.generations.initialize()
        self.agents.initialize()

    async def close(self):
        await self.agents.close()
        await self.generations.close()
        await self.downloads.close()

    def require_idle(self, *, model_id=None, conversation_id=None):
        if self.generations.active_for(
            model_id=model_id, conversation_id=conversation_id
        ) or self.agents.active_for(model_id=model_id, conversation_id=conversation_id):
            raise TextError("conversation_busy", 409)


def routes(service: TextService):
    router = APIRouter(prefix="/api/v1/text", tags=["Text AI"])

    @router.get("/diagnostics", response_model=TextDiagnostic)
    async def diagnostics():
        hardware = await run_in_threadpool(hardware_snapshot, service.config.data_dir)

        def records():
            return [
                TaskDiagnostic(**{k: record[k] for k in ("id", "model_id", "state", "error_code")})
                for record in service.store.jobs("generation")[:100]
            ]

        vram_snapshot = (
            await service.orchestrator.status() if service.orchestrator is not None else None
        )
        img_stats = (
            await run_in_threadpool(service.image_stats_provider)
            if callable(service.image_stats_provider)
            else None
        )
        return TextDiagnostic(
            hardware=hardware,
            generations=await run_in_threadpool(records),
            vram=vram_snapshot,
            image_stats=img_stats,
        )

    @router.get("/engines", response_model=list[EngineDiagnostic])
    async def engines():
        records = []
        for engine in service.engines.values():
            info = await engine.probe()
            if info.available:
                info.resources = await engine.resources()
            records.append(
                EngineDiagnostic(
                    info=info,
                    executable=str(engine.executable)
                    if isinstance(engine, LlamaEngine) and engine.executable
                    else str(engine.config.resolved_binary())
                    if isinstance(engine, LlamaServerEngine) and engine.config
                    else None,
                    gpu_devices=engine.devices if isinstance(engine, LlamaEngine) else [],
                    candidates=engine.candidates if isinstance(engine, LlamaEngine) else [],
                    nvidia_devices=await nvidia.devices()
                    if isinstance(engine, LlamaEngine)
                    else [],
                    execution_device=engine.execution_device
                    if isinstance(engine, LlamaEngine)
                    else None,
                    gpu_offloaded_layers=engine.offloaded_layers
                    if isinstance(engine, LlamaEngine)
                    else None,
                    fallback_reason=engine.fallback_reason
                    if isinstance(engine, LlamaEngine)
                    else None,
                )
            )
        return records

    @router.get("/strata/presets", response_model=list[StrataPresetConfig])
    def strata_presets():
        return list_strata_presets()

    @router.get("/strata/status", response_model=StrataStatus)
    async def strata_status():
        if service.strata is not None:
            st = await service.strata.status()
            if st.context_length is not None:
                synced = await run_in_threadpool(
                    service.models.sync_strata_profile_metadata,
                    model_name=st.model_name,
                    profile_path=st.profile_path,
                    context_length=st.context_length,
                    max_context_length=st.max_context_length,
                )
                if synced and not st.model_id:
                    st.model_id = synced[0].id
                    service.strata.active_model_id = synced[0].id
            return st
        executable = resolve_strata_binary(service.config.strata_binary)
        profiles = discover_strata_profiles() if executable is not None else []
        first_prof = profiles[0] if profiles else None
        first_ctx = first_prof.get("context_length") if first_prof else None
        first_max = first_prof.get("max_context_length") if first_prof else None
        if first_prof is not None and first_ctx is not None:
            await run_in_threadpool(
                service.models.sync_strata_profile_metadata,
                model_name=str(first_prof["model_name"]),
                profile_path=str(first_prof["path"]),
                context_length=int(first_ctx),
                max_context_length=int(first_max) if first_max else None,
            )
        return StrataStatus(
            installed=executable is not None,
            configured=first_prof is not None,
            running=False,
            available=False,
            endpoint_url=f"http://127.0.0.1:{service.config.strata_port}/v1",
            binary_path=str(executable) if executable else None,
            profile_path=str(first_prof["path"]) if first_prof else None,
            model_name=str(first_prof["model_name"]) if first_prof else None,
            context_size=int(first_ctx) if first_ctx is not None else None,
            context_length=int(first_ctx) if first_ctx is not None else None,
            max_context_length=int(first_max) if first_max is not None else None,
            available_profiles=profiles,
        )

    @router.post("/strata/start", response_model=StrataStatus)
    async def strata_start(body: StrataStartRequest | None = None):
        validated_profile: Path | None = None
        if body is not None and body.profile_path:
            configured = (
                service.strata._configured_profile
                if service.strata is not None
                else service.config.strata_profile
            )
            allowed_dirs = (
                service.strata._allowed_profile_dirs if service.strata is not None else None
            )
            validated_profile = validate_strata_profile_path(
                body.profile_path,
                allowed_dirs=allowed_dirs,
                configured_profile=configured,
            )
        if service.strata is None:
            executable = resolve_strata_binary(service.config.strata_binary)
            profiles = discover_strata_profiles() if executable is not None else []
            chosen = (
                validated_profile
                if validated_profile is not None
                else Path(profiles[0]["path"])
                if profiles
                else None
            )
            if executable is None or chosen is None:
                raise TextError(
                    "engine_unavailable",
                    503,
                    detail="Strata CLI or launch profile not found on this machine.",
                )
            service.strata = StrataEngine(
                f"http://127.0.0.1:{service.config.strata_port}/v1",
                preset=service.config.strata_preset,
                binary=executable,
                profile_path=chosen,
                port=service.config.strata_port,
            )
            service.engines["strata"] = service.strata
        service.require_idle()
        async with service.generations.submission_lock, service.generations.semaphore:
            service.require_idle()
            profile_arg = str(validated_profile) if validated_profile is not None else None
            max_ctx_arg = body.max_context if body is not None else None
            async with AsyncExitStack() as vram_stack:
                if service.orchestrator is not None:
                    await vram_stack.enter_async_context(
                        service.orchestrator.use(
                            "text", model_name=service.strata.model or "strata"
                        )
                    )
                # Release llama.cpp / llama-server VRAM cleanly before starting Strata.
                if service.llama.process is not None and service.llama.process.returncode is None:
                    await service.llama.unload()
                if (
                    service.llama_server_engine is not None
                    and service.llama_server_engine.is_running
                ):
                    await service.llama_server_engine.stop_process()
                await service.strata.start_process(profile_arg, max_context=max_ctx_arg)
            synced = await service.models.register_strata(
                service.strata,
                profile_path=str(service.strata.profile_path)
                if service.strata.profile_path
                else None,
                context_length=service.strata.context_size,
            )
            if synced:
                service.strata.active_model_id = synced[0].id
            return await service.strata.status()

    @router.post("/strata/stop", response_model=StrataStatus)
    async def strata_stop():
        if service.strata is None:
            return StrataStatus(
                installed=resolve_strata_binary(service.config.strata_binary) is not None,
                endpoint_url=f"http://127.0.0.1:{service.config.strata_port}/v1",
            )
        service.require_idle()
        async with service.generations.submission_lock, service.generations.semaphore:
            service.require_idle()
            pids = await service.strata.stop_process()
            if service.orchestrator is not None:
                await service.orchestrator.notify_text_unloaded(
                    pids if isinstance(pids, list) else []
                )
            return await service.strata.status()

    @router.post("/models/sync-strata", response_model=list[ModelRecord])
    async def sync_strata():
        if service.strata is None:
            raise TextError("engine_unavailable", 503)
        st = await service.strata.status()
        synced = await service.models.register_strata(
            service.strata,
            profile_path=st.profile_path,
            context_length=st.context_length,
            max_context_length=st.max_context_length,
        )
        if synced:
            service.strata.active_model_id = synced[0].id
        return synced

    @router.get("/llama-server/status", response_model=LlamaServerStatus)
    async def llama_server_status():
        ls = service.llama_server_engine
        llama_running = bool(
            service.llama.process is not None and service.llama.process.returncode is None
        )
        if ls is not None and (ls.is_running or not llama_running):
            return await ls.status()
        if llama_running and service.llama.process is not None:
            params = service.llama.parameters or (None, None, None, None, None)
            kv_k, kv_v = service.llama._loaded_kv_cache
            stderr_tail = [
                line.rstrip()
                for line in (service.llama._last_startup_log or "").splitlines()
                if line.strip()
            ][-15:]
            return LlamaServerStatus(
                engine="llama.cpp",
                configured=True,
                running=True,
                available=True,
                endpoint_url=str(service.llama.client.base_url) if service.llama.client else "",
                pid=service.llama.process.pid,
                version=service.llama.version,
                model_path=service.llama.model,
                binary_path=str(service.llama.executable) if service.llama.executable else None,
                gpu_layers=params[2] if isinstance(params[2], int) else None,
                cpu_moe=False,
                context_size=params[1] if isinstance(params[1], int) else None,
                cache_type_k=kv_k,
                cache_type_v=kv_v,
                stderr_tail=stderr_tail,
            )
        return LlamaServerStatus(
            engine="llama-server" if service.config.llama_server_enabled else "llama.cpp",
            configured=False,
            running=False,
            available=False,
            endpoint_url=f"http://{service.config.llama_server_host}:{service.config.llama_server_port}/v1",
        )

    @router.post("/llama-server/start", response_model=LlamaServerStatus)
    async def llama_server_start():
        if service.llama_server_engine is None or service.llama_server_engine.config is None:
            raise TextError("engine_unavailable", 503)
        service.require_idle()
        async with service.generations.submission_lock, service.generations.semaphore:
            service.require_idle()
            async with AsyncExitStack() as vram_stack:
                if service.orchestrator is not None:
                    await vram_stack.enter_async_context(
                        service.orchestrator.use(
                            "text",
                            model_name=Path(service.llama_server_engine.config.model_path).name,
                        )
                    )
                await service.llama_server_engine.start()
            return await service.llama_server_engine.status()

    @router.post("/llama-server/stop", response_model=LlamaServerStatus)
    async def llama_server_stop():
        if service.llama_server_engine is None:
            return LlamaServerStatus(
                configured=False,
                running=False,
                available=False,
                endpoint_url=f"http://{service.config.llama_server_host}:{service.config.llama_server_port}/v1",
            )
        service.require_idle()
        async with service.generations.submission_lock, service.generations.semaphore:
            service.require_idle()
            pids = await service.llama_server_engine.stop_process()
            if service.orchestrator is not None:
                await service.orchestrator.notify_text_unloaded(
                    pids if isinstance(pids, list) else []
                )
            return await service.llama_server_engine.status()

    @router.get("/status", response_model=dict[str, int])
    def status():
        with service.store.db.connect() as connection:
            version = connection.execute("SELECT version FROM text_schema WHERE id=1").fetchone()[0]
        return {
            "schema_version": version,
            "generation_concurrency": 1,
            "generation_queue_limit": 16,
        }

    def _is_model_loaded(record: ModelRecord) -> bool:
        if record.backend == "strata":
            if service.strata is None or not service.strata.is_running:
                return False
            return bool(
                service.strata.active_model_id == record.id
                or (service.strata.model and service.strata.model in {record.location, record.name})
            )
        if record.backend == "llama.cpp":
            if (
                service.llama_server_engine is not None
                and service.llama_server_engine.is_running
                and service.llama_server_engine.model == record.location
            ):
                return True
            proc = getattr(service.llama, "process", None)
            if (
                proc is not None
                and getattr(proc, "returncode", None) is None
                and service.llama.model == record.location
            ):
                return True
        return False

    def _with_gguf_layout(record: ModelRecord) -> ModelRecord:
        meta_dict = record.metadata if isinstance(record.metadata, dict) else {}
        is_loaded = _is_model_loaded(record)
        if record.backend != "llama.cpp" or record.size_bytes <= 0:
            if meta_dict.get("loaded") == is_loaded:
                return record
            return record.model_copy(update={"metadata": {**meta_dict, "loaded": is_loaded}})
        raw_inner = meta_dict.get("metadata")
        inner_meta = raw_inner if isinstance(raw_inner, dict) else {}
        arch = meta_dict.get("architecture") or inner_meta.get("general.architecture")
        layout = layout_from_metadata(inner_meta, arch, record.size_bytes)
        needs_probe = layout.get("block_count") is None or layout.get("head_count_kv") is None
        if needs_probe and record.location:
            probed = inspect_gguf_layout(Path(record.location))
            if probed:
                layout = {**layout, **{k: v for k, v in probed.items() if v is not None}}
        ctx_limit = model_context_limit(record)
        if ctx_limit:
            layout["context_length"] = ctx_limit
        updated_meta = {**meta_dict, "layout": layout, "loaded": is_loaded}
        updated_caps = list(record.capabilities)
        if record.location:
            loc = Path(record.location)
            if loc.is_file():
                target_info = {
                    "name": record.name,
                    "architecture": arch,
                    "metadata": inner_meta,
                }
                mmproj = discover_companion_mmproj(loc, target_info)
                if mmproj is not None:
                    updated_meta["mmproj_path"] = str(mmproj)
                    if "vision-input" not in updated_caps:
                        updated_caps.append("vision-input")
                draft = discover_companion_draft(loc, target_info)
                if draft is not None:
                    updated_meta["companion_draft_path"] = str(draft[0])
                    updated_meta["companion_spec_type"] = draft[1]
                small_draft = discover_companion_small_draft(loc, target_info)
                if small_draft is not None:
                    updated_meta["companion_small_draft_path"] = str(small_draft)
                if (layout.get("nextn_predict_layers") or 0) > 0:
                    updated_meta["has_builtin_mtp"] = True
        return record.model_copy(update={"metadata": updated_meta, "capabilities": updated_caps})

    @router.get("/models", response_model=list[ModelRecord])
    def models(
        query: str = Query(default="", max_length=256),
        backend: str = Query(default="", max_length=32),
        format: str = Query(default="", max_length=32),
    ):
        service.models.scan_and_recover(import_all_roots=False)
        return [_with_gguf_layout(m) for m in service.store.models(query, backend, format)]

    @router.post("/models/scan", response_model=list[ModelRecord])
    async def scan_models():
        found = await run_in_threadpool(service.models.scan_and_recover, import_all_roots=True)
        return [_with_gguf_layout(m) for m in found]

    @router.post("/models/import", response_model=ModelRecord, status_code=201)
    async def import_model(body: ModelImport):
        async with service.generations.submission_lock:
            if body.refresh_existing:
                service.require_idle()
                if service.llama.model == str(Path(body.path)):
                    await service.llama.unload()
                if (
                    service.llama_server_engine is not None
                    and service.llama_server_engine.model == str(Path(body.path))
                ):
                    await service.llama_server_engine.stop_process()
            imported = await run_in_threadpool(
                service.models.import_gguf, Path(body.path), body.refresh_existing
            )
            return _with_gguf_layout(imported)

    @router.post("/models/sync-ollama", response_model=list[ModelRecord])
    async def sync_ollama():
        engine = service.engines.get("ollama")
        if engine is None:
            raise TextError("engine_unavailable", 503)
        return await service.models.register_ollama(engine)

    @router.get("/models/{model_id}", response_model=ModelRecord)
    def model(model_id: str):
        return _with_gguf_layout(service.store.model(model_id))

    @router.get("/models/{model_id}/context")
    async def get_model_context(
        model_id: str,
        device: str | None = None,
        gpu_offload_mode: str | None = None,
    ):
        from omnicore.text import nvidia

        record = await run_in_threadpool(service.store.model, model_id)
        saved_gpu = record.metadata.get("desktop_gpu")
        has_saved_gpu = isinstance(saved_gpu, dict) and bool(saved_gpu)
        eff_device = (
            saved_gpu.get("device") if has_saved_gpu and saved_gpu.get("device") else device
        ) or record.parameters.get("device", "auto")
        eff_mode = (
            saved_gpu.get("gpu_offload_mode")
            if has_saved_gpu and saved_gpu.get("gpu_offload_mode")
            else gpu_offload_mode
        ) or record.parameters.get("gpu_offload_mode", "auto")
        raw_layers = (
            saved_gpu.get("gpu_layers")
            if has_saved_gpu and isinstance(saved_gpu.get("gpu_layers"), int)
            else record.parameters.get("gpu_layers", 99)
        )
        if record.backend == "ollama":
            eff_device, eff_mode, raw_layers = "cpu", "cpu", 0
        settings = context_settings(record, device=eff_device, gpu_offload_mode=eff_mode)
        ls_engine = service.llama_server_engine
        ls_running = bool(ls_engine is not None and ls_engine.is_running)
        ls_active = bool(
            record.backend == "llama.cpp"
            and ls_running
            and ls_engine.model == record.location
            and ls_engine.config is not None
        )
        engine = ls_engine if ls_active else service.llama
        active = ls_active or bool(
            record.backend == "llama.cpp"
            and service.llama.model == record.location
            and service.llama.parameters
            and service.llama.process
            and service.llama.process.returncode is None
        )
        running_other_model = None
        if not active:
            other_location = None
            if ls_running and ls_engine.model:
                other_location = ls_engine.model
            elif (
                service.llama.model
                and service.llama.process
                and service.llama.process.returncode is None
            ):
                other_location = service.llama.model
            if other_location:
                models = await run_in_threadpool(service.store.models)
                other = next((m for m in models if m.location == other_location), None)
                running_other_model = other.name if other else Path(other_location).name
        settings["active"] = active
        settings["applied_tokens"] = (
            ls_engine.config.context_size
            if ls_active and ls_engine.config is not None
            else (service.llama.parameters[1] if active and service.llama.parameters else None)
        )
        settings["loaded_model_name"] = record.name if active else running_other_model
        devs = await nvidia.devices()
        primary = max(devs, key=lambda d: d["total_bytes"]) if devs else None
        vram_total = primary["total_bytes"] if primary else None
        vram_free = primary["free_bytes"] if primary else None
        vram_used = (
            max(0, vram_total - vram_free)
            if (vram_total is not None and vram_free is not None)
            else None
        )
        engine_res = (
            await engine.resources()
            if (
                engine.process
                and engine.process.returncode is None
                and callable(getattr(engine, "resources", None))
            )
            else None
        )
        engine_vram = engine_res.vram_bytes if engine_res else None
        external_vram = max(0, vram_used - (engine_vram or 0)) if vram_used is not None else None
        model_est_vram = None
        if record.backend == "llama.cpp" and record.size_bytes > 0:
            meta_dict = record.metadata if isinstance(record.metadata, dict) else {}
            inner_meta = (
                meta_dict.get("metadata") if isinstance(meta_dict.get("metadata"), dict) else {}
            )
            arch = meta_dict.get("architecture") or inner_meta.get("general.architecture")
            layout = layout_from_metadata(inner_meta, arch, record.size_bytes)
            cache_k = str((record.parameters or {}).get("cache_type_k") or "f16")
            cache_v = str((record.parameters or {}).get("cache_type_v") or "f16")
            kv_offload = (record.parameters or {}).get("kv_offload")
            kv_vram_est = (
                estimate_ssm_state_bytes(layout)
                if kv_offload is False
                else estimate_kv_cache_bytes(
                    layout,
                    int(settings.get("effective_tokens") or 4096),
                    cache_type_k=cache_k,
                    cache_type_v=cache_v,
                )
            )
            model_est_vram = int(record.size_bytes) + kv_vram_est
        norm_layers = (
            0
            if eff_mode == "cpu"
            else (99 if eff_mode in ("auto", "max") and raw_layers <= 0 else raw_layers)
        )
        settings["gpu"] = {
            "configured": has_saved_gpu,
            "gpu_offload_mode": eff_mode,
            "gpu_layers": norm_layers,
            "device": "cpu" if eff_mode == "cpu" else eff_device,
            "vram_total_bytes": vram_total,
            "vram_free_bytes": vram_free,
            "vram_used_bytes": vram_used,
            "engine_vram_bytes": engine_vram,
            "external_vram_bytes": external_vram,
            "model_estimated_vram_bytes": model_est_vram,
            "applied_mode": engine.offload_mode if active else None,
            "applied_requested_layers": (
                ls_engine.config.gpu_layers
                if ls_active and ls_engine.config is not None
                else (
                    engine.parameters[2] if active and getattr(engine, "parameters", None) else None
                )
            ),
            "applied_offloaded_layers": engine.offloaded_layers if active else None,
            "applied_total_layers": engine.total_layers if active else None,
            "applied_device": engine.execution_device if active else None,
            "applied_reason": engine.offload_reason if active else None,
            "fallback_reason": engine.fallback_reason if active else None,
            "active_other_model": running_other_model,
        }
        return settings

    @router.put("/models/{model_id}/context", response_model=ModelRecord)
    async def set_model_context(model_id: str, body: ModelContext):
        async with service.generations.submission_lock:
            service.require_idle(model_id=model_id)
            record = await run_in_threadpool(service.store.model, model_id)
            saved_gpu = record.metadata.get("desktop_gpu")
            eff_dev = (
                saved_gpu.get("device") if isinstance(saved_gpu, dict) else None
            ) or record.parameters.get("device")
            eff_mode = (
                saved_gpu.get("gpu_offload_mode") if isinstance(saved_gpu, dict) else None
            ) or record.parameters.get("gpu_offload_mode")
            ctx_info = context_settings(record, device=eff_dev, gpu_offload_mode=eff_mode)
            eff_rope = body.rope_scaling or (record.parameters or {}).get("rope_scaling")
            allowed_max = (
                ctx_info["extended_maximum"]
                if eff_rope in {"auto", "linear", "yarn"}
                else ctx_info["maximum"]
            )
            if body.mode == "manual" and body.manual_tokens > allowed_max:
                raise TextError("context_limit_exceeded", 422)
            record.metadata["desktop_context"] = body.model_dump(mode="json")
            if body.rope_scaling is not None:
                merged_params = dict(record.parameters or {})
                merged_params["rope_scaling"] = body.rope_scaling
                record.parameters = merged_params
            return await run_in_threadpool(service.store.update_model, record)

    @router.put("/models/{model_id}/gpu", response_model=ModelRecord)
    async def set_model_gpu(model_id: str, body: ModelGpuSettings):
        async with service.generations.submission_lock:
            service.require_idle(model_id=model_id)
            record = await run_in_threadpool(service.store.model, model_id)
            if record.backend == "ollama":
                normalized = {"gpu_offload_mode": "cpu", "gpu_layers": 0, "device": "cpu"}
            elif body.gpu_offload_mode == "cpu" or (
                body.gpu_offload_mode == "auto" and body.device == "cpu"
            ):
                normalized = {"gpu_offload_mode": "cpu", "gpu_layers": 0, "device": "cpu"}
            else:
                if (
                    body.gpu_offload_mode == "manual"
                    and body.gpu_layers == 0
                    and body.device != "auto"
                ):
                    raise TextError("gpu_layers_required", 422)
                norm_layers = (
                    99
                    if body.gpu_offload_mode in ("auto", "max") and body.gpu_layers <= 0
                    else body.gpu_layers
                )
                normalized = {
                    "gpu_offload_mode": body.gpu_offload_mode,
                    "gpu_layers": norm_layers,
                    "device": "auto" if body.device == "cpu" else body.device,
                }
            record.metadata["desktop_gpu"] = normalized
            merged = dict(record.parameters or {})
            merged.update(normalized)
            record.parameters = merged
            return await run_in_threadpool(service.store.update_model, record)

    @router.put("/models/{model_id}/parameters", response_model=ModelRecord)
    async def model_parameters(model_id: str, body: GenerationParameters):
        async with service.generations.submission_lock:
            service.require_idle(model_id=model_id)
            record = await run_in_threadpool(service.store.model, model_id)
            record.parameters = body.model_dump(mode="json")
            return await run_in_threadpool(service.store.update_model, record)

    @router.post("/models/{model_id}/load", response_model=ModelRecord)
    async def load(model_id: str, body: GenerationParameters):
        service.require_idle()
        async with service.generations.submission_lock, service.generations.semaphore:
            service.require_idle()
            record = await run_in_threadpool(service.store.model, model_id)
            if record.backend == "strata":
                if service.strata is None:
                    raise TextError("engine_unavailable", 503)
                async with AsyncExitStack() as vram_stack:
                    if service.orchestrator is not None:
                        await vram_stack.enter_async_context(
                            service.orchestrator.use("text", model_name=record.name)
                        )
                    if (
                        service.llama.process is not None
                        and service.llama.process.returncode is None
                    ):
                        await service.llama.unload()
                    if (
                        service.llama_server_engine is not None
                        and service.llama_server_engine.is_running
                    ):
                        await service.llama_server_engine.stop_process()
                    profile_override = (
                        record.metadata.get("strata_profile")
                        if isinstance(record.metadata, dict)
                        else None
                    )
                    await service.strata.start_process(
                        profile_override, max_context=body.context_size
                    )
                    service.strata.active_model_id = record.id
                    record.capabilities = await service.strata.capabilities(record.location)
                    if service.strata.context_size:
                        st_loaded = await service.strata.status()
                        record.metadata["context_length"] = service.strata.context_size
                        if st_loaded.max_context_length:
                            record.metadata["max_context_length"] = st_loaded.max_context_length
                if record.compatibility != "tested":
                    record.compatibility = "load_verified"
                saved_params = body.model_dump(mode="json")
                if service.strata.context_size:
                    saved_params["context_size"] = service.strata.context_size
                record.parameters = saved_params
                return await run_in_threadpool(service.store.update_model, record)
            path = await run_in_threadpool(service.models.validated_reference, model_id)
            use_managed = service.should_use_llama_server(path, record)
            async with AsyncExitStack() as vram_stack:
                if service.orchestrator is not None:
                    await vram_stack.enter_async_context(
                        service.orchestrator.use("text", model_name=record.name)
                    )
                if service.strata is not None and service.strata.is_running:
                    await service.strata.stop_process()
                if use_managed:
                    if (
                        service.llama.process is not None
                        and service.llama.process.returncode is None
                    ):
                        await service.llama.unload()
                    managed = service.ensure_llama_server_engine()
                    with service.models.policy.open(path, registered=True):
                        pass
                    await managed.load(path, body)
                    record.capabilities = await managed.capabilities(str(path))
                else:
                    if (
                        service.llama_server_engine is not None
                        and service.llama_server_engine.is_running
                    ):
                        await service.llama_server_engine.stop_process()
                    with service.models.policy.open(path, registered=True) as stream:
                        await service.llama.load(path, body, file_descriptor=stream.fileno())
                    record.capabilities = await service.llama.capabilities(str(path))
            if record.compatibility != "tested":
                record.compatibility = "load_verified"
            record.parameters = body.model_dump(mode="json")
            saved = await run_in_threadpool(service.store.update_model, record)
            return _with_gguf_layout(saved)

    @router.post("/models/{model_id}/unload", response_model=dict[str, str])
    async def unload(model_id: str):
        service.require_idle()
        async with service.generations.submission_lock, service.generations.semaphore:
            service.require_idle()
            record = await run_in_threadpool(service.store.model, model_id)
            unloaded_pids: list[int] = []
            if record.backend == "strata" and service.strata is not None:
                stopped = await service.strata.stop_process()
                if isinstance(stopped, list):
                    unloaded_pids.extend(stopped)
            else:
                if record.backend == "llama.cpp" and service.llama_server_engine is not None:
                    stopped_ls = await service.llama_server_engine.stop_process()
                    if isinstance(stopped_ls, list):
                        unloaded_pids.extend(stopped_ls)
                proc = getattr(service.llama, "process", None)
                if (
                    record.backend == "llama.cpp"
                    and proc is not None
                    and getattr(proc, "returncode", None) is None
                    and isinstance(getattr(proc, "pid", None), int)
                ):
                    unloaded_pids.append(proc.pid)
                engine = service.engines.get(record.backend)
                if engine:
                    await engine.unload(record.location if record.backend == "ollama" else None)
            if service.orchestrator is not None:
                await service.orchestrator.notify_text_unloaded(unloaded_pids)
            return {"status": "unloaded"}

    @router.delete("/models/{model_id}", response_model=dict[str, str])
    async def delete_model(model_id: str, body: ModelDelete):
        service.require_idle()
        async with service.generations.submission_lock, service.generations.semaphore:
            service.require_idle()
            record = await run_in_threadpool(service.store.model, model_id)
            if service.llama.model == record.location:
                await service.llama.unload()
            if (
                service.llama_server_engine is not None
                and service.llama_server_engine.model == record.location
            ):
                await service.llama_server_engine.stop_process()
            await run_in_threadpool(service.models.remove, model_id, **body.model_dump())
            return {"status": "removed"}

    @router.get("/huggingface/search", response_model=list[dict[str, str | None]])
    async def hf_search(
        query: str = Query(default="", max_length=256),
        sort: Literal["downloads", "likes", "lastModified"] = "downloads",
    ):
        return await service.downloads.hub.search(query, sort)

    @router.get("/huggingface/details")
    async def hf_details(repository: str = Query(max_length=256)):
        return await service.downloads.hub.details(repository)

    @router.get("/huggingface/readme")
    async def hf_readme(
        repository: str = Query(max_length=256), revision: str = Query(max_length=40)
    ):
        return {"markdown": await service.downloads.hub.readme(repository, revision)}

    @router.get("/huggingface/files", response_model=list[RemoteFile])
    async def hf_files(
        repository: str = Query(max_length=256),
        revision: str = Query(default="main", max_length=128),
    ):
        return await service.downloads.hub.files(repository, revision)

    @router.post("/downloads", response_model=DownloadRecord, status_code=202)
    async def create_download(body: DownloadCreate):
        if not body.confirmed:
            raise TextError("confirmation_required", 409)
        files = await service.downloads.hub.files(body.repository, body.revision)
        source = next((file for file in files if file.filename == body.filename), None)
        if source is None:
            raise TextError("not_found", 404)
        return await service.downloads.start(
            source, confirmed=body.confirmed, expected_size=body.expected_size
        )

    @router.get("/downloads", response_model=list[DownloadRecord])
    def downloads():
        return [
            DownloadRecord.model_validate(record) for record in service.store.jobs("download")[:100]
        ]

    @router.get("/downloads/{job_id}", response_model=DownloadRecord)
    def download(job_id: str):
        return service.downloads.record(job_id)

    @router.post("/downloads/{job_id}/import", response_model=DownloadRecord)
    async def import_download(job_id: str):
        return await service.downloads.import_completed(service.downloads.record(job_id))

    @router.post("/downloads/{job_id}/cancel", response_model=DownloadRecord)
    async def cancel_download(job_id: str):
        return await service.downloads.cancel(job_id)

    @router.post("/downloads/{job_id}/resume", response_model=DownloadRecord)
    async def resume_download(job_id: str):
        return await service.downloads.resume(job_id)

    @router.post("/conversations/import", response_model=Conversation, status_code=201)
    def import_conversation(body: ConversationExport):
        return service.history.import_json(body)

    @router.post("/conversations", response_model=Conversation, status_code=201)
    def create_conversation(body: ConversationCreate):
        parameters = body.parameters
        if body.model_id:
            model = service.store.model(body.model_id)
            if parameters is None and model.parameters:
                parameters = GenerationParameters.model_validate(model.parameters)
        return service.history.create(body.title, body.model_id, parameters)

    @router.get("/conversations", response_model=list[Conversation])
    def conversations(
        query: str = Query(default="", max_length=256),
        offset: int = Query(default=0, ge=0),
        limit: int | None = Query(default=None, ge=1, le=1000),
    ):
        return service.history.list(query, offset=offset, limit=limit)

    @router.get("/conversations/export-all", response_model=AllConversationsExport)
    def export_all_conversations(include_artifacts: bool = True):
        return service.history.export_all(include_artifacts=include_artifacts)

    @router.get("/conversations/{conversation_id}", response_model=Conversation)
    def conversation(conversation_id: str):
        return service.history.get(conversation_id)

    @router.patch("/conversations/{conversation_id}", response_model=Conversation)
    async def update_conversation(conversation_id: str, body: ConversationUpdate):
        async with service.generations.submission_lock:
            service.require_idle(conversation_id=conversation_id)
            if body.model_id:
                await run_in_threadpool(service.store.model, body.model_id)
            return await run_in_threadpool(
                service.history.update, conversation_id, **body.model_dump(exclude_unset=True)
            )

    @router.delete("/conversations", response_model=dict[str, str | int])
    async def delete_all_conversations():
        async with service.generations.submission_lock:
            service.require_idle()
            removed = await run_in_threadpool(service.history.delete_all)
            service.agents.files.close()
            service.agents.files.grants.clear()
            service.agents.live.clear()
            service.agents.live_turns.clear()
            service.agents._run_started.clear()
            service.agents.tokens.clear()
            return {"status": "removed", "deleted": removed}

    @router.delete("/conversations/{conversation_id}", response_model=dict[str, str])
    async def delete_conversation(conversation_id: str):
        async with service.generations.submission_lock:
            service.require_idle(conversation_id=conversation_id)
            for grant in list(service.agents.files.grants.values()):
                if grant.active and grant.conversation_id == conversation_id:
                    service.agents.revoke_folder(grant.id, conversation_id)
            await run_in_threadpool(service.history.delete, conversation_id)
            return {"status": "removed"}

    @router.get("/conversations/{conversation_id}/messages", response_model=list[MessageRecord])
    def messages(conversation_id: str, query: str = Query(default="", max_length=256)):
        return service.history.messages(conversation_id, query)

    @router.post(
        "/conversations/{conversation_id}/messages", response_model=MessageRecord, status_code=201
    )
    async def add_message(conversation_id: str, body: MessageCreate):
        async with service.generations.submission_lock:
            service.require_idle(conversation_id=conversation_id)
            return await run_in_threadpool(
                service.history.add_message, conversation_id, **body.model_dump()
            )

    @router.delete("/conversations/{conversation_id}/messages", response_model=dict[str, str | int])
    async def clear_messages(conversation_id: str):
        async with service.generations.submission_lock:
            service.require_idle(conversation_id=conversation_id)
            deleted = await run_in_threadpool(service.history.clear_messages, conversation_id)
            return {"status": "cleared", "deleted": deleted}

    @router.patch(
        "/conversations/{conversation_id}/messages/{message_id}", response_model=MessageRecord
    )
    async def update_message(conversation_id: str, message_id: str, body: MessageUpdate):
        async with service.generations.submission_lock:
            service.require_idle(conversation_id=conversation_id)
            return await run_in_threadpool(
                service.history.update_message,
                conversation_id,
                message_id,
                body.content,
                truncate_after=body.truncate_after,
            )

    @router.delete(
        "/conversations/{conversation_id}/messages/{message_id}",
        response_model=dict[str, str | int],
    )
    async def delete_message(conversation_id: str, message_id: str, truncate_after: bool = False):
        async with service.generations.submission_lock:
            service.require_idle(conversation_id=conversation_id)
            deleted = await run_in_threadpool(
                service.history.delete_message,
                conversation_id,
                message_id,
                truncate_after=truncate_after,
            )
            return {"status": "removed", "deleted": deleted}

    @router.post(
        "/conversations/{conversation_id}/branch", response_model=Conversation, status_code=201
    )
    async def branch_conversation(conversation_id: str, body: ConversationBranch | None = None):
        payload = body or ConversationBranch()
        return await run_in_threadpool(
            service.history.branch,
            conversation_id,
            up_to_message_id=payload.up_to_message_id,
            title=payload.title,
        )

    @router.get("/conversations/{conversation_id}/export", response_model=ConversationExport)
    def export_conversation(conversation_id: str, include_artifacts: bool = True):
        return service.history.export(conversation_id, include_artifacts=include_artifacts)

    @router.post("/conversations/{conversation_id}/context-preview", response_model=ContextPreview)
    def preview_context(conversation_id: str, body: ContextPreviewRequest):
        return service.generations.preview(conversation_id, body)

    @router.post(
        "/conversations/{conversation_id}/generations",
        response_model=GenerationRecord,
        status_code=202,
    )
    async def generate(conversation_id: str, body: GenerationRequest):
        return await service.generations.submit(conversation_id, body)

    @router.post("/generations/cancel-active", response_model=dict[str, int])
    async def cancel_active_generations():
        count = await service.generations.cancel_all()
        if service.llama_server_engine is not None:
            await service.llama_server_engine.cancel()
        await service.llama.cancel()
        return {"cancelled": count}

    @router.get("/generations/{job_id}", response_model=GenerationRecord)
    def generation(job_id: str):
        return service.generations.record(job_id).for_display()

    @router.post("/generations/{job_id}/cancel", response_model=GenerationRecord)
    async def cancel(job_id: str):
        return await service.generations.cancel(job_id)

    @router.get(
        "/generations/{job_id}/stream",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {}}}},
    )
    async def stream(job_id: str, request: Request, cancel_on_disconnect: bool = True):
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
                            + json.dumps(
                                record.for_display().model_dump(mode="json"), ensure_ascii=False
                            )
                            + "\n\n"
                        )
                    if record.state in TERMINAL:
                        break
                    if await request.is_disconnected():
                        break
                    await asyncio.sleep(0.05)
            finally:
                if cancel_on_disconnect:
                    with anyio.CancelScope(shield=True):
                        await service.generations.cancel(job_id)

        return StreamingResponse(
            snapshots(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return router


def artifact_routes(service: TextService) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/conversations/{conversation_id}/artifacts",
        tags=["Code Artifacts"],
    )

    def _ensure_conversation(conversation_id: str) -> None:
        service.history.get(conversation_id)

    def _publish_artifact_event(
        conversation_id: str,
        action: str,
        artifact: ArtifactSummary | None = None,
        artifact_id: str | None = None,
    ) -> None:
        payload: dict = {"conversation_id": conversation_id, "action": action}
        if artifact is not None:
            payload["artifact"] = artifact.model_dump(mode="json", exclude={"content"})
            payload["artifact_id"] = artifact.id
        elif artifact_id is not None:
            payload["artifact_id"] = artifact_id
        service.hub.publish(ServerEvent(type="artifact_updated", task=payload))

    @router.get("", response_model=list[ArtifactSummary])
    async def list_artifacts(
        conversation_id: str,
        include_content: bool = Query(default=False),
    ):
        await run_in_threadpool(_ensure_conversation, conversation_id)
        return await run_in_threadpool(
            service.artifacts.list, conversation_id, include_content=include_content
        )

    @router.get("/{artifact_id}", response_model=ArtifactDetail)
    async def get_artifact(conversation_id: str, artifact_id: str):
        await run_in_threadpool(_ensure_conversation, conversation_id)
        return await run_in_threadpool(service.artifacts.get, conversation_id, artifact_id)

    @router.post("", response_model=ArtifactDetail, status_code=201)
    async def create_artifact(conversation_id: str, body: ArtifactCreateRequest):
        await run_in_threadpool(_ensure_conversation, conversation_id)
        detail = await run_in_threadpool(
            service.artifacts.create_or_update,
            conversation_id,
            body.filename,
            body.content,
            language=body.language,
            summary=body.summary,
        )
        summary = ArtifactSummary(**detail.model_dump(exclude={"versions", "content"}))
        _publish_artifact_event(
            conversation_id, "created" if detail.version == 1 else "patched", summary
        )
        return detail

    @router.patch("/{artifact_id}", response_model=ArtifactDetail)
    async def patch_artifact(conversation_id: str, artifact_id: str, body: ArtifactPatchRequest):
        await run_in_threadpool(_ensure_conversation, conversation_id)
        detail = await run_in_threadpool(
            service.artifacts.patch, conversation_id, artifact_id, body
        )
        summary = ArtifactSummary(**detail.model_dump(exclude={"versions", "content"}))
        _publish_artifact_event(conversation_id, "patched", summary)
        return detail

    @router.delete("/{artifact_id}", response_model=dict[str, str])
    async def delete_artifact(conversation_id: str, artifact_id: str):
        await run_in_threadpool(_ensure_conversation, conversation_id)
        await run_in_threadpool(service.artifacts.delete, conversation_id, artifact_id)
        _publish_artifact_event(conversation_id, "deleted", artifact_id=artifact_id)
        return {"status": "deleted"}

    return router
