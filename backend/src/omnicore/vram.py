"""Centralized VRAM Orchestrator for Exclusive GPU Mode between LLM and Image engines.

Designed for 8 GB VRAM GPUs (e.g., NVIDIA RTX 4060) where concurrent LLM and diffusion
models would trigger CUDA OOM. Enforces mutual exclusion, cleanly unloads the previous
engine before switching workloads, verifies VRAM release via nvidia-smi, and supports
configurable idle auto-unload for warm image models.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Literal

from pydantic import Field

from omnicore.events import EventHub
from omnicore.schemas import ServerEvent, WireModel
from omnicore.text import nvidia

Workload = Literal["none", "text", "image", "video", "audio"]
OrchestratorState = Literal["idle", "switching", "active", "unloading"]


class VRAMConfigUpdate(WireModel):
    idle_unload_seconds: float = Field(ge=0.0, le=3600.0)
    unload_image_on_text: bool = True


class VRAMGpuInfo(WireModel):
    index: int
    name: str
    total_bytes: int
    free_bytes: int
    used_bytes: int
    driver_version: str


class VRAMStatus(WireModel):
    waiting_workloads: list[Workload] = Field(default_factory=list)
    owner: Workload = "none"
    state: OrchestratorState = "idle"
    exclusive_mode: bool = True
    switching_from: Workload | None = None
    switching_to: Workload | None = None
    active_model: str | None = None
    text_loaded_model: str | None = None
    image_loaded_model: str | None = None
    video_loaded_model: str | None = None
    audio_loaded_model: str | None = None
    idle_unload_seconds: float = 300.0
    unload_image_on_text: bool = True
    idle_unload_remaining_seconds: float | None = None
    last_switch_seconds: float | None = None
    vram_before_unload_bytes: int | None = None
    vram_after_unload_bytes: int | None = None
    vram_freed_bytes: int | None = None
    vram_verified_released: bool | None = None
    peak_vram_bytes: int | None = None
    last_image_peak_vram_bytes: int | None = None
    last_video_peak_vram_bytes: int | None = None
    last_audio_peak_vram_bytes: int | None = None
    nvidia_devices: list[VRAMGpuInfo] = Field(default_factory=list)


class VRAMOrchestrator:
    """Exclusive GPU coordinator shared across TextService (LLM/Agents) and ImageService."""

    def __init__(
        self,
        hub: EventHub,
        *,
        idle_unload_seconds: float = 300.0,
        unload_image_on_text: bool = True,
        verify_timeout: float = 3.0,
        verify_poll_interval: float = 0.1,
        vram_devices_fn: Callable[[], Awaitable[list[dict]]] | None = None,
        vram_process_fn: Callable[[int], Awaitable[int | None]] | None = None,
    ):
        self.hub = hub
        self.idle_unload_seconds = max(0.0, float(idle_unload_seconds))
        self.unload_image_on_text = bool(unload_image_on_text)
        self.verify_timeout = verify_timeout
        self.verify_poll_interval = verify_poll_interval
        self._vram_devices_fn = vram_devices_fn or nvidia.devices
        self._vram_process_fn = vram_process_fn or nvidia.process_memory

        self._lock = asyncio.Lock()
        self._waiting: dict[object, Workload] = {}
        self.owner: Workload = "none"
        self.state: OrchestratorState = "idle"
        self.switching_from: Workload | None = None
        self.switching_to: Workload | None = None
        self.active_model: str | None = None
        self.last_switch_seconds: float | None = None
        self.vram_before_unload_bytes: int | None = None
        self.vram_after_unload_bytes: int | None = None
        self.vram_freed_bytes: int | None = None
        self.vram_verified_released: bool | None = None
        self.peak_vram_bytes: int | None = None
        self.last_image_peak_vram_bytes: int | None = None
        self.last_video_peak_vram_bytes: int | None = None
        self.last_audio_peak_vram_bytes: int | None = None

        self._idle_timer: asyncio.Task | None = None
        self._idle_deadline: float | None = None
        self._text_unloader: Callable[[], Awaitable[list[int]]] | None = None
        self._text_model_fn: Callable[[], str | None] | None = None
        self._image_unloader: Callable[[], Awaitable[list[int]]] | None = None
        self._image_model_fn: Callable[[], str | None] | None = None
        self._video_unloader: Callable[[], Awaitable[list[int]]] | None = None
        self._video_model_fn: Callable[[], str | None] | None = None
        self._audio_unloader: Callable[[], Awaitable[list[int]]] | None = None
        self._audio_model_fn: Callable[[], str | None] | None = None

    def register_text(
        self,
        unloader: Callable[[], Awaitable[list[int]]],
        model_fn: Callable[[], str | None],
    ) -> None:
        """Register LLM unload callback (returns unloaded PIDs) and active model getter."""
        self._text_unloader = unloader
        self._text_model_fn = model_fn

    def register_image(
        self,
        unloader: Callable[[], Awaitable[list[int]]],
        model_fn: Callable[[], str | None],
    ) -> None:
        """Register Image engine unload callback and active/warm model getter."""
        self._image_unloader = unloader
        self._image_model_fn = model_fn

    def register_video(
        self,
        unloader: Callable[[], Awaitable[list[int]]],
        model_fn: Callable[[], str | None],
    ) -> None:
        """Register Video engine unload callback and active/warm model getter."""
        self._video_unloader = unloader
        self._video_model_fn = model_fn

    def register_audio(
        self,
        unloader: Callable[[], Awaitable[list[int]]],
        model_fn: Callable[[], str | None],
    ) -> None:
        """Register local GPU Audio engine unload callback and active/warm model getter."""
        self._audio_unloader = unloader
        self._audio_model_fn = model_fn

    def _cancel_idle_timer(self) -> None:
        timer, self._idle_timer = self._idle_timer, None
        self._idle_deadline = None
        if timer and not timer.done():
            timer.cancel()

    def _schedule_image_idle_unload(self) -> None:
        self._cancel_idle_timer()
        if self.idle_unload_seconds <= 0:
            return
        self._idle_deadline = time.monotonic() + self.idle_unload_seconds

        async def _wait_and_unload(delay: float) -> None:
            try:
                await asyncio.sleep(delay)
                await self.unload_image_if_idle()
            except asyncio.CancelledError:
                return

        self._idle_timer = asyncio.create_task(_wait_and_unload(self.idle_unload_seconds))

    def _schedule_video_idle_unload(self, delay_seconds: float | None = None) -> None:
        self._cancel_idle_timer()
        delay = (
            self.idle_unload_seconds if delay_seconds is None else max(0.0, float(delay_seconds))
        )
        if delay <= 0:
            return
        self._idle_deadline = time.monotonic() + delay

        async def _wait_and_unload(wait_sec: float) -> None:
            try:
                await asyncio.sleep(wait_sec)
                await self.unload_video_if_idle()
            except asyncio.CancelledError:
                return

        self._idle_timer = asyncio.create_task(_wait_and_unload(delay))

    def _schedule_audio_idle_unload(self, delay_seconds: float | None = None) -> None:
        self._cancel_idle_timer()
        delay = (
            self.idle_unload_seconds if delay_seconds is None else max(0.0, float(delay_seconds))
        )
        if delay <= 0:
            return
        self._idle_deadline = time.monotonic() + delay

        async def _wait_and_unload(wait_sec: float) -> None:
            try:
                await asyncio.sleep(wait_sec)
                await self.unload_audio_if_idle()
            except asyncio.CancelledError:
                return

        self._idle_timer = asyncio.create_task(_wait_and_unload(delay))

    def _publish(self, snapshot: VRAMStatus | None = None) -> None:
        payload = snapshot if snapshot is not None else self.snapshot_sync()
        self.hub.publish(ServerEvent(type="vram.updated", task=payload.model_dump(mode="json")))

    async def _publish_status(self) -> VRAMStatus:
        """Fetch live GPU readings and broadcast the full VRAMStatus over /api/v1/events."""
        current = await self.status()
        self._publish(current)
        return current

    def record_peak_vram(self, vram_bytes: int | None, *, workload: Workload = "image") -> None:
        if vram_bytes is None or vram_bytes <= 0:
            return
        if self.peak_vram_bytes is None or vram_bytes > self.peak_vram_bytes:
            self.peak_vram_bytes = vram_bytes
        if workload == "image":
            if (
                self.last_image_peak_vram_bytes is None
                or vram_bytes > self.last_image_peak_vram_bytes
            ):
                self.last_image_peak_vram_bytes = vram_bytes
        elif workload == "video":
            if (
                self.last_video_peak_vram_bytes is None
                or vram_bytes > self.last_video_peak_vram_bytes
            ):
                self.last_video_peak_vram_bytes = vram_bytes
        elif workload == "audio":
            if (
                self.last_audio_peak_vram_bytes is None
                or vram_bytes > self.last_audio_peak_vram_bytes
            ):
                self.last_audio_peak_vram_bytes = vram_bytes

    def reset_image_job_peak(self) -> None:
        self.last_image_peak_vram_bytes = None

    def reset_video_job_peak(self) -> None:
        self.last_video_peak_vram_bytes = None

    def reset_audio_job_peak(self) -> None:
        self.last_audio_peak_vram_bytes = None

    async def _primary_vram_used(self) -> tuple[int | None, int | None]:
        """Return (used_bytes, total_bytes) for primary NVIDIA GPU, or (None, None)."""
        with suppress(Exception):
            devices = await self._vram_devices_fn()
            if not devices:
                return None, None
            primary = max(devices, key=lambda d: d.get("total_bytes", 0))
            total = primary.get("total_bytes")
            free = primary.get("free_bytes")
            if isinstance(total, int) and isinstance(free, int):
                return max(0, total - free), total
        return None, None

    async def _verify_vram_released(
        self, unloaded_pids: list[int], before_used: int | None
    ) -> tuple[int | None, int | None, bool]:
        """Poll nvidia-smi until unloaded compute PIDs disappear and GPU memory stabilizes."""
        if before_used is None:
            return None, None, True

        deadline = time.monotonic() + self.verify_timeout
        after_used = before_used
        pids_gone = not unloaded_pids

        while True:
            still_resident = False
            for pid in unloaded_pids:
                mem = None
                with suppress(Exception):
                    mem = await self._vram_process_fn(pid)
                if mem is not None and mem > 0:
                    still_resident = True
                    break
            pids_gone = not still_resident

            current_used, _ = await self._primary_vram_used()
            if current_used is not None:
                after_used = current_used

            freed = max(0, before_used - after_used)
            if pids_gone and (not unloaded_pids or freed > 0 or after_used <= before_used):
                return after_used, freed, True
            if time.monotonic() >= deadline:
                return after_used, freed, pids_gone
            await asyncio.sleep(self.verify_poll_interval)

    async def _unload_text_locked(self) -> None:
        if self._text_unloader is None:
            return
        started = time.monotonic()
        before_used, _ = await self._primary_vram_used()
        pids = await self._text_unloader()
        after_used, freed, verified = await self._verify_vram_released(pids, before_used)
        self.vram_before_unload_bytes = before_used
        self.vram_after_unload_bytes = after_used
        self.vram_freed_bytes = freed
        self.vram_verified_released = verified
        self.last_switch_seconds = round(time.monotonic() - started, 3)

    async def _unload_image_locked(self) -> None:
        self._cancel_idle_timer()
        if self._image_unloader is None:
            return
        started = time.monotonic()
        before_used, _ = await self._primary_vram_used()
        pids = await self._image_unloader()
        after_used, freed, verified = await self._verify_vram_released(pids, before_used)
        self.vram_before_unload_bytes = before_used
        self.vram_after_unload_bytes = after_used
        self.vram_freed_bytes = freed
        self.vram_verified_released = verified
        self.last_switch_seconds = round(time.monotonic() - started, 3)

    async def _unload_video_locked(self) -> None:
        self._cancel_idle_timer()
        if self._video_unloader is None:
            return
        started = time.monotonic()
        before_used, _ = await self._primary_vram_used()
        pids = await self._video_unloader()
        after_used, freed, verified = await self._verify_vram_released(pids, before_used)
        self.vram_before_unload_bytes = before_used
        self.vram_after_unload_bytes = after_used
        self.vram_freed_bytes = freed
        self.vram_verified_released = verified
        self.last_switch_seconds = round(time.monotonic() - started, 3)

    async def _unload_audio_locked(self) -> None:
        self._cancel_idle_timer()
        if self._audio_unloader is None:
            return
        started = time.monotonic()
        before_used, _ = await self._primary_vram_used()
        pids = await self._audio_unloader()
        after_used, freed, verified = await self._verify_vram_released(pids, before_used)
        self.vram_before_unload_bytes = before_used
        self.vram_after_unload_bytes = after_used
        self.vram_freed_bytes = freed
        self.vram_verified_released = verified
        self.last_switch_seconds = round(time.monotonic() - started, 3)

    @asynccontextmanager
    async def use(
        self,
        workload: Literal["text", "image", "video", "audio"],
        *,
        model_name: str | None = None,
        keep_warm: bool = True,
        idle_unload_seconds: float | None = None,
    ):
        """Acquire exclusive GPU access for a workload, unloading any conflicting engine first."""
        # Observe lock order without introducing a second scheduler or retaining prompts.
        ticket = object()
        self._waiting[ticket] = workload
        acquired = False
        try:
            if self._lock.locked():
                self._publish()
            acquired = await self._lock.acquire()
        finally:
            self._waiting.pop(ticket, None)
            if not acquired:
                self._publish()
        switched_for_text = False
        try:
            self._cancel_idle_timer()
            if workload == "image":
                text_active = bool(self._text_model_fn and self._text_model_fn())
                video_active = bool(self._video_model_fn and self._video_model_fn())
                audio_active = bool(self._audio_model_fn and self._audio_model_fn())
                if (
                    self.owner in {"text", "video", "audio"}
                    or text_active
                    or video_active
                    or audio_active
                ):
                    self.state = "switching"
                    self.switching_from = (
                        "audio"
                        if (self.owner == "audio" or audio_active)
                        and not text_active
                        and not video_active
                        else (
                            "video"
                            if (self.owner == "video" or video_active) and not text_active
                            else "text"
                        )
                    )
                    self.switching_to = "image"
                    self._publish()
                    if self.owner == "audio" or audio_active:
                        await self._unload_audio_locked()
                    if self.owner == "video" or video_active:
                        await self._unload_video_locked()
                    if self.owner == "text" or text_active:
                        await self._unload_text_locked()
                self.owner = "image"
                self.state = "active"
                self.switching_from = None
                self.switching_to = None
                self.active_model = model_name
                self._publish()
            elif workload == "video":
                text_active = bool(self._text_model_fn and self._text_model_fn())
                image_active = bool(self._image_model_fn and self._image_model_fn())
                audio_active = bool(self._audio_model_fn and self._audio_model_fn())
                if (
                    self.owner in {"text", "image", "audio"}
                    or text_active
                    or image_active
                    or audio_active
                ):
                    self.state = "switching"
                    self.switching_from = (
                        "audio"
                        if (self.owner == "audio" or audio_active)
                        and not text_active
                        and not image_active
                        else (
                            "image"
                            if (self.owner == "image" or image_active) and not text_active
                            else "text"
                        )
                    )
                    self.switching_to = "video"
                    self._publish()
                    if self.owner == "audio" or audio_active:
                        await self._unload_audio_locked()
                    if self.owner == "image" or image_active:
                        await self._unload_image_locked()
                    if self.owner == "text" or text_active:
                        await self._unload_text_locked()
                self.owner = "video"
                self.state = "active"
                self.switching_from = None
                self.switching_to = None
                self.active_model = model_name
                self._publish()
            elif workload == "audio":
                text_active = bool(self._text_model_fn and self._text_model_fn())
                image_active = bool(self._image_model_fn and self._image_model_fn())
                video_active = bool(self._video_model_fn and self._video_model_fn())
                if (
                    self.owner in {"text", "image", "video"}
                    or text_active
                    or image_active
                    or video_active
                ):
                    self.state = "switching"
                    self.switching_from = (
                        "video"
                        if (self.owner == "video" or video_active) and not text_active
                        else (
                            "image"
                            if (self.owner == "image" or image_active) and not text_active
                            else "text"
                        )
                    )
                    self.switching_to = "audio"
                    self._publish()
                    if self.owner == "video" or video_active:
                        await self._unload_video_locked()
                    if self.owner == "image" or image_active:
                        await self._unload_image_locked()
                    if self.owner == "text" or text_active:
                        await self._unload_text_locked()
                self.owner = "audio"
                self.state = "active"
                self.switching_from = None
                self.switching_to = None
                self.active_model = model_name
                self._publish()
            else:
                image_active = bool(self._image_model_fn and self._image_model_fn())
                video_active = bool(self._video_model_fn and self._video_model_fn())
                audio_active = bool(self._audio_model_fn and self._audio_model_fn())
                need_unload_image = (
                    self.owner == "image" or image_active
                ) and self.unload_image_on_text
                need_unload_video = self.owner == "video" or video_active
                need_unload_audio = self.owner == "audio" or audio_active
                if need_unload_image or need_unload_video or need_unload_audio:
                    switched_for_text = True
                    self.state = "switching"
                    self.switching_from = (
                        "audio"
                        if need_unload_audio
                        else ("video" if need_unload_video else "image")
                    )
                    self.switching_to = "text"
                    self._publish()
                    if need_unload_audio:
                        await self._unload_audio_locked()
                    if need_unload_video:
                        await self._unload_video_locked()
                    if need_unload_image:
                        await self._unload_image_locked()
                self.owner = "text"
                self.state = "active"
                self.switching_from = None
                self.switching_to = None
                self.active_model = model_name
                if switched_for_text:
                    self._publish()
            yield self
        finally:
            publish_status_after_unlock = False
            try:
                if workload == "image":
                    if not keep_warm or self.idle_unload_seconds <= 0:
                        self.state = "unloading"
                        self._publish()
                        try:
                            await asyncio.shield(self._unload_image_locked())
                        finally:
                            self.owner = "none"
                            self.active_model = None
                            self.state = "idle"
                            self._publish()
                    else:
                        self.state = "idle"
                        self._schedule_image_idle_unload()
                        self._publish()
                elif workload == "video":
                    effective_idle = (
                        self.idle_unload_seconds
                        if idle_unload_seconds is None
                        else max(0.0, float(idle_unload_seconds))
                    )
                    if not keep_warm or effective_idle <= 0:
                        self.state = "unloading"
                        self._publish()
                        try:
                            await asyncio.shield(self._unload_video_locked())
                        finally:
                            self.owner = "none"
                            self.active_model = None
                            self.state = "idle"
                            self._publish()
                    else:
                        self.state = "idle"
                        self._schedule_video_idle_unload(effective_idle)
                        self._publish()
                elif workload == "audio":
                    effective_idle = (
                        self.idle_unload_seconds
                        if idle_unload_seconds is None
                        else max(0.0, float(idle_unload_seconds))
                    )
                    if not keep_warm or effective_idle <= 0:
                        self.state = "unloading"
                        self._publish()
                        try:
                            await asyncio.shield(self._unload_audio_locked())
                        finally:
                            self.owner = "none"
                            self.active_model = None
                            self.state = "idle"
                            self._publish()
                    else:
                        self.state = "idle"
                        self._schedule_audio_idle_unload(effective_idle)
                        self._publish()
                else:
                    text_model = self._text_model_fn() if self._text_model_fn else None
                    self.owner = "text" if text_model else "none"
                    self.active_model = text_model
                    self.state = "idle"
                    publish_status_after_unlock = True
            finally:
                self._lock.release()
            if publish_status_after_unlock:
                with suppress(Exception):
                    await self._publish_status()

    async def unload_audio_if_idle(self) -> bool:
        """Unload warm audio engine if idle timeout elapsed and GPU is not busy."""
        if self._lock.locked():
            return False
        async with self._lock:
            if self.owner != "audio" and not (self._audio_model_fn and self._audio_model_fn()):
                self._cancel_idle_timer()
                return False
            self.state = "unloading"
            self._publish()
            await self._unload_audio_locked()
            text_model = self._text_model_fn() if self._text_model_fn else None
            self.owner = "text" if text_model else "none"
            self.active_model = text_model
            self.state = "idle"
            self._publish()
            return True

    async def unload_video_if_idle(self) -> bool:
        """Unload warm video engine if idle timeout elapsed and GPU is not busy."""
        if self._lock.locked():
            return False
        async with self._lock:
            if self.owner != "video" and not (self._video_model_fn and self._video_model_fn()):
                self._cancel_idle_timer()
                return False
            self.state = "unloading"
            self._publish()
            await self._unload_video_locked()
            text_model = self._text_model_fn() if self._text_model_fn else None
            self.owner = "text" if text_model else "none"
            self.active_model = text_model
            self.state = "idle"
            self._publish()
            return True

    async def unload_image_if_idle(self) -> bool:
        """Unload warm image engine if idle timeout elapsed and GPU is not busy."""
        if self._lock.locked():
            return False
        async with self._lock:
            if self.owner != "image" and not (self._image_model_fn and self._image_model_fn()):
                self._cancel_idle_timer()
                return False
            self.state = "unloading"
            self._publish()
            await self._unload_image_locked()
            text_model = self._text_model_fn() if self._text_model_fn else None
            self.owner = "text" if text_model else "none"
            self.active_model = text_model
            self.state = "idle"
            self._publish()
            return True

    async def notify_text_unloaded(self, unloaded_pids: list[int] | None = None) -> VRAMStatus:
        """Clear active text model state after direct model unload and broadcast fresh VRAM."""
        async with self._lock:
            before_used, _ = await self._primary_vram_used()
            pids = list(dict.fromkeys(unloaded_pids or ()))
            after_used, freed, verified = await self._verify_vram_released(pids, before_used)
            self.vram_before_unload_bytes = before_used
            self.vram_after_unload_bytes = after_used
            self.vram_freed_bytes = freed
            self.vram_verified_released = verified
            text_model = self._text_model_fn() if self._text_model_fn else None
            if text_model:
                self.owner = "text"
                self.active_model = text_model
            elif self.owner == "text" or self.active_model is not None:
                self.owner = "none"
                self.active_model = None
            self.switching_from = None
            self.switching_to = None
            self.state = "idle"
            return await self._publish_status()

    async def unload_all(self) -> VRAMStatus:
        """Explicitly unload all active inference engines and verify GPU VRAM recovery."""
        async with self._lock:
            self._cancel_idle_timer()
            self.state = "unloading"
            self._publish()
            before_used, _ = await self._primary_vram_used()
            pids: list[int] = []
            if self._audio_unloader is not None:
                pids.extend(await self._audio_unloader())
            if self._video_unloader is not None:
                pids.extend(await self._video_unloader())
            if self._image_unloader is not None:
                pids.extend(await self._image_unloader())
            if self._text_unloader is not None:
                pids.extend(await self._text_unloader())
            after_used, freed, verified = await self._verify_vram_released(
                list(dict.fromkeys(pids)), before_used
            )
            self.vram_before_unload_bytes = before_used
            self.vram_after_unload_bytes = after_used
            self.vram_freed_bytes = freed
            self.vram_verified_released = verified
            self.owner = "none"
            self.active_model = None
            self.switching_from = None
            self.switching_to = None
            self.state = "idle"
            return await self._publish_status()

    async def update_config(self, update: VRAMConfigUpdate) -> VRAMStatus:
        async with self._lock:
            self.idle_unload_seconds = update.idle_unload_seconds
            self.unload_image_on_text = update.unload_image_on_text
            if self.owner == "image" and self.state == "idle":
                if self.idle_unload_seconds <= 0:
                    self.state = "unloading"
                    self._publish()
                    await self._unload_image_locked()
                    self.owner = "none"
                    self.active_model = None
                    self.state = "idle"
                else:
                    self._schedule_image_idle_unload()
            self._publish()
        return await self.status()

    def snapshot_sync(self, gpu_devices: list[VRAMGpuInfo] | None = None) -> VRAMStatus:
        remaining = None
        if (
            self._idle_deadline is not None
            and self.owner in {"image", "video", "audio"}
            and self.state == "idle"
        ):
            remaining = round(max(0.0, self._idle_deadline - time.monotonic()), 1)
        text_model = self._text_model_fn() if self._text_model_fn else None
        image_model = self._image_model_fn() if self._image_model_fn else None
        video_model = self._video_model_fn() if self._video_model_fn else None
        audio_model = self._audio_model_fn() if self._audio_model_fn else None
        return VRAMStatus(
            owner=self.owner,
            waiting_workloads=list(self._waiting.values()),
            state=self.state,
            exclusive_mode=True,
            switching_from=self.switching_from,
            switching_to=self.switching_to,
            active_model=self.active_model,
            text_loaded_model=text_model,
            image_loaded_model=image_model,
            video_loaded_model=video_model,
            audio_loaded_model=audio_model,
            idle_unload_seconds=self.idle_unload_seconds,
            unload_image_on_text=self.unload_image_on_text,
            idle_unload_remaining_seconds=remaining,
            last_switch_seconds=self.last_switch_seconds,
            vram_before_unload_bytes=self.vram_before_unload_bytes,
            vram_after_unload_bytes=self.vram_after_unload_bytes,
            vram_freed_bytes=self.vram_freed_bytes,
            vram_verified_released=self.vram_verified_released,
            peak_vram_bytes=self.peak_vram_bytes,
            last_image_peak_vram_bytes=self.last_image_peak_vram_bytes,
            last_video_peak_vram_bytes=self.last_video_peak_vram_bytes,
            last_audio_peak_vram_bytes=self.last_audio_peak_vram_bytes,
            nvidia_devices=gpu_devices or [],
        )

    async def status(self) -> VRAMStatus:
        raw_devices = []
        with suppress(Exception):
            raw_devices = await self._vram_devices_fn()
        gpu_devices = [
            VRAMGpuInfo(
                index=d["index"],
                name=d["name"],
                total_bytes=d["total_bytes"],
                free_bytes=d["free_bytes"],
                used_bytes=max(0, d["total_bytes"] - d["free_bytes"]),
                driver_version=d["driver_version"],
            )
            for d in raw_devices
        ]
        return self.snapshot_sync(gpu_devices)

    async def close(self) -> None:
        self._cancel_idle_timer()
