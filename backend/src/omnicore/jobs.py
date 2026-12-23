"""Task ownership for generation and transfer queues."""

import asyncio
from collections.abc import Coroutine


def start_job(tasks: dict[str, asyncio.Task], job_id: str, worker: Coroutine) -> None:
    task = asyncio.create_task(worker)
    tasks[job_id] = task

    def forget(done: asyncio.Task) -> None:
        # A task cancelled before its first step never enters the worker's finally.
        # A resumed download can already own the same ID when this callback runs.
        if tasks.get(job_id) is done:
            del tasks[job_id]

    task.add_done_callback(forget)


def media_stats(connection, kind: str) -> dict[str, object]:
    """Project scalar fields in SQLite rather than decoding every prompt and parameter."""
    table, duration = {
        "image": ("image_jobs", "generation_seconds"),
        "video": ("video_jobs", "total_seconds"),
        "audio": ("audio_jobs", "total_seconds"),
    }[kind]
    rows = connection.execute(
        f"SELECT json_extract(record, '$.state'), json_extract(record, '$.{duration}'), "  # noqa: S608
        "json_extract(record, '$.peak_vram_bytes'), json_extract(record, '$.peak_ram_bytes') "
        f"FROM {table} ORDER BY created_at DESC"
    )
    counts = {"completed": 0, "cancelled": 0, "failed": 0}
    total = samples = 0
    elapsed = 0.0
    last = peak_vram = last_vram = peak_ram = last_ram = None
    for state, seconds, vram, ram in rows:
        total += 1
        if state in counts:
            counts[state] += 1
        if state == "completed" and isinstance(seconds, (float, int)) and seconds >= 0:
            samples += 1
            elapsed += seconds
            if last is None:
                last = round(float(seconds), 3)
        if isinstance(vram, int) and vram > 0:
            last_vram = last_vram or vram
            peak_vram = max(peak_vram or 0, vram)
        if isinstance(ram, int) and ram > 0:
            last_ram = last_ram or ram
            peak_ram = max(peak_ram or 0, ram)
    result = {
        "total_jobs": total,
        **{f"{name}_jobs": count for name, count in counts.items()},
        f"average_{duration}": round(elapsed / samples, 3) if samples else None,
        f"last_{duration}": last,
        "peak_vram_bytes": peak_vram,
        "last_peak_vram_bytes": last_vram,
    }
    if kind != "image":
        result.update(peak_ram_bytes=peak_ram, last_peak_ram_bytes=last_ram)
    return result
