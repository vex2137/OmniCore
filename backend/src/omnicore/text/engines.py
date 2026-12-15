"""Real engine transports. A configured executable is administrator-controlled."""

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import socket
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from omnicore.config import is_loopback
from omnicore.schemas import BackendInfo, Capability, ResourceUsage
from omnicore.text import nvidia
from omnicore.text.gguf import discover_companion_mmproj, infer_draft_spec_type
from omnicore.text.native import engine_candidates
from omnicore.text.offload import (
    MAX_OOM_RETRIES,
    estimate_auto_gpu_layers,
    extract_error_diagnostic,
    inspect_gguf_layout,
    is_cuda_oom_log,
    is_unsupported_architecture_log,
    next_stepdown_layers,
    parse_startup_layers,
    recommended_batch_sizes,
    resolve_offload_mode,
    resolve_rope_yarn_params,
)
from omnicore.text.reasoning import normalize_stream, sse_data
from omnicore.text.types import EngineModel, GenerationParameters, TextChunk, TextError, TextMessage

logger = logging.getLogger(__name__)


def engine_error(error: Exception) -> TextError:
    if isinstance(error, (ValueError, KeyError, TypeError)):
        return TextError("engine_invalid_response", 502)
    if isinstance(error, httpx.TimeoutException):
        return TextError("engine_timeout", 504)
    if isinstance(error, httpx.HTTPStatusError):
        body = error.response.text.lower()[:8192]
        if any(
            word in body for word in ["out of memory", "insufficient memory", "cudamalloc failed"]
        ):
            return TextError("out_of_memory", 503)
        if any(
            word in body
            for word in [
                "context size",
                "context window",
                "prompt is too long",
                "exceeds the available context",
            ]
        ):
            return TextError("context_limit_exceeded", 422)
        return TextError("engine_rejected_request", 502)
    return TextError("engine_unavailable", 503)


def _text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(
            part.get("text", "")
            for part in value
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    raise TextError("engine_invalid_response", 502)


def openai_chunk(item):
    if not isinstance(item, dict):
        raise TextError("engine_invalid_response", 502)
    if item.get("error"):
        raise TextError("engine_rejected_request", 502)
    choices = item.get("choices") or []
    text, reasoning, finish = "", "", None
    tool_call_deltas: list[dict] = []
    # A single requested completion; never concatenate unrelated n>1 choices.
    for choice in choices:
        if choice.get("index", 0) != 0:
            continue
        delta = choice["delta"] if "delta" in choice else choice.get("message")
        delta = delta if isinstance(delta, dict) else {}
        text += _text(delta.get("content"))
        reasoning += _text(delta.get("reasoning_content") or delta.get("reasoning"))
        raw_tc = delta.get("tool_calls")
        if isinstance(raw_tc, list):
            for tc in raw_tc:
                if isinstance(tc, dict):
                    tool_call_deltas.append(tc)
        finish = choice.get("finish_reason") or finish
    usage, timing = item.get("usage") or {}, item.get("timings") or {}
    in_tok = (
        usage.get("prompt_tokens")
        if usage.get("prompt_tokens") is not None
        else timing.get("prompt_n")
    )
    out_tok = (
        usage.get("completion_tokens")
        if usage.get("completion_tokens") is not None
        else timing.get("predicted_n")
    )
    tot_tok = usage.get("total_tokens")
    if tot_tok is None and isinstance(in_tok, int) and isinstance(out_tok, int):
        tot_tok = in_tok + out_tok
    prompt_ms = timing.get("prompt_ms")
    prompt_sec = (
        round(float(prompt_ms) / 1000.0, 3)
        if isinstance(prompt_ms, (int, float))
        and not isinstance(prompt_ms, bool)
        and prompt_ms >= 0
        else None
    )
    prompt_tps = timing.get("prompt_per_second")
    return TextChunk(
        content=text,
        reasoning_content=reasoning,
        tool_call_deltas=tool_call_deltas or None,
        input_tokens=in_tok,
        output_tokens=out_tok,
        total_tokens=tot_tok,
        tokens_per_second=timing.get("predicted_per_second"),
        prompt_processing_seconds=prompt_sec,
        prompt_tokens_per_second=prompt_tps
        if isinstance(prompt_tps, (int, float))
        and not isinstance(prompt_tps, bool)
        and prompt_tps >= 0
        else None,
        finish_reason=finish,
    )


def client_for(url: str, timeout: float = 30) -> httpx.AsyncClient:
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Engine URL must be an HTTP(S) address without credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("Engine URL must not contain a query or fragment")
    return httpx.AsyncClient(
        base_url=url.rstrip("/"),
        timeout=httpx.Timeout(timeout, connect=3, read=None),
        trust_env=not is_loopback(parsed.hostname),
        follow_redirects=False,
    )


class TextEngine(Protocol):
    id: str

    async def probe(self) -> BackendInfo: ...
    async def models(self) -> list[EngineModel]: ...
    async def capabilities(self, model: str) -> list[str]: ...
    def stream(
        self, model: str, messages: list[TextMessage], parameters: GenerationParameters
    ) -> AsyncIterator[TextChunk]: ...
    async def unload(self, model: str | None = None) -> None: ...
    async def stop(self) -> None: ...
    async def resources(self) -> ResourceUsage: ...


class OllamaEngine:
    id = "ollama"

    def __init__(self, url: str = "http://127.0.0.1:11434", *, client=None, timeout=300):
        self.client = client or client_for(url, timeout=timeout)
        self._streams: set[httpx.Response] = set()

    async def probe(self) -> BackendInfo:
        try:
            response = await self.client.get("/api/version", timeout=2)
            response.raise_for_status()
            return BackendInfo(
                id=self.id,
                version=str(response.json()["version"]),
                available=True,
                capabilities=[Capability.TEXT],
            )
        except (httpx.HTTPError, ValueError, KeyError):
            return BackendInfo(id=self.id, available=False)

    async def capabilities(self, model: str) -> list[str]:
        try:
            response = await self.client.post("/api/show", json={"model": model}, timeout=5)
            response.raise_for_status()
            known = {
                "completion": "text-generation",
                "vision": "vision-input",
                "embedding": "embeddings",
                "tools": "tool-calling",
            }
            return [
                known[item] for item in response.json().get("capabilities", []) if item in known
            ]
        except (httpx.HTTPError, ValueError):
            return []

    async def models(self) -> list[EngineModel]:
        try:
            response = await self.client.get("/api/tags", timeout=5)
            response.raise_for_status()
            records = []
            for item in response.json().get("models", []):
                license = None
                capabilities = await self.capabilities(item["name"])
                try:
                    details = await self.client.post(
                        "/api/show", json={"model": item["name"]}, timeout=5
                    )
                    details.raise_for_status()
                    raw_license = details.json().get("license")
                    license = raw_license[:16384] if isinstance(raw_license, str) else None
                except (httpx.HTTPError, ValueError):
                    pass
                records.append(
                    EngineModel(
                        name=item["name"],
                        size_bytes=item.get("size", 0),
                        quantization=item.get("details", {}).get("quantization_level"),
                        license=license,
                        capabilities=capabilities,
                    )
                )
            return records
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise engine_error(exc) from None

    async def stream(self, model, messages, parameters):
        async for chunk in normalize_stream(self._stream(model, messages, parameters)):
            yield chunk

    async def _stream(self, model, messages, parameters):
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
        try:
            async with self.client.stream(
                "POST",
                "/api/chat",
                json={
                    "model": model,
                    "messages": [item.model_dump() for item in messages],
                    "stream": True,
                    "think": parameters.thinking,
                    "options": options,
                },
            ) as response:
                if response.is_error:
                    await response.aread()
                    response.raise_for_status()
                self._streams.add(response)
                try:
                    async for line in response.aiter_lines():
                        if not line:
                            continue
                        item = json.loads(line)
                        if item.get("error"):
                            code = (
                                "out_of_memory"
                                if "memory" in str(item["error"]).lower()
                                else "engine_rejected_request"
                            )
                            raise TextError(code, 502)
                        count, duration = item.get("eval_count"), item.get("eval_duration")
                        yield TextChunk(
                            content=_text(item.get("message", {}).get("content")),
                            reasoning_content=_text(item.get("message", {}).get("thinking")),
                            finish_reason=item.get("done_reason") if item.get("done") else None,
                            input_tokens=item.get("prompt_eval_count")
                            if item.get("done")
                            else None,
                            output_tokens=count if item.get("done") else None,
                            tokens_per_second=count / (duration / 1e9)
                            if count and duration
                            else None,
                        )
                        if item.get("done"):
                            return
                    raise TextError("engine_stream_interrupted", 502)
                finally:
                    self._streams.discard(response)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise engine_error(exc) from None

    async def cancel(self) -> None:
        for response in list(self._streams):
            await response.aclose()

    async def unload(self, model=None) -> None:
        if model:
            try:
                response = await self.client.post(
                    "/api/generate",
                    json={
                        "model": model,
                        "keep_alive": 0,
                        "stream": False,
                    },
                )
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise engine_error(exc) from None

    async def resources(self) -> ResourceUsage:
        try:
            response = await self.client.get("/api/ps", timeout=2)
            response.raise_for_status()
            values = [
                item["size_vram"]
                for item in response.json().get("models", [])
                if isinstance(item.get("size_vram"), int)
            ]
            return ResourceUsage(vram_bytes=sum(values) if values else None)
        except (httpx.HTTPError, ValueError):
            return ResourceUsage()

    async def stop(self):
        await self.cancel()
        await self.client.aclose()


class LlamaEngine:
    id = "llama.cpp"

    def __init__(
        self,
        executable: Path | None = None,
        *,
        startup_timeout: float = 120,
        cuda_executable: Path | None = None,
        chat_template: str | None = None,
        request_timeout: float = 300,
    ):
        found = str(executable) if executable else shutil.which("llama-server")
        self.executable = Path(found).absolute() if found else None
        self.cuda_executable = cuda_executable.absolute() if cuda_executable else None
        self._device_executables = {}
        self._cpu_executable = self.executable
        self.candidates = []
        self.offloaded_layers = None
        self.total_layers = None
        self.offload_mode = None
        self.offload_reason = None
        self.execution_device = None
        self.fallback_reason = None
        self._last_startup_log = ""
        self.startup_timeout = startup_timeout
        self.chat_template = chat_template
        self.request_timeout = request_timeout
        self.process: asyncio.subprocess.Process | None = None
        self.client: httpx.AsyncClient | None = None
        self.model: str | None = None
        self.parameters: tuple | None = None
        self._desired_kv_cache: tuple[str, str] = ("f16", "f16")
        self._loaded_kv_cache: tuple[str, str] = ("f16", "f16")
        self._desired_extras: tuple = ()
        self._loaded_extras: tuple = ()
        self.version: str | None = None
        self.devices: list[str] = []
        self._lock = asyncio.Lock()
        self._generation_task: asyncio.Task | None = None
        self._log = None
        self._verified_text_models: set[str] = set()

    def _guarded_command(self, *arguments, executable=None):
        bootstrap = (
            [sys.executable, "--engine-guard"]
            if getattr(sys, "frozen", False)
            else [sys.executable, "-m", "omnicore.text.process_guard"]
        )
        return [
            *bootstrap,
            str(os.getpid()),
            str(executable or self.executable),
            *arguments,
        ]

    async def _command(self, *arguments: str, executable=None) -> str:
        executable = executable or self.executable
        if not executable or not executable.is_file() or not os.access(executable, os.X_OK):
            raise TextError("engine_unavailable", 503)
        try:
            process = await asyncio.create_subprocess_exec(
                *self._guarded_command(*arguments, executable=executable),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                output, _ = await asyncio.wait_for(process.communicate(), 10)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            if process.returncode:
                code = (
                    "cuda_runtime_unavailable"
                    if any(
                        value in output.lower()
                        for value in (
                            b"cannot open shared object",
                            b"error while loading shared libraries",
                            b"libcuda",
                        )
                    )
                    else "engine_unavailable"
                )
                raise TextError(code, 503)
            return output.decode(errors="replace")[:65536]
        except (OSError, TimeoutError):
            raise TextError("engine_unavailable", 503) from None

    async def probe(self) -> BackendInfo:
        available = []
        devices = {}
        # CUDA and CPU remain independent binaries: missing CUDA runtime/driver must not
        # prevent the mandatory CPU engine from starting. No shell or library-path mutation.
        candidates = []
        for executable in engine_candidates(self.cuda_executable, self.executable):
            if not executable:
                continue
            try:
                version = (await self._command("--version", executable=executable)).strip()
                output = await self._command("--list-devices", executable=executable)
                available.append((executable, version))
                detected = []
                for line in output.splitlines():
                    match = re.match(r"^\s*((?:CUDA|Vulkan|SYCL|ROCm|Metal)\d+):(?:\s|$)", line)
                    if match:
                        devices.setdefault(match[1], executable)
                        detected.append(match[1])
                candidates.append(
                    {
                        "path": str(executable),
                        "available": True,
                        "devices": detected,
                        "version": version[:1024],
                        "error_code": None,
                    }
                )
            except TextError as exc:
                if executable.is_file():
                    candidates.append(
                        {
                            "path": str(executable),
                            "available": False,
                            "devices": [],
                            "version": None,
                            "error_code": exc.code,
                        }
                    )
        self.candidates = candidates
        self._device_executables, self.devices = devices, list(devices)
        self._cpu_executable = next(
            (p for p, _ in available if p == self.executable),
            available[0][0] if available else None,
        )
        self.version = available[0][1] if available else None
        return BackendInfo(
            id=self.id,
            version=self.version,
            available=bool(available),
            capabilities=[Capability.TEXT] if available else [],
            resources=await self.resources(),
        )

    async def models(self) -> list[EngineModel]:
        return (
            [EngineModel(name=self.model, capabilities=await self.capabilities(self.model))]
            if self.model
            else []
        )

    async def capabilities(self, model: str) -> list[str]:
        # Loading a model is not proof it can generate text (e.g. embedding-only architectures).
        return (
            ["text-generation"]
            if self.model == model and model in self._verified_text_models
            else []
        )

    async def _available_vram_bytes(self, selected_device: str) -> int | None:
        if not selected_device or not selected_device.startswith("CUDA"):
            return None
        with suppress(Exception):
            gpu_list = await nvidia.devices()
            if not gpu_list:
                return None
            match = re.search(r"(\d+)$", selected_device)
            target_index = int(match[1]) if match else 0
            entry = next(
                (g for g in gpu_list if g.get("index") == target_index),
                gpu_list[0],
            )
            free = entry.get("free_bytes")
            if isinstance(free, int) and free > 0:
                return free
            total = entry.get("total_bytes")
            if isinstance(total, int) and total > 0:
                return int(total * 0.85)
        return None

    async def load(self, path: Path, parameters: GenerationParameters, file_descriptor=None):
        async with self._lock:
            self._desired_kv_cache = (parameters.cache_type_k, parameters.cache_type_v)
            mmproj = None
            if parameters.enable_mmproj is not False:
                mmproj = parameters.mmproj_path
                if not mmproj and path.is_file():
                    found_mm = discover_companion_mmproj(path)
                    if found_mm is not None:
                        mmproj = str(found_mm)
            spec_type = parameters.spec_type
            draft_path = parameters.draft_model_path
            if spec_type == "none":
                spec_type, draft_path = None, None
            elif draft_path and (not spec_type or spec_type == "auto"):
                spec_type = infer_draft_spec_type(Path(draft_path).expanduser())
            elif spec_type == "auto":
                spec_type = None

            if parameters.flash_attention is not None:
                eff_flash_attn: bool | None = parameters.flash_attention
            elif parameters.cache_type_v != "f16" or parameters.context_size >= 32768:
                eff_flash_attn = True
            else:
                eff_flash_attn = None

            eff_batch = parameters.batch_size
            eff_ubatch = parameters.ubatch_size
            if parameters.context_size >= 65536:
                rec_b, rec_ub = recommended_batch_sizes(
                    parameters.context_size,
                    is_moe=bool(parameters.n_cpu_moe),
                )
                if eff_batch is None:
                    eff_batch = rec_b
                if eff_ubatch is None:
                    eff_ubatch = rec_ub

            probe_layout = inspect_gguf_layout(path) if path.is_file() else None
            native_ctx = probe_layout.get("context_length") if probe_layout else None
            (
                eff_rope_scaling,
                eff_rope_scale,
                eff_rope_freq_base,
                eff_yarn_orig_ctx,
            ) = resolve_rope_yarn_params(
                parameters.context_size,
                native_ctx,
                rope_scaling=parameters.rope_scaling,
                rope_scale=parameters.rope_scale,
                rope_freq_base=parameters.rope_freq_base,
                yarn_orig_ctx=parameters.yarn_orig_ctx,
            )

            extras = (
                eff_flash_attn,
                parameters.threads,
                parameters.threads_batch,
                eff_ubatch,
                parameters.n_cpu_moe,
                mmproj,
                parameters.mmproj_offload,
                spec_type,
                draft_path,
                parameters.draft_gpu_layers,
                parameters.draft_max_tokens,
                parameters.kv_offload,
                eff_batch,
                eff_rope_scaling,
                eff_rope_scale,
                eff_rope_freq_base,
                eff_yarn_orig_ctx,
            )
            self._desired_extras = extras if any(item is not None for item in extras) else ()
            mode = resolve_offload_mode(parameters)
            explicit_cpu_zero = (
                parameters.gpu_offload_mode is None
                and parameters.device == "auto"
                and not parameters.gpu_layers
            )
            wants_gpu = (
                mode != "cpu"
                and not explicit_cpu_zero
                and (
                    mode in {"auto", "max"}
                    or (parameters.gpu_layers > 0 and parameters.device != "cpu")
                )
            )
            requested_device = "cpu" if (mode == "cpu" or explicit_cpu_zero) else parameters.device

            if (
                mode == "manual"
                and not parameters.gpu_layers
                and requested_device not in {"cpu", "auto"}
            ):
                raise TextError("gpu_layers_required", 422)

            if requested_device in {"cuda", "CUDA"}:
                requested_device = next(
                    (device for device in self.devices if device.startswith("CUDA")),
                    "CUDA0",
                )
            elif requested_device == "auto":
                requested_device = self.devices[0] if wants_gpu and self.devices else "cpu"

            if (
                self.process is not None
                and self.process.returncode is None
                and self.parameters is not None
                and requested_device in {"cpu", *self.devices}
            ):
                selected = self._device_executables.get(requested_device, self._cpu_executable)
                fallback = "gpu_unavailable" if wants_gpu and requested_device == "cpu" else None
                if requested_device == "cpu":
                    fast_layers = 0
                elif mode == "manual":
                    fast_layers = parameters.gpu_layers
                elif (
                    self.offload_mode == mode
                    and self.parameters[0] == str(path)
                    and self.parameters[1] == parameters.context_size
                ):
                    fast_layers = self.parameters[2]
                else:
                    fast_layers = None
                if selected is not None and fast_layers is not None:
                    desired = (
                        str(path),
                        parameters.context_size,
                        fast_layers,
                        requested_device,
                        str(selected),
                    )
                    if (
                        self.parameters == desired
                        and self._loaded_kv_cache == self._desired_kv_cache
                        and self._loaded_extras == self._desired_extras
                    ):
                        await self._load_selected(
                            path,
                            parameters.context_size,
                            selected,
                            requested_device,
                            fast_layers,
                            fallback,
                            file_descriptor,
                        )
                        return

            _result = await self.probe()
            if not _result.available:
                raise TextError("engine_unavailable", 503)

            selected_device = "cpu" if (mode == "cpu" or explicit_cpu_zero) else parameters.device
            if selected_device in {"cuda", "CUDA"}:
                selected_device = next((d for d in self.devices if d.startswith("CUDA")), "CUDA0")
            if selected_device == "auto":
                selected_device = self.devices[0] if wants_gpu and self.devices else "cpu"
            if selected_device not in {"cpu", *self.devices}:
                error = next((c["error_code"] for c in self.candidates if c["error_code"]), None)
                raise TextError(error or "gpu_unavailable", 422)
            if mode == "max" and selected_device == "cpu":
                raise TextError("gpu_unavailable", 422)
            if mode == "manual" and not parameters.gpu_layers:
                if parameters.device not in {"cpu", "auto"}:
                    raise TextError("gpu_layers_required", 422)
                selected_device = "cpu"
            selected = self._device_executables.get(selected_device, self._cpu_executable)
            if not selected:
                raise TextError("engine_unavailable", 503)

            fallback = "gpu_unavailable" if wants_gpu and selected_device == "cpu" else None
            est_total = None
            layout = None
            if (
                self.process is not None
                and selected_device != "cpu"
                and mode in ("auto", "max", "manual")
            ):
                was_gpu = bool(self.parameters and self.parameters[3] != "cpu")
                await self.unload()
                if was_gpu:
                    await asyncio.sleep(0.15)
            if selected_device == "cpu" or mode == "cpu":
                layers = 0
                reason = "cpu_mode" if mode == "cpu" else "gpu_unavailable"
            elif mode == "max":
                layout = inspect_gguf_layout(path)
                blocks = layout.get("block_count") if layout else None
                est_total = blocks + 1 if blocks else None
                layers = est_total or 999
                reason = "max_gpu"
            elif mode == "manual":
                layers = parameters.gpu_layers
                reason = "manual_layers"
            else:
                layout = probe_layout or inspect_gguf_layout(path)
                free_vram = await self._available_vram_bytes(selected_device)
                layers, est_total, reason = estimate_auto_gpu_layers(
                    path,
                    parameters.context_size,
                    parameters.gpu_layers,
                    free_vram,
                    layout,
                    cache_type_k=parameters.cache_type_k,
                    cache_type_v=parameters.cache_type_v,
                    kv_offload=parameters.kv_offload is not False,
                )

            self.offload_mode = mode
            self.offload_reason = reason
            self.total_layers = est_total
            attempts = 0
            while True:
                try:
                    await self._load_selected(
                        path,
                        parameters.context_size,
                        selected,
                        selected_device,
                        layers,
                        fallback,
                        file_descriptor,
                    )
                    self.offload_mode = mode
                    if (
                        attempts == 0
                        and selected_device != "cpu"
                        and self.offloaded_layers is not None
                        and self.total_layers
                        and self.offloaded_layers < self.total_layers
                        and layers >= self.total_layers
                        and reason in ("max_gpu", "fits_in_vram")
                    ):
                        reason = "vram_partial_offload"
                    self.offload_reason = reason
                    if self.total_layers is None and est_total is not None:
                        self.total_layers = est_total
                    return
                except TextError as exc:
                    if (
                        exc.code == "out_of_memory"
                        and mode in ("auto", "max")
                        and selected_device != "cpu"
                        and attempts < MAX_OOM_RETRIES
                    ):
                        _, detected_total = parse_startup_layers(self._last_startup_log)
                        known_total = detected_total or est_total
                        if known_total is not None:
                            est_total = known_total
                        nxt = next_stepdown_layers(layers, known_total)
                        if (
                            mode == "max"
                            and attempts >= 1
                            and layout is not None
                            and nxt is not None
                        ):
                            current_free = await self._available_vram_bytes(selected_device)
                            if current_free is not None and current_free > 0:
                                est_fit, _, _ = estimate_auto_gpu_layers(
                                    path,
                                    parameters.context_size,
                                    layers,
                                    current_free,
                                    layout,
                                    cache_type_k=parameters.cache_type_k,
                                    cache_type_v=parameters.cache_type_v,
                                    kv_offload=parameters.kv_offload is not False,
                                )
                                if 0 < est_fit < nxt:
                                    nxt = est_fit
                        if nxt is not None and nxt < layers:
                            attempts += 1
                            layers = nxt
                            reason = f"oom_retry_{attempts}"
                            continue
                    if (
                        exc.code == "gpu_offload_unverified"
                        and mode == "auto"
                        and parameters.device == "auto"
                        and selected_device != "cpu"
                        and self._cpu_executable
                    ):
                        self.offload_mode = mode
                        self.offload_reason = exc.code
                        await self._load_selected(
                            path,
                            parameters.context_size,
                            self._cpu_executable,
                            "cpu",
                            0,
                            exc.code,
                            file_descriptor,
                        )
                        self.offload_mode = mode
                        self.offload_reason = exc.code
                        return
                    raise

    async def _load_selected(
        self, path, context_size, selected, selected_device, layers, fallback, file_descriptor
    ):
        desired = (str(path), context_size, layers, selected_device, str(selected))
        desired_kv = self._desired_kv_cache
        desired_extras = self._desired_extras
        if (
            self.parameters == desired
            and self._loaded_kv_cache == desired_kv
            and self._loaded_extras == desired_extras
            and self.process
            and self.process.returncode is None
        ):
            self.fallback_reason = fallback
            return
        await self.unload()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        model_path = (
            f"/proc/self/fd/{file_descriptor}" if file_descriptor is not None else str(path)
        )
        arguments = [
            str(selected),
            "--model",
            model_path,
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--ctx-size",
            str(context_size),
            "--gpu-layers",
            str(layers),
            "--parallel",
            "1",
            "--no-webui",
            "-lv",
            "4",
        ]
        arguments += ["--device", "none" if selected_device == "cpu" else selected_device]
        cache_type_k, cache_type_v = desired_kv
        if cache_type_k != "f16":
            arguments += ["--cache-type-k", cache_type_k]
        if cache_type_v != "f16":
            arguments += ["--cache-type-v", cache_type_v]
        if len(desired_extras) == 17:
            (
                flash_attn,
                threads,
                threads_batch,
                ubatch_size,
                n_cpu_moe,
                mmproj,
                mmproj_offload,
                spec_type,
                draft_path,
                draft_gpu_layers,
                draft_max_tokens,
                kv_offload,
                batch_size,
                rope_scaling,
                rope_scale,
                rope_freq_base,
                yarn_orig_ctx,
            ) = desired_extras
            if flash_attn is True:
                arguments += ["--flash-attn", "on"]
            elif flash_attn is False:
                arguments += ["--flash-attn", "off"]
            if kv_offload is False:
                arguments.append("--no-kv-offload")
            if threads is not None:
                arguments += ["--threads", str(threads)]
            if threads_batch is not None:
                arguments += ["--threads-batch", str(threads_batch)]
            if batch_size is not None:
                arguments += ["--batch-size", str(batch_size)]
            if ubatch_size is not None:
                arguments += ["--ubatch-size", str(ubatch_size)]
            if n_cpu_moe is not None and n_cpu_moe > 0:
                arguments += ["--n-cpu-moe", str(n_cpu_moe)]
            if rope_scaling is not None:
                arguments += ["--rope-scaling", rope_scaling]
            if rope_scale is not None:
                arguments += ["--rope-scale", f"{rope_scale:g}"]
            if rope_freq_base is not None:
                arguments += ["--rope-freq-base", f"{rope_freq_base:g}"]
            if yarn_orig_ctx is not None:
                arguments += ["--yarn-orig-ctx", str(yarn_orig_ctx)]
            if mmproj:
                arguments += ["--mmproj", str(Path(mmproj).expanduser())]
                if mmproj_offload is False:
                    arguments.append("--no-mmproj-offload")
            if spec_type:
                arguments += ["--spec-type", spec_type]
                if spec_type == "ngram-mod":
                    arguments += [
                        "--spec-ngram-mod-n-min",
                        "4",
                        "--spec-ngram-mod-n-max",
                        "16",
                        "--spec-ngram-mod-n-match",
                        "24",
                    ]
                if draft_path:
                    arguments += ["-md", str(Path(draft_path).expanduser())]
                    if draft_gpu_layers is not None:
                        arguments += ["--spec-draft-ngl", str(draft_gpu_layers)]
                if draft_max_tokens is not None and not spec_type.startswith("ngram-"):
                    arguments += ["--spec-draft-n-max", str(draft_max_tokens)]
        if self.chat_template:
            arguments += ["--chat-template", self.chat_template]
        try:
            self._last_startup_log = ""
            self._log = tempfile.TemporaryFile()
            self.process = await asyncio.create_subprocess_exec(
                *self._guarded_command(*arguments[1:], executable=selected),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=self._log,
                start_new_session=True,
                pass_fds=(file_descriptor,) if file_descriptor is not None else (),
            )
            self.client = client_for(f"http://127.0.0.1:{port}", timeout=self.request_timeout)
            async with asyncio.timeout(self.startup_timeout):
                while self.process.returncode is None:
                    try:
                        response = await self.client.get("/health", timeout=1)
                        if response.status_code == 200:
                            self.model = str(path)
                            self.parameters = desired
                            self._loaded_kv_cache = desired_kv
                            self._loaded_extras = desired_extras
                            startup_log = os.pread(self._log.fileno(), 131072, 0).decode(
                                errors="replace"
                            )
                            self._last_startup_log = startup_log
                            parsed_off, parsed_total = parse_startup_layers(startup_log)
                            self.offloaded_layers = parsed_off if parsed_off is not None else 0
                            if parsed_total is not None:
                                self.total_layers = parsed_total
                            if selected_device != "cpu" and not self.offloaded_layers:
                                await self.unload()
                                raise TextError("gpu_offload_unverified", 503)
                            self.execution_device = selected_device
                            self.fallback_reason = fallback
                            return
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(0.1)
            self._log.seek(0, 2)
            size = self._log.tell()
            self._log.seek(max(0, size - 32768))
            raw_log = self._log.read()
            self._last_startup_log = raw_log.decode("utf-8", errors="replace")
            detail = extract_error_diagnostic(self._last_startup_log)
            tail_lines = "\n".join(self._last_startup_log.splitlines()[-20:])
            logger.error(
                "llama.cpp server failed to load %s (exit=%s):\n%s",
                path,
                self.process.returncode if self.process else None,
                tail_lines or "(no stderr output)",
            )
            if is_unsupported_architecture_log(raw_log):
                code, status = "unsupported_architecture", 422
            elif is_cuda_oom_log(raw_log):
                code, status = "out_of_memory", 503
            else:
                code, status = "model_load_failed", 502
            await self.unload()
            raise TextError(code, status, detail=detail)
        except TimeoutError:
            raw_log = b""
            if self._log:
                with suppress(OSError):
                    self._log.seek(0, 2)
                    size = self._log.tell()
                    self._log.seek(max(0, size - 32768))
                    raw_log = self._log.read()
            self._last_startup_log = raw_log.decode("utf-8", errors="replace")
            snippet = extract_error_diagnostic(self._last_startup_log)
            detail = f"Startup timed out after {int(self.startup_timeout)}s"
            if snippet:
                detail = f"{detail}: {snippet}"
            logger.error("llama.cpp server timed out loading %s: %s", path, detail)
            await self.unload()
            raise TextError("model_load_failed", 502, detail=detail) from None
        except OSError as exc:
            await self.unload()
            detail = f"Failed to start llama.cpp process: {exc}"
            logger.error(detail)
            raise TextError("model_load_failed", 502, detail=detail) from None
        except BaseException:
            await self.unload()
            raise

    async def stream(self, model, messages, parameters):
        async for chunk in normalize_stream(self._stream(model, messages, parameters)):
            yield chunk

    async def _stream(self, model, messages, parameters):
        if not self.client or self.model != model:
            raise TextError("model_not_loaded", 409)
        self._generation_task = asyncio.current_task()
        formatted_messages = []
        for item in messages:
            if item.images:
                parts: list[dict] = []
                if item.content:
                    parts.append({"type": "text", "text": item.content})
                for data_url in item.images:
                    parts.append({"type": "image_url", "image_url": {"url": data_url}})
                formatted_messages.append({"role": item.role, "content": parts})
            else:
                formatted_messages.append({"role": item.role, "content": item.content})
        try:
            async with self.client.stream(
                "POST",
                "/v1/chat/completions",
                json={
                    "messages": formatted_messages,
                    "stream": True,
                    "temperature": parameters.temperature,
                    "top_p": parameters.top_p,
                    "top_k": parameters.top_k,
                    "repeat_penalty": parameters.repeat_penalty,
                    **(
                        {"max_tokens": parameters.max_tokens}
                        if parameters.max_tokens is not None and parameters.max_tokens > 0
                        else {}
                    ),
                    "seed": parameters.seed,
                    "stream_options": {"include_usage": True},
                    "chat_template_kwargs": {"enable_thinking": parameters.thinking},
                    "reasoning_format": "deepseek",
                    **({"reasoning_effort": "none"} if not parameters.thinking else {}),
                },
            ) as response:
                if response.is_error:
                    await response.aread()
                    response.raise_for_status()
                if response.headers.get("content-type", "").startswith("application/json"):
                    body = bytearray()
                    async for part in response.aiter_bytes():
                        body.extend(part)
                        if len(body) > 2_000_000:
                            raise TextError("generation_limit_exceeded", 502)
                    chunk = openai_chunk(json.loads(body))
                    yield chunk
                    if chunk.content:
                        self._verified_text_models.add(model)
                    return
                finished = False
                seen_text = False
                async for data in sse_data(response):
                    data = data.strip()
                    if data == "[DONE]":
                        if seen_text:
                            self._verified_text_models.add(model)
                        return
                    chunk = openai_chunk(json.loads(data))
                    seen_text |= bool(chunk.content)
                    finished |= chunk.finish_reason is not None
                    yield chunk
                if not finished:
                    raise TextError("engine_stream_interrupted", 502)
                if seen_text:
                    self._verified_text_models.add(model)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise engine_error(exc) from None
        finally:
            self._generation_task = None

    async def cancel(self) -> None:
        task = self._generation_task
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def resources(self) -> ResourceUsage:
        ram = None
        if self.process:
            with suppress(OSError, ValueError):
                for line in Path(f"/proc/{self.process.pid}/status").read_text().splitlines():
                    if line.startswith("VmRSS:"):
                        ram = int(line.split()[1]) * 1024
            vram = (
                await nvidia.process_memory(self.process.pid)
                if self.execution_device and self.execution_device.startswith("CUDA")
                else None
            )
            return ResourceUsage(ram_bytes=ram, vram_bytes=vram)
        return ResourceUsage()

    async def unload(self, model=None) -> None:
        if self.client:
            await self.client.aclose()
            self.client = None
        process, self.process = self.process, None
        if process is not None:
            if process.returncode is None:
                signaled = False
                with suppress(ProcessLookupError, OSError):
                    os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                    signaled = True
                if not signaled:
                    with suppress(ProcessLookupError, OSError):
                        process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=2.0)
                except TimeoutError:
                    killed = False
                    with suppress(ProcessLookupError, OSError):
                        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                        killed = True
                    if not killed:
                        with suppress(ProcessLookupError, OSError):
                            process.kill()
                    with suppress(TimeoutError, OSError):
                        await asyncio.wait_for(process.wait(), timeout=3.0)
            else:
                with suppress(Exception):
                    await process.wait()
        self.execution_device, self.offloaded_layers = None, None
        self.total_layers, self.offload_mode, self.offload_reason = None, None, None
        self.model, self.parameters = None, None
        self._loaded_kv_cache = ("f16", "f16")
        self._loaded_extras = ()
        self._verified_text_models.clear()
        if self._log:
            with suppress(OSError):
                self._log.close()
            self._log = None

    async def stop(self):
        await self.unload()


from omnicore.text.llama_server import LlamaServerEngine  # noqa: E402, F401
from omnicore.text.strata import StrataEngine  # noqa: E402, F401
