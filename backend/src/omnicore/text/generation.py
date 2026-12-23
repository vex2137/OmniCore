"""Durable, bounded generation jobs. Stream snapshots are never the only copy."""

import asyncio
import hashlib
import json
import logging
import time
import uuid
from contextlib import AsyncExitStack, suppress
from typing import Literal

from pydantic import Field

from omnicore.jobs import start_job
from omnicore.schemas import ServerEvent, WireModel
from omnicore.text.artifacts import process_artifact_directives
from omnicore.text.context import (
    auto_compact_conversation_messages,
    build_artifacts_system_prompt,
    context_settings,
    estimate_prompt_tokens,
    extract_artifact_mentions,
)
from omnicore.text.conversations import Conversations, MessageRecord
from omnicore.text.models import ModelManager, load_registered_gguf
from omnicore.text.store import TextStore, timestamp
from omnicore.text.types import GenerationParameters, GenerationStatistics, TextError, TextMessage

logger = logging.getLogger(__name__)
TERMINAL = {"completed", "cancelled", "failed", "interrupted"}
MAX_TOKENS_SAFETY_MARGIN = 256
MAX_TOKENS_MIN_FLOOR = 512


def clamp_max_tokens_for_context(
    messages: list[TextMessage],
    parameters: GenerationParameters,
    active_n_ctx: int,
    *,
    safety_margin: int = MAX_TOKENS_SAFETY_MARGIN,
) -> GenerationParameters:
    """Clamp max_tokens so prompt_tokens + max_tokens never exceeds active_n_ctx."""
    ctx_limit = max(128, int(active_n_ctx or parameters.context_size or 2048))
    prompt_tokens = estimate_prompt_tokens(messages)
    hard_remaining = ctx_limit - prompt_tokens
    if hard_remaining <= 0:
        system = estimate_prompt_tokens([m for m in messages if m.role == "system"])
        latest = estimate_prompt_tokens(messages[-1:])
        raise TextError(
            "context_limit_exceeded",
            422,
            detail=f"estimated={prompt_tokens}, limit={ctx_limit}, system={system}, last={latest}",
        )
    safe_remaining = ctx_limit - prompt_tokens - safety_margin
    budget = (
        max(MAX_TOKENS_MIN_FLOOR, safe_remaining)
        if hard_remaining >= MAX_TOKENS_MIN_FLOOR
        else hard_remaining
    )
    budget = min(budget, hard_remaining)

    requested = parameters.max_tokens
    if requested is None or requested < 0:
        effective = budget
    else:
        effective = max(1, min(requested, budget))

    if effective == parameters.max_tokens:
        return parameters
    return parameters.model_copy(update={"max_tokens": effective})


class GenerationRecord(GenerationStatistics):
    id: str
    conversation_id: str
    model_id: str
    state: Literal["queued", "running", "completed", "cancelled", "failed", "interrupted"] = (
        "queued"
    )
    parameters: GenerationParameters
    model_name: str | None = Field(default=None, max_length=1024)
    content: str = ""
    reasoning_content: str = Field(default="", max_length=1_000_000)
    sequence: int = 0
    error_code: str | None = None
    error_detail: str | None = None
    created_at: str
    updated_at: str

    def for_display(self) -> "GenerationRecord":
        """Provide a live estimate without persisting it in generation statistics."""
        if self.output_tokens is not None or self.state != "running":
            return self
        size = len(self.content.encode()) + len(self.reasoning_content.encode())
        if not size:
            return self
        return self.model_copy(
            update={"output_tokens": (size + 3) // 4, "output_tokens_source": "estimate"}
        )


class GenerationRequest(WireModel):
    continue_generation_id: str | None = Field(default=None, max_length=128)
    content: str = Field(min_length=1, max_length=250_000)
    request_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    model_id: str | None = None
    parameters: GenerationParameters | None = None
    images: list[str] = Field(default_factory=list, max_length=16)


class ContextPreviewRequest(WireModel):
    content: str = Field(default="", max_length=250_000)
    system_prompt: str = Field(default="", max_length=16384)
    context_size: int = Field(ge=128, le=1_048_576)


class ContextPreview(WireModel):
    estimated_tokens: int
    context_size: int
    system_tokens: int
    draft_tokens: int
    compacted: bool
    summary_through: str | None
    included_messages: list[str]
    artifact_versions: dict[str, int]


class GenerationManager:
    def __init__(
        self,
        store: TextStore,
        models: ModelManager,
        engines: dict,
        hub,
        timeout: float = 300,
        orchestrator=None,
        gguf_engine_resolver=None,
        artifacts=None,
    ):
        self.store, self.models, self.engines, self.hub = store, models, engines, hub
        self.orchestrator = orchestrator
        self.gguf_engine_resolver = gguf_engine_resolver
        self.artifacts = artifacts
        self.history = Conversations(store)
        self.timeout = timeout
        self.semaphore = asyncio.Semaphore(1)
        self.submission_lock = asyncio.Lock()
        self.cancellation_lock = asyncio.Lock()
        self.tasks: dict[str, asyncio.Task] = {}

    def record(self, job_id):
        return GenerationRecord.model_validate(self.store.job("generation", job_id))

    def _save(self, record):
        record.updated_at = timestamp()
        record.sequence += 1
        self.store.save_job("generation", record.id, record.model_dump(mode="json"))
        self.hub.publish(
            ServerEvent(type="generation.updated", task=record.model_dump(mode="json"))
        )

    def initialize(self):
        for item in self.store.jobs("generation"):
            if item["state"] not in TERMINAL:
                record = GenerationRecord.model_validate(item)
                record.state, record.error_code = "interrupted", "backend_restarted"
                self.store.save_job("generation", record.id, record.model_dump(mode="json"))
                self.history.save_assistant(
                    record.conversation_id,
                    record.id,
                    record.content,
                    "interrupted",
                    record.parameters,
                    model_id=record.model_id,
                    model_name=record.model_name,
                    reasoning_content=record.reasoning_content,
                    error_code=record.error_code,
                    statistics=GenerationStatistics(
                        **{key: getattr(record, key) for key in GenerationStatistics.model_fields}
                    ),
                )

    def active_for(self, *, model_id=None, conversation_id=None):
        return any(
            (model_id is None or self.record(job_id).model_id == model_id)
            and (conversation_id is None or self.record(job_id).conversation_id == conversation_id)
            and self.record(job_id).state not in TERMINAL
            for job_id in list(self.tasks)
        )

    async def submit(self, conversation_id, request: GenerationRequest):
        async with self.submission_lock:
            if getattr(self, "external_busy", lambda **_: False)(conversation_id=conversation_id):
                raise TextError("conversation_busy", 409)
            conversation = await asyncio.to_thread(self.history.get, conversation_id)
            model_id = request.model_id or conversation.model_id
            if not model_id:
                raise TextError("model_required", 422)
            model = await asyncio.to_thread(self.store.model, model_id)
            parameters = request.parameters or conversation.parameters
            if request.parameters is None:
                saved_gpu = model.metadata.get("desktop_gpu")
                if isinstance(saved_gpu, dict):
                    gpu_update = {
                        k: saved_gpu[k]
                        for k in ("device", "gpu_offload_mode", "gpu_layers")
                        if k in saved_gpu and saved_gpu[k] is not None
                    }
                    if gpu_update:
                        parameters = parameters.model_copy(update=gpu_update)
                if "desktop_context" in model.metadata:
                    parameters = parameters.model_copy(
                        update={
                            "context_size": context_settings(
                                model,
                                device=parameters.device,
                                gpu_offload_mode=parameters.gpu_offload_mode,
                            )["effective_tokens"]
                        }
                    )
                if model.backend == "ollama":
                    # Ignore inherited GGUF-only overrides after a model switch.
                    parameters = parameters.model_copy(
                        update={"device": "cpu", "gpu_layers": 0, "gpu_offload_mode": "cpu"}
                    )
            parameter_fingerprint = parameters.model_dump()
            # Preserve idempotency keys created before optional fields existed.
            if not parameters.thinking:
                parameter_fingerprint.pop("thinking", None)
            for opt_key in (
                "enable_thinking",
                "flash_attention",
                "min_p",
                "threads",
                "threads_batch",
                "kv_offload",
                "batch_size",
                "ubatch_size",
                "rope_scaling",
                "rope_scale",
                "rope_freq_base",
                "yarn_orig_ctx",
                "n_cpu_moe",
                "enable_mmproj",
                "mmproj_path",
                "mmproj_offload",
                "spec_type",
                "draft_model_path",
                "draft_gpu_layers",
                "draft_max_tokens",
            ):
                if parameter_fingerprint.get(opt_key) is None:
                    parameter_fingerprint.pop(opt_key, None)
            fingerprint_payload = {
                "conversation": conversation_id,
                "model": model_id,
                "content": request.content,
                "parameters": parameter_fingerprint,
            }
            if request.continue_generation_id is not None:
                fingerprint_payload["continue_generation_id"] = request.continue_generation_id
            if request.images:
                fingerprint_payload["images"] = [
                    hashlib.sha256(img.encode()).hexdigest()[:16] for img in request.images
                ]
            fingerprint = hashlib.sha256(
                json.dumps(fingerprint_payload, sort_keys=True).encode()
            ).hexdigest()

            def reserve():
                with self.store.db.connect() as connection, connection:
                    connection.execute("BEGIN IMMEDIATE")
                    previous = connection.execute(
                        "SELECT job_id,fingerprint FROM text_generation_keys WHERE request_key=?",
                        (request.request_key,),
                    ).fetchone()
                    if previous:
                        if previous[1] != fingerprint:
                            raise TextError("idempotency_conflict", 409)
                        return previous[0], False
                    if self.active_for(conversation_id=conversation_id):
                        raise TextError("conversation_busy", 409)
                    if len(self.tasks) >= 16:
                        raise TextError("queue_full", 429)
                    record = GenerationRecord(
                        id=uuid.uuid4().hex,
                        conversation_id=conversation_id,
                        model_id=model_id,
                        model_name=model.name,
                        context_limit_tokens=parameters.context_size,
                        parameters=parameters,
                        created_at=timestamp(),
                        updated_at=timestamp(),
                    )
                    user = MessageRecord(
                        id=uuid.uuid4().hex,
                        conversation_id=conversation_id,
                        role="user",
                        content=request.content,
                        images=list(request.images),
                        model_id=model_id,
                        model_name=model.name,
                        created_at=timestamp(),
                    )
                    connection.execute(
                        "INSERT INTO text_generation_keys VALUES(?,?,?)",
                        (request.request_key, record.id, fingerprint),
                    )
                    connection.execute(
                        "INSERT INTO text_jobs VALUES('generation',?,?)",
                        (record.id, record.model_dump_json()),
                    )
                    tail = connection.execute(
                        "SELECT id, record FROM text_messages "
                        "WHERE conversation_id=? ORDER BY seq DESC LIMIT 2",
                        (conversation_id,),
                    ).fetchall()
                    if request.continue_generation_id is not None:
                        parent = MessageRecord.model_validate_json(tail[0][1]) if tail else None
                        if (
                            not parent
                            or parent.role != "assistant"
                            or parent.status != "cancelled"
                            or parent.generation_id != request.continue_generation_id
                            or not parent.content.strip()
                        ):
                            raise TextError("continuation_unavailable", 409)
                        user.continuation_of = parent.id
                    elif len(tail) == 2:
                        last_msg = MessageRecord.model_validate_json(tail[0][1])
                        prev_msg = MessageRecord.model_validate_json(tail[1][1])
                        if (
                            last_msg.role == "assistant"
                            and last_msg.status in {"failed", "cancelled", "interrupted"}
                            and not last_msg.content.strip()
                            and prev_msg.role == "user"
                            and prev_msg.content.strip() == request.content.strip()
                        ):
                            connection.execute(
                                "DELETE FROM text_messages WHERE id IN (?,?)",
                                (tail[0][0], tail[1][0]),
                            )
                    connection.execute(
                        "INSERT INTO text_messages(id,conversation_id,record) VALUES(?,?,?)",
                        (user.id, conversation_id, user.model_dump_json()),
                    )
                    return record.id, True

            job_id, created = await asyncio.to_thread(reserve)
            if created:
                await asyncio.to_thread(
                    self.history.update, conversation_id, model_id=model_id, parameters=parameters
                )
                start_job(self.tasks, job_id, self._run(job_id, time.monotonic()))
            return self.record(job_id)

    async def _persist(self, record):
        record.updated_at = timestamp()
        record.sequence += 1
        snapshot = record.model_copy(deep=True)

        def commit_snapshot():
            with self.store.db.connect() as connection, connection:
                row = connection.execute(
                    "SELECT record FROM text_messages WHERE generation_id=?", (snapshot.id,)
                ).fetchone()
                message = (
                    MessageRecord.model_validate_json(row[0])
                    if row
                    else MessageRecord(
                        id=uuid.uuid4().hex,
                        conversation_id=snapshot.conversation_id,
                        role="assistant",
                        generation_id=snapshot.id,
                        created_at=timestamp(),
                    )
                )
                message.content, message.status = snapshot.content, snapshot.state
                message.parameters = snapshot.parameters
                message.model_id, message.model_name = snapshot.model_id, snapshot.model_name
                message.reasoning_content = snapshot.reasoning_content
                message.error_code = snapshot.error_code
                message.statistics = GenerationStatistics(
                    **{key: getattr(snapshot, key) for key in GenerationStatistics.model_fields}
                )
                connection.execute(
                    "INSERT INTO text_messages(id,conversation_id,generation_id,record) "
                    "VALUES(?,?,?,?) "
                    "ON CONFLICT(generation_id) DO UPDATE SET record=excluded.record",
                    (
                        message.id,
                        message.conversation_id,
                        message.generation_id,
                        message.model_dump_json(),
                    ),
                )
                connection.execute(
                    "UPDATE text_jobs SET record=? WHERE kind='generation' AND id=?",
                    (snapshot.model_dump_json(), snapshot.id),
                )

        writer = asyncio.create_task(asyncio.to_thread(commit_snapshot))
        try:
            await asyncio.shield(writer)
        except asyncio.CancelledError:
            await writer
            raise
        self.hub.publish(
            ServerEvent(
                type="generation.updated", task=snapshot.for_display().model_dump(mode="json")
            )
        )

    def _context_inputs(self, conversation_id, system_prompt, draft=""):
        history = self.history.messages(conversation_id)
        history_entries: list[tuple[str, TextMessage]] = []
        for idx, item in enumerate(history):
            if item.role == "assistant":
                if item.status == "completed" or (
                    item.status == "cancelled"
                    and idx + 1 < len(history)
                    and history[idx + 1].continuation_of == item.id
                ):
                    history_entries.append(
                        (
                            item.id,
                            TextMessage(
                                role=item.role,
                                content=item.content,
                                images=item.images or None,
                            ),
                        )
                    )
                continue
            if (
                item.role == "user"
                and idx + 1 < len(history)
                and history[idx + 1].role == "assistant"
                and history[idx + 1].status in {"failed", "cancelled", "interrupted"}
                and not history[idx + 1].content.strip()
            ):
                continue
            history_entries.append(
                (
                    item.id,
                    TextMessage(
                        role=item.role,
                        content=item.content,
                        images=item.images or None,
                    ),
                )
            )
        if draft:
            history_entries.append(("", TextMessage(role="user", content=draft)))
        conv_artifacts = self.artifacts.list(conversation_id) if self.artifacts is not None else []
        referenced_details = []
        if self.artifacts is not None and history_entries:
            last_user = next(
                (m.content for _, m in reversed(history_entries) if m.role == "user"), ""
            )
            for target in extract_artifact_mentions(last_user):
                try:
                    referenced_details.append(self.artifacts.get(conversation_id, target))
                except TextError:
                    continue
        artifact_prompt = (
            build_artifacts_system_prompt(
                conv_artifacts,
                mode="chat",
                referenced_details=referenced_details,
            )
            if self.artifacts is not None
            else ""
        )
        combined_system = "\n\n".join(part for part in (system_prompt, artifact_prompt) if part)
        return history_entries, conv_artifacts, combined_system

    def preview(self, conversation_id: str, request: ContextPreviewRequest) -> ContextPreview:
        """Estimate chat context without loading a model or writing summary checkpoints."""
        entries, artifacts, system = self._context_inputs(
            conversation_id, request.system_prompt, request.content
        )
        result = auto_compact_conversation_messages(
            system or None,
            entries,
            context_limit=request.context_size,
            artifacts=artifacts,
            existing_summary=self.store.get_conversation_summary(conversation_id),
        )
        return ContextPreview(
            estimated_tokens=result.after_tokens,
            context_size=request.context_size,
            system_tokens=estimate_prompt_tokens(
                [m for m in result.messages if m.role == "system"]
            ),
            draft_tokens=estimate_prompt_tokens([entries[-1][1]]) if request.content else 0,
            compacted=result.compacted,
            summary_through=result.summary_upto_message_id,
            included_messages=[key for key in result.included_ids if key],
            artifact_versions={a.id: a.version for a in artifacts},
        )

    async def _run(self, job_id, queued_at=None):
        record = self.record(job_id)
        engine = None
        unload_name = None
        acquired = False
        started = None
        try:
            await self.semaphore.acquire()
            acquired = True
            started = time.monotonic()
            if queued_at is not None:
                record.queue_seconds = started - queued_at
            async with asyncio.timeout(self.timeout):
                record.state = "running"
                await self._persist(record)
                model = await asyncio.to_thread(self.store.model, record.model_id)
                unload_name = model.location if model.backend == "ollama" else None
                engine = self.engines.get(model.backend)
                use_managed_llama_server = False
                if model.backend == "llama.cpp" and callable(self.gguf_engine_resolver):
                    from pathlib import Path

                    resolved = self.gguf_engine_resolver(Path(model.location), model)
                    if resolved is not None and getattr(resolved, "id", None) == "llama-server":
                        engine = resolved
                        use_managed_llama_server = True
                if use_managed_llama_server:
                    engine_info = None
                elif model.backend == "strata" and engine is not None:
                    engine_info = await engine.probe()
                    if not engine_info.available and (
                        getattr(engine, "profile_path", None) is not None
                        or getattr(engine, "binary", None) is not None
                    ):
                        # Managed local Strata engine will auto-start under the VRAM orchestrator.
                        engine_info = None
                    elif not engine_info.available:
                        raise TextError("engine_unavailable", 503)
                else:
                    engine_info = await engine.probe() if engine else None
                    if engine_info is None or not engine_info.available:
                        raise TextError("engine_unavailable", 503)
                history_entries, conv_artifacts, combined_system = await asyncio.to_thread(
                    self._context_inputs, record.conversation_id, record.parameters.system_prompt
                )
                effective_ctx_limit = record.parameters.context_size
                if model.backend == "strata":
                    live_ctx = getattr(engine, "context_size", None)
                    if isinstance(live_ctx, int) and live_ctx >= 512:
                        effective_ctx_limit = live_ctx
                    elif isinstance(model.metadata, dict):
                        meta_ctx = model.metadata.get("context_length")
                        if isinstance(meta_ctx, int) and meta_ctx >= 512:
                            effective_ctx_limit = meta_ctx
                record.context_limit_tokens = effective_ctx_limit
                existing_summary = await asyncio.to_thread(
                    self.store.get_conversation_summary, record.conversation_id
                )
                compaction = auto_compact_conversation_messages(
                    combined_system or None,
                    history_entries,
                    context_limit=effective_ctx_limit,
                    artifacts=conv_artifacts,
                    existing_summary=existing_summary,
                )
                messages = compaction.messages
                if (
                    compaction.summary_updated
                    and compaction.summary_text
                    and compaction.summary_upto_message_id
                ):
                    await asyncio.to_thread(
                        self.store.save_conversation_summary,
                        record.conversation_id,
                        compaction.summary_text,
                        compaction.summary_upto_message_id,
                        message_count=compaction.summary_message_count,
                    )
                if compaction.compacted:
                    self.hub.publish(
                        ServerEvent(
                            type="context_compacted",
                            task={
                                "conversation_id": record.conversation_id,
                                "source": "chat",
                                "compacted": True,
                                "stage": compaction.stage,
                                "before_tokens": compaction.before_tokens,
                                "after_tokens": compaction.after_tokens,
                                "context_limit": compaction.context_limit,
                                "before_pct": compaction.before_pct,
                                "after_pct": compaction.after_pct,
                            },
                        )
                    )
                async with AsyncExitStack() as vram_stack:
                    if self.orchestrator is not None:
                        await vram_stack.enter_async_context(
                            self.orchestrator.use("text", model_name=model.name)
                        )
                    if model.backend == "llama.cpp":
                        with self.models.open_registered_gguf(model.id) as (path, model, stream):
                            loading = time.monotonic()
                            try:
                                loaded = await load_registered_gguf(
                                    self.engines,
                                    engine,
                                    path,
                                    stream,
                                    record.parameters,
                                    managed=use_managed_llama_server,
                                    vision=any(msg.images for msg in messages),
                                )
                                if use_managed_llama_server:
                                    engine_info = loaded
                            finally:
                                record.model_load_seconds = time.monotonic() - loading
                            record.gpu_offloaded_layers = getattr(engine, "offloaded_layers", None)
                            record.gpu_total_layers = getattr(engine, "total_layers", None)
                            record.gpu_offload_mode = (
                                getattr(engine, "offload_mode", None)
                                or getattr(record.parameters, "gpu_offload_mode", None)
                                or (
                                    "cpu"
                                    if record.parameters.device == "cpu"
                                    else "auto"
                                    if record.parameters.device == "auto"
                                    else "manual"
                                )
                            )
                            record.gpu_offload_reason = getattr(engine, "offload_reason", None)
                            record.execution_device = getattr(engine, "execution_device", None)
                            record.fallback_reason = getattr(engine, "fallback_reason", None)
                            inference_started = time.monotonic()
                            stream_model = path.name if use_managed_llama_server else str(path)
                            await self._consume(
                                engine, stream_model, messages, record, inference_started, started
                            )
                    elif model.backend == "strata":
                        if not getattr(engine, "is_running", False):
                            probe_now = await engine.probe()
                            if not probe_now.available and hasattr(engine, "start_process"):
                                for other_key in ("llama.cpp", "llama-server"):
                                    other = self.engines.get(other_key)
                                    if other is None:
                                        continue
                                    if hasattr(other, "stop_process") and getattr(
                                        other, "is_running", False
                                    ):
                                        await other.stop_process()
                                    elif getattr(other, "process", None) is not None:
                                        await other.unload()
                                loading = time.monotonic()
                                profile_override = (
                                    model.metadata.get("strata_profile")
                                    if isinstance(model.metadata, dict)
                                    else None
                                )
                                try:
                                    await engine.start_process(profile_override)
                                finally:
                                    record.model_load_seconds = time.monotonic() - loading
                                started_ctx = getattr(engine, "context_size", None)
                                if (
                                    isinstance(started_ctx, int)
                                    and started_ctx >= 512
                                    and started_ctx < effective_ctx_limit
                                ):
                                    effective_ctx_limit = started_ctx
                                    record.context_limit_tokens = effective_ctx_limit
                                    recomp = auto_compact_conversation_messages(
                                        combined_system or None,
                                        history_entries,
                                        context_limit=effective_ctx_limit,
                                        artifacts=conv_artifacts,
                                        existing_summary=existing_summary,
                                    )
                                    messages = recomp.messages
                                    if (
                                        recomp.summary_updated
                                        and recomp.summary_text
                                        and recomp.summary_upto_message_id
                                    ):
                                        await asyncio.to_thread(
                                            self.store.save_conversation_summary,
                                            record.conversation_id,
                                            recomp.summary_text,
                                            recomp.summary_upto_message_id,
                                            message_count=recomp.summary_message_count,
                                        )
                                    if recomp.compacted:
                                        self.hub.publish(
                                            ServerEvent(
                                                type="context_compacted",
                                                task={
                                                    "conversation_id": record.conversation_id,
                                                    "source": "chat",
                                                    "compacted": True,
                                                    "stage": recomp.stage,
                                                    "before_tokens": recomp.before_tokens,
                                                    "after_tokens": recomp.after_tokens,
                                                    "context_limit": recomp.context_limit,
                                                    "before_pct": recomp.before_pct,
                                                    "after_pct": recomp.after_pct,
                                                },
                                            )
                                        )
                        record.execution_device = (
                            getattr(engine, "execution_device", None) or "CUDA0"
                        )
                        record.gpu_offload_mode = "auto"
                        record.gpu_offload_reason = "strata_expert_cache"
                        inference_started = time.monotonic()
                        await self._consume(
                            engine, model.location, messages, record, inference_started, started
                        )
                    else:
                        # Ollama owns device selection. CPU is only a neutral request setting.
                        record.execution_device = None
                        await self._consume(
                            engine, model.location, messages, record, started, started
                        )
                if record.content.strip():
                    if self.artifacts is not None:
                        rewritten, outcomes = await asyncio.to_thread(
                            process_artifact_directives,
                            self.artifacts,
                            record.conversation_id,
                            record.content,
                            auto_capture_fences=True,
                        )
                        if outcomes:
                            record.content = rewritten
                            for outcome in outcomes:
                                if outcome.artifact is not None:
                                    self.hub.publish(
                                        ServerEvent(
                                            type="artifact_updated",
                                            task={
                                                "conversation_id": record.conversation_id,
                                                "action": outcome.action,
                                                "artifact_id": outcome.artifact.id,
                                                "artifact": outcome.artifact.model_dump(
                                                    mode="json", exclude={"content"}
                                                ),
                                            },
                                        )
                                    )
                    model.compatibility = "tested"
                    model.capabilities = list(
                        dict.fromkeys([*model.capabilities, "text-generation"])
                    )
                    model.tested_backends = list(
                        dict.fromkeys([*model.tested_backends, model.backend])
                    )
                    model.metadata["last_inference"] = {
                        "at": timestamp(),
                        "engine_version": engine_info.version if engine_info else None,
                        "device": record.execution_device
                        if model.backend == "llama.cpp"
                        else "engine-managed",
                    }
                    await asyncio.to_thread(self.store.update_model, model)
                else:
                    raise TextError(
                        "reasoning_limit_reached"
                        if record.reasoning_content and record.finish_reason == "length"
                        else "empty_response",
                        502,
                    )
                record.state = "completed"
                record.total_task_seconds = time.monotonic() - started
                if record.generation_seconds is None:
                    record.generation_seconds = record.total_task_seconds
                record.finish_reason = record.finish_reason or "stop"
                await self._persist(record)
        except asyncio.CancelledError:
            record.state, record.error_code = "cancelled", None
            record.finish_reason = "cancelled"
            record.generation_seconds = time.monotonic() - started if started is not None else None
            await self._persist(record)
            if engine:
                cancel_fn = getattr(engine, "cancel", None)
                if callable(cancel_fn):
                    with suppress(Exception):
                        await cancel_fn()
                await engine.unload(unload_name)
            raise
        except TimeoutError:
            record.state, record.error_code = "failed", "engine_timeout"
            record.error_detail = f"Generation exceeded timeout ({int(self.timeout)}s)"
            logger.error("Generation %s timed out after %.1fs", job_id, self.timeout)
            record.generation_seconds = time.monotonic() - started if started is not None else None
            record.finish_reason = record.finish_reason or "error"
            await self._persist(record)
            if engine:
                cancel_fn = getattr(engine, "cancel", None)
                if callable(cancel_fn):
                    with suppress(Exception):
                        await cancel_fn()
                await engine.unload(unload_name)
        except TextError as exc:
            record.state, record.error_code = "failed", exc.code
            record.error_detail = exc.detail
            logger.error("Generation %s failed (%s): %s", job_id, exc.code, exc.detail or "")
            record.generation_seconds = time.monotonic() - started if started is not None else None
            record.finish_reason = record.finish_reason or "error"
            await self._persist(record)
            if engine:
                await engine.unload(unload_name)
        except Exception as exc:
            record.state, record.error_code = "failed", "generation_failed"
            record.error_detail = f"{type(exc).__name__}: {exc}"
            logger.exception("Generation %s crashed with unexpected error", job_id)
            record.generation_seconds = time.monotonic() - started if started is not None else None
            record.finish_reason = record.finish_reason or "error"
            await self._persist(record)
            if engine:
                await engine.unload(unload_name)
        finally:
            # Cleanup owns the same engine as inference. A queued client must not load it
            # while cancellation/error handling is still unloading the previous model.
            if acquired:
                self.semaphore.release()
            self.tasks.pop(job_id, None)

    async def _consume(self, engine, model, messages, record, started, task_started=None):
        base_task = task_started if task_started is not None else started
        first_token_at: float | None = None
        last_persist = 0.0
        dirty = False
        live_ctx = getattr(engine, "context_size", None)
        active_n_ctx = (
            live_ctx
            if isinstance(live_ctx, int) and live_ctx >= 512
            else (record.context_limit_tokens or record.parameters.context_size)
        )
        stream_parameters = clamp_max_tokens_for_context(messages, record.parameters, active_n_ctx)
        async for chunk in engine.stream(model, messages, stream_parameters):
            if (
                len(record.content)
                + len(record.reasoning_content)
                + len(chunk.content)
                + len(chunk.reasoning_content)
                > 1_000_000
            ):
                raise TextError("generation_limit_exceeded", 422)
            now = time.monotonic()
            elapsed = now - started
            is_first_token = False
            if chunk.content or chunk.reasoning_content:
                if first_token_at is None:
                    first_token_at = now
                    is_first_token = True
                if record.ttft_seconds is None:
                    record.ttft_seconds = elapsed
            if chunk.content and record.first_answer_seconds is None:
                record.first_answer_seconds = elapsed
            record.content += chunk.content
            record.reasoning_content += chunk.reasoning_content
            record.generation_seconds = elapsed
            record.total_task_seconds = now - base_task
            for field in (
                "input_tokens",
                "output_tokens",
                "total_tokens",
                "tokens_per_second",
                "prompt_processing_seconds",
                "prompt_tokens_per_second",
                "finish_reason",
                "gpu_offloaded_layers",
                "gpu_total_layers",
            ):
                value = getattr(chunk, field)
                if value is not None:
                    setattr(record, field, value)
            if chunk.output_tokens is not None:
                record.output_tokens_source = "engine"
            if record.gpu_offloaded_layers is not None:
                if record.gpu_offloaded_layers <= 0:
                    record.execution_device = "cpu"
                elif not record.execution_device or record.execution_device == "cpu":
                    record.execution_device = "gpu"
            if record.input_tokens is not None:
                record.last_turn_input_tokens = record.input_tokens
            if record.output_tokens is not None:
                record.last_turn_output_tokens = record.output_tokens
            if record.input_tokens is not None and record.output_tokens is not None:
                if chunk.total_tokens is None and (
                    chunk.input_tokens is not None or chunk.output_tokens is not None
                ):
                    record.total_tokens = record.input_tokens + record.output_tokens
                record.context_used_tokens = record.input_tokens + record.output_tokens
                record.peak_context_used_tokens = record.context_used_tokens
            elif record.input_tokens is not None:
                record.context_used_tokens = record.input_tokens
                record.peak_context_used_tokens = record.input_tokens
            if chunk.tokens_per_second is None and isinstance(record.output_tokens, int):
                if first_token_at is not None and record.output_tokens >= 2:
                    decode_elapsed = now - first_token_at
                    if decode_elapsed >= 0.05:
                        record.tokens_per_second = round(
                            (record.output_tokens - 1) / decode_elapsed, 2
                        )
                elif record.output_tokens > 0 and elapsed > 0 and record.tokens_per_second is None:
                    record.tokens_per_second = round(record.output_tokens / elapsed, 2)
            dirty = True
            should_flush = (
                is_first_token
                or chunk.finish_reason is not None
                or chunk.output_tokens is not None
                or (now - last_persist) >= 0.10
            )
            if should_flush:
                await self._persist(record)
                last_persist = now
                dirty = False
        if dirty:
            await self._persist(record)

    async def cancel(self, job_id):
        # Simultaneous clients must not repeatedly cancel the worker during cleanup.
        async with self.cancellation_lock:
            record = self.record(job_id)
            if record.state in TERMINAL:
                return record
            task = self.tasks.get(job_id)
            if task:
                task.cancel()
                completion = asyncio.gather(task, return_exceptions=True)
                try:
                    await asyncio.shield(completion)
                except asyncio.CancelledError:
                    await completion
                    raise
            record = self.record(job_id)
            if record.state not in TERMINAL:
                record.state = "cancelled"
                await self._persist(record)
            return record

    async def cancel_all(self) -> int:
        cancelled = 0
        for job_id in list(self.tasks):
            with suppress(TextError):
                await self.cancel(job_id)
                cancelled += 1
        return cancelled

    async def close(self):
        for job_id in list(self.tasks):
            await self.cancel(job_id)
        for engine in self.engines.values():
            await engine.stop()
