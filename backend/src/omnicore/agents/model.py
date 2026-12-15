"""Existing engines, complete-response tool parsing; ordinary chat is untouched."""

import asyncio
import json
import os
import re
import time
from contextlib import AsyncExitStack
from contextvars import ContextVar
from pathlib import Path

from omnicore.agents.capabilities import capability, native_declared
from omnicore.agents.protocol import PlanUpdate
from omnicore.agents.tools import schemas
from omnicore.text.types import TextError, TextMessage

_STREAM_JSON_TOOL_RE = re.compile(r'"(?:name|tool)"\s*:\s*"([a-zA-Z0-9_-]{1,64})"')
_STREAM_XML_TOOL_RE = re.compile(r"<function=([a-zA-Z0-9_-]{1,64})>")
_STREAM_JSON_TARGET_RE = re.compile(
    r'"(?:path|url|query|expression|command)"\s*:\s*"((?:[^"\\]|\\.){1,260})"'
)
_STREAM_XML_TARGET_RE = re.compile(
    r"<parameter=(?:path|url|query|expression|command)>\s*([^\n<]{1,260})"
)


def _split_streaming_think(content: str, reasoning: str) -> tuple[str, str]:
    if reasoning or "<think>" not in content:
        return content, reasoning
    start = content.find("<think>")
    end = content.find("</think>", start + 7)
    if end >= 0:
        extracted = content[start + 7 : end].strip()
        rest = (content[:start] + content[end + 8 :]).lstrip()
        return rest, extracted
    return content[:start].strip(), content[start + 7 :].lstrip()


def _extract_streaming_tool_hint(content: str) -> tuple[str | None, str | None]:
    tool_match = _STREAM_JSON_TOOL_RE.search(content) or _STREAM_XML_TOOL_RE.search(content)
    if not tool_match:
        return None, None
    tool_name = tool_match.group(1)
    target_match = _STREAM_JSON_TARGET_RE.search(content) or _STREAM_XML_TARGET_RE.search(content)
    target = None
    if target_match:
        raw_target = target_match.group(1).strip()
        try:
            target = json.loads(f'"{raw_target}"') if "\\" in raw_target else raw_target
        except ValueError:
            target = raw_target
    return tool_name, target


class AgentModel:
    def __init__(self, service):
        self.service = service
        self.output_tokens = ContextVar("agent_output_tokens", default=0)
        self.backend_version = ContextVar("agent_backend_version", default=None)
        self.turn_metrics = ContextVar("agent_turn_metrics", default=None)

    async def turn(
        self, model, messages, parameters, protocol, tools=None, on_delta=None, on_activity=None
    ):
        service = self.service
        async with service.generations.semaphore, AsyncExitStack() as vram_stack:
            orchestrator = getattr(service, "orchestrator", None)
            if orchestrator is not None:
                await vram_stack.enter_async_context(
                    orchestrator.use("text", model_name=model.name)
                )
            engine = service.engines.get(model.backend)
            use_managed_llama_server = False
            resolver = getattr(getattr(service, "generations", None), "gguf_engine_resolver", None)
            if model.backend == "llama.cpp" and callable(resolver):
                resolved = resolver(Path(model.location), model)
                if resolved is not None and getattr(resolved, "id", None) == "llama-server":
                    engine = resolved
                    use_managed_llama_server = True
            if engine is None:
                raise TextError("engine_unavailable", 503)
            if use_managed_llama_server:
                version = getattr(engine, "version", None) or "llama-server"
            else:
                proc = getattr(engine, "process", None)
                if (
                    proc is not None
                    and proc.returncode is None
                    and getattr(engine, "version", None)
                ):
                    version = engine.version
                else:
                    info = await engine.probe()
                    if info is None or not info.available:
                        raise TextError("engine_unavailable", 503)
                    version = info.version
            self.output_tokens.set(0)
            self.backend_version.set(version)
            location = model.location
            load_seconds = None
            if model.backend == "llama.cpp":
                path = service.models.validated_reference(model.id)
                model = service.store.model(model.id)
                with service.models.policy.open(path, registered=True) as file:
                    info = os.fstat(file.fileno())
                    expected_file_size = model.metadata.get("shard_size_bytes") or model.size_bytes
                    if (
                        (info.st_dev, info.st_ino) != service.store.model_identity(model.id)
                        or info.st_size != expected_file_size
                        or (
                            model.metadata.get("file_mtime_ns") is not None
                            and info.st_mtime_ns != model.metadata["file_mtime_ns"]
                        )
                    ):
                        raise TextError("model_file_changed", 409)
                    loading = time.monotonic()
                    try:
                        if use_managed_llama_server:
                            llama_cpp = service.engines.get("llama.cpp")
                            if (
                                llama_cpp is not None
                                and llama_cpp is not engine
                                and getattr(llama_cpp, "process", None) is not None
                                and getattr(llama_cpp.process, "returncode", None) is None
                            ):
                                await llama_cpp.unload()
                            engine_info = await engine.load(path, parameters)
                            if getattr(engine_info, "version", None):
                                version = engine_info.version
                                self.backend_version.set(version)
                        else:
                            await engine.load(path, parameters, file_descriptor=file.fileno())
                    finally:
                        load_seconds = round(time.monotonic() - loading, 3)
                location = str(path)
            native = (
                protocol == "auto"
                and native_declared(model, engine)
                and capability(service, model)["status"] != "json"
            )
            if native:
                return await self.ollama(engine, location, messages, parameters, tools)
            # File/tool results are data in user messages, never system instructions.
            converted = [
                TextMessage(
                    role=m["role"] if m["role"] != "tool" else "user",
                    content=m["content"],
                    images=m.get("images") or None,
                )
                for m in messages
            ]
            content, reasoning, finish = "", "", None
            tool_calls_by_idx: dict[int, dict] = {}
            started = time.monotonic()
            first_token_at = None
            reported_input = None
            reported_output = None
            reported_prompt_sec = None
            reported_prompt_tps = None
            streamed_chunks = 0
            last_emit_at = 0.0
            last_hint: tuple[str | None, str | None] = (None, None)

            def _native_tool_hint() -> tuple[str | None, str | None]:
                if not tool_calls_by_idx:
                    return None, None
                latest = tool_calls_by_idx[max(tool_calls_by_idx)]
                fn = latest.get("function") or {}
                name = fn.get("name") or None
                args_raw = fn.get("arguments") or ""
                if not name:
                    return None, None
                target_match = _STREAM_JSON_TARGET_RE.search(args_raw)
                target = target_match.group(1).strip() if target_match else None
                return name, target

            def emit_live(force: bool = False) -> None:
                nonlocal last_emit_at, last_hint
                if on_delta is None:
                    return
                now = time.monotonic()
                vis_content, vis_reasoning = _split_streaming_think(content, reasoning)
                hint = (
                    _native_tool_hint()
                    if tool_calls_by_idx
                    else _extract_streaming_tool_hint(vis_content)
                )
                hint_changed = hint != last_hint
                if not force and not hint_changed and (now - last_emit_at) < 0.12:
                    return
                last_emit_at = now
                last_hint = hint
                elapsed = max(0.001, now - started)
                native_bytes = sum(
                    len((tc.get("function", {}).get("arguments") or "").encode("utf-8"))
                    for tc in tool_calls_by_idx.values()
                )
                total_bytes = len(content.encode("utf-8")) + native_bytes
                est_tokens = reported_output or max(
                    streamed_chunks,
                    (len(vis_content) + len(vis_reasoning) + native_bytes) // 4,
                )
                decode_elapsed = (
                    max(0.05, now - (started + first_token_at))
                    if first_token_at is not None
                    else elapsed
                )
                live_tps = (
                    round(est_tokens / decode_elapsed, 1)
                    if est_tokens >= 2 and decode_elapsed >= 0.05
                    else None
                )
                if hint[0]:
                    phase = "tool_call"
                elif vis_content.strip():
                    phase = "responding"
                elif vis_reasoning.strip():
                    phase = "thinking"
                else:
                    phase = "prompt_eval"
                on_delta(
                    {
                        "phase": phase,
                        "reasoning_content": vis_reasoning[-12000:],
                        "content_preview": vis_content[-2000:] if not hint[0] else "",
                        "tool_name": hint[0],
                        "tool_target": hint[1],
                        "bytes": total_bytes,
                        "output_tokens": est_tokens,
                        "tokens_per_second": live_tps,
                        "elapsed_ms": round(elapsed * 1000),
                    }
                )

            emit_live(force=True)
            stall_window = max(1.0, float(getattr(service.config, "generation_timeout", 300)))
            async with asyncio.timeout(stall_window) as turn_watchdog:
                async for chunk in engine.stream(location, converted, parameters):
                    tc_deltas = getattr(chunk, "tool_call_deltas", None) or []
                    has_delta = bool(chunk.content or chunk.reasoning_content or tc_deltas)
                    if has_delta:
                        turn_watchdog.reschedule(asyncio.get_running_loop().time() + stall_window)
                        if on_activity is not None:
                            on_activity()
                    is_first = has_delta and first_token_at is None
                    if is_first:
                        first_token_at = time.monotonic() - started
                    if chunk.content:
                        content += chunk.content
                        streamed_chunks += 1
                    if chunk.reasoning_content:
                        reasoning += chunk.reasoning_content
                        streamed_chunks += 1
                    for tc in tc_deltas:
                        idx = tc.get("index", 0)
                        idx = idx if isinstance(idx, int) and idx >= 0 else len(tool_calls_by_idx)
                        entry = tool_calls_by_idx.setdefault(
                            idx,
                            {
                                "id": None,
                                "type": "function",
                                "function": {"name": "", "arguments": ""},
                            },
                        )
                        if tc.get("id"):
                            entry["id"] = tc["id"]
                        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                        if isinstance(fn.get("name"), str) and fn["name"]:
                            entry["function"]["name"] += fn["name"]
                        if isinstance(fn.get("arguments"), str) and fn["arguments"]:
                            entry["function"]["arguments"] += fn["arguments"]
                        elif isinstance(fn.get("arguments"), dict):
                            entry["function"]["arguments"] = json.dumps(
                                fn["arguments"], ensure_ascii=False
                            )
                        streamed_chunks += 1
                    finish = chunk.finish_reason or finish
                    if isinstance(chunk.input_tokens, int):
                        reported_input = max(reported_input or 0, chunk.input_tokens)
                    if isinstance(chunk.output_tokens, int):
                        reported_output = max(reported_output or 0, chunk.output_tokens)
                        self.output_tokens.set(reported_output)
                    if chunk.prompt_processing_seconds is not None:
                        reported_prompt_sec = chunk.prompt_processing_seconds
                    if chunk.prompt_tokens_per_second is not None:
                        reported_prompt_tps = chunk.prompt_tokens_per_second
                    native_arg_bytes = sum(
                        len((tc["function"]["arguments"] or "").encode("utf-8"))
                        for tc in tool_calls_by_idx.values()
                    )
                    if len(content.encode("utf-8")) + native_arg_bytes > 65536:
                        raise TextError("agent_response_limit", 422)
                    if has_delta:
                        emit_live(force=bool(is_first))
            emit_live(force=True)
            if finish not in {"stop", "tool_calls"}:
                raise TextError("agent_incomplete_response", 422)
            gen_seconds = max(0.001, time.monotonic() - started)
            tps = (
                round(reported_output / gen_seconds, 2)
                if isinstance(reported_output, int) and reported_output > 0
                else None
            )
            used_ctx = (
                reported_input + reported_output
                if isinstance(reported_input, int) and isinstance(reported_output, int)
                else reported_input
                if isinstance(reported_input, int)
                else None
            )
            self.turn_metrics.set(
                {
                    "input_tokens": reported_input,
                    "output_tokens": reported_output,
                    "ttft_seconds": round(first_token_at, 3)
                    if first_token_at is not None
                    else None,
                    "prompt_processing_seconds": reported_prompt_sec,
                    "prompt_tokens_per_second": reported_prompt_tps,
                    "generation_seconds": round(gen_seconds, 3),
                    "model_load_seconds": load_seconds,
                    "tokens_per_second": tps,
                    "context_limit_tokens": parameters.context_size,
                    "context_used_tokens": used_ctx,
                    "execution_device": getattr(engine, "execution_device", None)
                    if model.backend == "llama.cpp"
                    else "cpu",
                    "gpu_offloaded_layers": getattr(engine, "offloaded_layers", None)
                    if model.backend == "llama.cpp"
                    else None,
                    "gpu_total_layers": getattr(engine, "total_layers", None)
                    if model.backend == "llama.cpp"
                    else None,
                    "gpu_offload_mode": (
                        getattr(engine, "offload_mode", None)
                        or getattr(parameters, "gpu_offload_mode", None)
                    )
                    if model.backend == "llama.cpp"
                    else "cpu",
                    "gpu_offload_reason": getattr(engine, "offload_reason", None)
                    if model.backend == "llama.cpp"
                    else None,
                    "fallback_reason": getattr(engine, "fallback_reason", None)
                    if model.backend == "llama.cpp"
                    else None,
                    "model_name": model.name,
                }
            )
            if tool_calls_by_idx:
                assembled = [tool_calls_by_idx[k] for k in sorted(tool_calls_by_idx)]
                return {"content": content, "tool_calls": assembled}, True
            return content, False

    async def ollama(self, engine, model, messages, parameters, tools=None):
        if parameters.gpu_layers or parameters.device != "cpu":
            raise TextError("unsupported_parameter", 422)
        options = {
            "temperature": parameters.temperature,
            "top_p": parameters.top_p,
            "top_k": parameters.top_k,
            "repeat_penalty": parameters.repeat_penalty,
            "num_predict": (
                -1
                if parameters.max_tokens is None or parameters.max_tokens == -1
                else parameters.max_tokens
            ),
            "num_ctx": parameters.context_size,
            "seed": parameters.seed,
        }
        # Non-streaming response is still read incrementally with a byte bound.
        async with engine.client.stream(
            "POST",
            "/api/chat",
            json={
                "model": model,
                "messages": messages,
                "stream": False,
                "think": parameters.thinking,
                "tools": [
                    *(schemas() if tools is None else tools),
                    {
                        "type": "function",
                        "function": {
                            "name": "set_plan",
                            "description": "Set or correct the bounded task plan, not file access.",
                            "parameters": PlanUpdate.model_json_schema(),
                        },
                    },
                ],
                "options": options,
            },
        ) as response:
            response.raise_for_status()
            body = bytearray()
            async for block in response.aiter_bytes():
                body.extend(block)
                if len(body) > 131072:
                    raise TextError("agent_response_limit", 422)
        result = json.loads(body)
        if not result.get("done") or result.get("done_reason") == "length":
            raise TextError("agent_incomplete_response", 422)
        count = result.get("eval_count")
        prompt_count = result.get("prompt_eval_count")
        if type(count) is int and count >= 0:
            self.output_tokens.set(count)
        turn_in = prompt_count if type(prompt_count) is int else None
        turn_out = count if type(count) is int else None
        used_ctx = turn_in + turn_out if turn_in is not None and turn_out is not None else turn_in
        self.turn_metrics.set(
            {
                "input_tokens": turn_in,
                "output_tokens": turn_out,
                "context_limit_tokens": parameters.context_size,
                "context_used_tokens": used_ctx,
                "execution_device": "cpu",
                "gpu_offloaded_layers": None,
                "gpu_total_layers": None,
                "model_name": model,
            }
        )
        return result["message"], True
