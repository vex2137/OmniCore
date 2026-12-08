"""SQLite persistence for video generation jobs and gallery metadata.

Uses an isolated `video_schema` marker table so core `user_version`, `text_schema`,
and `image_schema` remain completely untouched and backward-compatible.
"""

from __future__ import annotations

import json

from omnicore.database import Database
from omnicore.video.types import VideoError, VideoGenerationRecord, VideoRecord

VIDEO_MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS video_jobs (
        id TEXT PRIMARY KEY,
        created_at TEXT NOT NULL,
        record TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS video_jobs_created ON video_jobs(created_at DESC);
    CREATE TABLE IF NOT EXISTS video_gallery (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        record TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS video_gallery_created ON video_gallery(created_at DESC);
    """,
)


class VideoStore:
    def __init__(self, db: Database):
        self.db = db

    def initialize(self) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS video_schema "
                    "(id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL)"
                )
                row = connection.execute("SELECT version FROM video_schema WHERE id=1").fetchone()
                version = row[0] if row else 0
                if version > len(VIDEO_MIGRATIONS):
                    raise RuntimeError("Video schema is newer than this backend")
                for index in range(version, len(VIDEO_MIGRATIONS)):
                    for statement in VIDEO_MIGRATIONS[index].split(";"):
                        if statement.strip():
                            connection.execute(statement)
                connection.execute(
                    "INSERT INTO video_schema VALUES(1,?) "
                    "ON CONFLICT(id) DO UPDATE SET version=excluded.version",
                    (len(VIDEO_MIGRATIONS),),
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def save_job(self, record: VideoGenerationRecord) -> None:
        with self.db.connect() as connection, connection:
            connection.execute(
                "INSERT INTO video_jobs(id, created_at, record) VALUES(?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET record=excluded.record",
                (record.id, record.created_at, record.model_dump_json()),
            )

    def job(self, job_id: str) -> VideoGenerationRecord:
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT record FROM video_jobs WHERE id=?", (job_id,)
            ).fetchone()
        if row is None:
            raise VideoError("not_found", 404)
        return VideoGenerationRecord.model_validate_json(row[0])

    def jobs(self, limit: int = 100) -> list[VideoGenerationRecord]:
        with self.db.connect() as connection:
            rows = connection.execute(
                "SELECT record FROM video_jobs ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [VideoGenerationRecord.model_validate_json(row[0]) for row in rows]

    def save_video(self, record: VideoRecord) -> VideoRecord:
        with self.db.connect() as connection, connection:
            connection.execute(
                "INSERT INTO video_gallery(id, job_id, created_at, record) VALUES(?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET record=excluded.record",
                (record.id, record.job_id, record.created_at, record.model_dump_json()),
            )
        return record

    def video(self, video_id: str) -> VideoRecord:
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT record FROM video_gallery WHERE id=?", (video_id,)
            ).fetchone()
        if row is None:
            raise VideoError("not_found", 404)
        return VideoRecord.model_validate_json(row[0])

    def videos(self, *, query: str = "", limit: int = 100, offset: int = 0) -> list[VideoRecord]:
        bounded_limit = max(1, min(limit, 500))
        bounded_offset = max(0, offset)
        with self.db.connect() as connection:
            if query:
                rows = connection.execute(
                    "SELECT record FROM video_gallery ORDER BY created_at DESC"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT record FROM video_gallery ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    (bounded_limit, bounded_offset),
                ).fetchall()
        records = [VideoRecord.model_validate_json(row[0]) for row in rows]
        if query:
            needle = query.casefold()
            records = [
                r
                for r in records
                if needle in r.prompt.casefold()
                or needle in (r.model_name or "").casefold()
                or needle in r.backend_id.casefold()
                or needle in str(r.seed)
            ]
            return records[bounded_offset : bounded_offset + bounded_limit]
        return records

    def delete_video(self, video_id: str) -> VideoRecord:
        record = self.video(video_id)
        with self.db.connect() as connection, connection:
            connection.execute("DELETE FROM video_gallery WHERE id=?", (video_id,))
        return record

    def aggregate_stats(self) -> dict[str, object]:
        with self.db.connect() as connection:
            total_videos = connection.execute("SELECT COUNT(*) FROM video_gallery").fetchone()[0]
            rows = connection.execute(
                "SELECT record FROM video_jobs ORDER BY created_at DESC"
            ).fetchall()
        completed_durations: list[float] = []
        peak_vram: int | None = None
        last_peak_vram: int | None = None
        peak_ram: int | None = None
        last_peak_ram: int | None = None
        last_duration: float | None = None
        completed = cancelled = failed = 0
        for row in rows:
            data = json.loads(row[0])
            state = data.get("state")
            if state == "completed":
                completed += 1
                dur = data.get("total_seconds")
                if isinstance(dur, (int, float)) and dur >= 0:
                    completed_durations.append(float(dur))
                    if last_duration is None:
                        last_duration = float(dur)
            elif state == "cancelled":
                cancelled += 1
            elif state == "failed":
                failed += 1
            vram = data.get("peak_vram_bytes")
            if isinstance(vram, int) and vram > 0:
                if last_peak_vram is None:
                    last_peak_vram = vram
                if peak_vram is None or vram > peak_vram:
                    peak_vram = vram
            ram = data.get("peak_ram_bytes")
            if isinstance(ram, int) and ram > 0:
                if last_peak_ram is None:
                    last_peak_ram = ram
                if peak_ram is None or ram > peak_ram:
                    peak_ram = ram
        avg_dur = (
            round(sum(completed_durations) / len(completed_durations), 3)
            if completed_durations
            else None
        )
        return {
            "total_videos": total_videos,
            "total_jobs": len(rows),
            "completed_jobs": completed,
            "cancelled_jobs": cancelled,
            "failed_jobs": failed,
            "average_total_seconds": avg_dur,
            "last_total_seconds": round(last_duration, 3) if last_duration is not None else None,
            "peak_vram_bytes": peak_vram,
            "peak_ram_bytes": peak_ram,
            "last_peak_vram_bytes": last_peak_vram,
            "last_peak_ram_bytes": last_peak_ram,
        }
