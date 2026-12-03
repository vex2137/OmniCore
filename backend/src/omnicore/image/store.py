"""SQLite persistence for Image models, generation jobs, and generated gallery metadata.

Uses its own `image_schema` version marker so the core v1.0.0 `user_version` and
`text_schema` contracts remain untouched and fully backward-compatible.
"""

from __future__ import annotations

import json
import sqlite3

from omnicore.database import Database
from omnicore.image.types import ImageError, ImageGenerationRecord, ImageModelRecord, ImageRecord

IMAGE_MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS image_models (
        id TEXT PRIMARY KEY,
        location TEXT NOT NULL UNIQUE,
        record TEXT NOT NULL,
        device INTEGER,
        inode INTEGER
    );
    CREATE TABLE IF NOT EXISTS image_jobs (
        id TEXT PRIMARY KEY,
        created_at TEXT NOT NULL,
        record TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS image_jobs_created ON image_jobs(created_at DESC);
    CREATE TABLE IF NOT EXISTS image_gallery (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        record TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS image_gallery_created ON image_gallery(created_at DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS image_model_dirs (
        path TEXT PRIMARY KEY,
        created_at TEXT NOT NULL
    );
    """,
)


class ImageStore:
    def __init__(self, db: Database):
        self.db = db

    def initialize(self) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS image_schema "
                    "(id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL)"
                )
                row = connection.execute(
                    "SELECT version FROM image_schema WHERE id=1"
                ).fetchone()
                version = row[0] if row else 0
                if version > len(IMAGE_MIGRATIONS):
                    raise RuntimeError("Image schema is newer than this backend")
                for index in range(version, len(IMAGE_MIGRATIONS)):
                    for statement in IMAGE_MIGRATIONS[index].split(";"):
                        if statement.strip():
                            connection.execute(statement)
                connection.execute(
                    "INSERT INTO image_schema VALUES(1,?) "
                    "ON CONFLICT(id) DO UPDATE SET version=excluded.version",
                    (len(IMAGE_MIGRATIONS),),
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def save_model(
        self, record: ImageModelRecord, *, identity: tuple[int, int] | None = None
    ) -> ImageModelRecord:
        device, inode = identity if identity else (None, None)
        with self.db.connect() as connection, connection:
            try:
                connection.execute(
                    "INSERT INTO image_models(id, location, record, device, inode) "
                    "VALUES(?,?,?,?,?) "
                    "ON CONFLICT(location) DO UPDATE SET "
                    "record=excluded.record, device=excluded.device, inode=excluded.inode",
                    (record.id, record.location, record.model_dump_json(), device, inode),
                )
            except sqlite3.IntegrityError:
                raise ImageError("validation_error", 409) from None
            row = connection.execute(
                "SELECT record FROM image_models WHERE location=?", (record.location,)
            ).fetchone()
        return ImageModelRecord.model_validate_json(row[0])

    def models(self, query: str = "") -> list[ImageModelRecord]:
        with self.db.connect() as connection:
            rows = connection.execute("SELECT record FROM image_models ORDER BY id").fetchall()
        records = [ImageModelRecord.model_validate_json(row[0]) for row in rows]
        if query:
            needle = query.casefold()
            records = [
                r
                for r in records
                if needle in r.name.casefold()
                or needle in r.architecture.casefold()
                or needle in r.format.casefold()
            ]
        return sorted(records, key=lambda r: r.name.casefold())

    def model(self, model_id: str) -> ImageModelRecord:
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT record FROM image_models WHERE id=?", (model_id,)
            ).fetchone()
        if row is None:
            raise ImageError("not_found", 404)
        return ImageModelRecord.model_validate_json(row[0])

    def model_by_location(self, location: str) -> ImageModelRecord | None:
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT record FROM image_models WHERE location=?", (location,)
            ).fetchone()
        return ImageModelRecord.model_validate_json(row[0]) if row else None

    def model_identity(self, model_id: str) -> tuple[int | None, int | None]:
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT device, inode FROM image_models WHERE id=?", (model_id,)
            ).fetchone()
        if row is None:
            raise ImageError("not_found", 404)
        return row[0], row[1]

    def delete_model(self, model_id: str) -> None:
        with self.db.connect() as connection, connection:
            cursor = connection.execute("DELETE FROM image_models WHERE id=?", (model_id,))
            if cursor.rowcount == 0:
                raise ImageError("not_found", 404)

    def scan_dirs(self) -> list[str]:
        with self.db.connect() as connection:
            rows = connection.execute(
                "SELECT path FROM image_model_dirs ORDER BY created_at ASC, path ASC"
            ).fetchall()
        return [row[0] for row in rows]

    def add_scan_dir(self, path: str, created_at: str) -> None:
        with self.db.connect() as connection, connection:
            connection.execute(
                "INSERT OR IGNORE INTO image_model_dirs(path, created_at) VALUES(?, ?)",
                (path, created_at),
            )

    def remove_scan_dir(self, path: str) -> bool:
        with self.db.connect() as connection, connection:
            cursor = connection.execute("DELETE FROM image_model_dirs WHERE path=?", (path,))
        return cursor.rowcount > 0

    def save_job(self, record: ImageGenerationRecord) -> None:
        with self.db.connect() as connection, connection:
            connection.execute(
                "INSERT INTO image_jobs(id, created_at, record) VALUES(?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET record=excluded.record",
                (record.id, record.created_at, record.model_dump_json()),
            )

    def job(self, job_id: str) -> ImageGenerationRecord:
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT record FROM image_jobs WHERE id=?", (job_id,)
            ).fetchone()
        if row is None:
            raise ImageError("not_found", 404)
        return ImageGenerationRecord.model_validate_json(row[0])

    def jobs(self, limit: int = 100) -> list[ImageGenerationRecord]:
        with self.db.connect() as connection:
            rows = connection.execute(
                "SELECT record FROM image_jobs ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [ImageGenerationRecord.model_validate_json(row[0]) for row in rows]

    def save_image(self, record: ImageRecord) -> ImageRecord:
        with self.db.connect() as connection, connection:
            connection.execute(
                "INSERT INTO image_gallery(id, job_id, created_at, record) VALUES(?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET record=excluded.record",
                (record.id, record.job_id, record.created_at, record.model_dump_json()),
            )
        return record

    def image(self, image_id: str) -> ImageRecord:
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT record FROM image_gallery WHERE id=?", (image_id,)
            ).fetchone()
        if row is None:
            raise ImageError("not_found", 404)
        return ImageRecord.model_validate_json(row[0])

    def images(self, *, query: str = "", limit: int = 100, offset: int = 0) -> list[ImageRecord]:
        with self.db.connect() as connection:
            rows = connection.execute(
                "SELECT record FROM image_gallery ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (max(1, min(limit, 500)), max(0, offset)),
            ).fetchall()
        records = [ImageRecord.model_validate_json(row[0]) for row in rows]
        if query:
            needle = query.casefold()
            records = [
                r
                for r in records
                if needle in r.prompt.casefold()
                or needle in r.model_name.casefold()
                or needle in str(r.seed)
            ]
        return records

    def delete_image(self, image_id: str) -> ImageRecord:
        record = self.image(image_id)
        with self.db.connect() as connection, connection:
            connection.execute("DELETE FROM image_gallery WHERE id=?", (image_id,))
        return record

    def aggregate_stats(self) -> dict[str, object]:
        with self.db.connect() as connection:
            total_images = connection.execute("SELECT COUNT(*) FROM image_gallery").fetchone()[0]
            rows = connection.execute(
                "SELECT record FROM image_jobs ORDER BY created_at DESC"
            ).fetchall()
        completed_durations: list[float] = []
        peak_vram: int | None = None
        last_peak_vram: int | None = None
        last_duration: float | None = None
        completed = cancelled = failed = 0
        for row in rows:
            data = json.loads(row[0])
            state = data.get("state")
            if state == "completed":
                completed += 1
                dur = data.get("generation_seconds")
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
        avg_dur = (
            round(sum(completed_durations) / len(completed_durations), 3)
            if completed_durations
            else None
        )
        return {
            "total_images": total_images,
            "total_jobs": len(rows),
            "completed_jobs": completed,
            "cancelled_jobs": cancelled,
            "failed_jobs": failed,
            "average_generation_seconds": avg_dur,
            "last_generation_seconds": round(last_duration, 3)
            if last_duration is not None
            else None,
            "peak_vram_bytes": peak_vram,
            "last_peak_vram_bytes": last_peak_vram,
        }
