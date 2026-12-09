"""SQLite persistence for audio generation jobs and metadata.

Uses an isolated `audio_schema` marker table so core `user_version`, `text_schema`,
`image_schema`, and `video_schema` remain completely untouched and backward-compatible.
"""

from __future__ import annotations

import json

from omnicore.audio.types import AudioError, AudioExternalApiStyle, AudioJobRecord
from omnicore.database import Database
from omnicore.text.store import timestamp

AUDIO_MIGRATIONS = (
    """
    CREATE TABLE IF NOT EXISTS audio_jobs (
        id TEXT PRIMARY KEY,
        mode TEXT NOT NULL,
        state TEXT NOT NULL,
        created_at TEXT NOT NULL,
        record TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS audio_jobs_created ON audio_jobs(created_at DESC);
    CREATE INDEX IF NOT EXISTS audio_jobs_mode ON audio_jobs(mode, created_at DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS audio_settings (
        id INTEGER PRIMARY KEY CHECK(id=1),
        external_url TEXT,
        external_api_style TEXT NOT NULL DEFAULT 'auto',
        external_allow_private INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    );
    """,
)


class AudioStore:
    def __init__(self, db: Database):
        self.db = db

    def initialize(self) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS audio_schema "
                    "(id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL)"
                )
                row = connection.execute("SELECT version FROM audio_schema WHERE id=1").fetchone()
                version = row[0] if row else 0
                if version > len(AUDIO_MIGRATIONS):
                    raise RuntimeError("Audio schema is newer than this backend")
                for index in range(version, len(AUDIO_MIGRATIONS)):
                    for statement in AUDIO_MIGRATIONS[index].split(";"):
                        if statement.strip():
                            connection.execute(statement)
                connection.execute(
                    "INSERT INTO audio_schema VALUES(1,?) "
                    "ON CONFLICT(id) DO UPDATE SET version=excluded.version",
                    (len(AUDIO_MIGRATIONS),),
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def save_job(self, record: AudioJobRecord) -> None:
        with self.db.connect() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT INTO audio_jobs(id, mode, state, created_at, record) VALUES(?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "mode=excluded.mode, state=excluded.state, record=excluded.record",
                (
                    record.id,
                    record.mode,
                    record.state,
                    record.created_at,
                    record.model_dump_json(),
                ),
            )

    def job(self, job_id: str) -> AudioJobRecord:
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT record FROM audio_jobs WHERE id=?", (job_id,)
            ).fetchone()
        if row is None:
            raise AudioError("not_found", 404)
        return AudioJobRecord.model_validate_json(row[0])

    def jobs(
        self,
        *,
        mode: str = "",
        state: str = "",
        query: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> list[AudioJobRecord]:
        bounded_limit = max(1, min(limit, 500))
        bounded_offset = max(0, offset)
        clauses: list[str] = []
        params: list[object] = []
        if mode:
            clauses.append("mode=?")
            params.append(mode)
        if state:
            clauses.append("state=?")
            params.append(state)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.db.connect() as connection:
            if query:
                rows = connection.execute(
                    f"SELECT record FROM audio_jobs {where} ORDER BY created_at DESC",  # noqa: S608
                    tuple(params),
                ).fetchall()
            else:
                query_sql = (
                    f"SELECT record FROM audio_jobs {where} "  # noqa: S608
                    "ORDER BY created_at DESC LIMIT ? OFFSET ?"
                )
                rows = connection.execute(
                    query_sql,
                    (*params, bounded_limit, bounded_offset),
                ).fetchall()
        records = [AudioJobRecord.model_validate_json(row[0]) for row in rows]
        if query:
            needle = query.casefold()
            records = [
                r
                for r in records
                if needle in r.parameters.prompt.casefold()
                or needle in r.mode.casefold()
                or needle in r.backend_id.casefold()
                or needle in (r.model_name or "").casefold()
                or needle in (r.parameters.voice or "").casefold()
                or needle in (r.parameters.style_tags or "").casefold()
                or needle in str(r.resolved_seed or r.parameters.seed)
            ]
            return records[bounded_offset : bounded_offset + bounded_limit]
        return records

    def delete_job(self, job_id: str) -> AudioJobRecord:
        with self.db.connect() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT record FROM audio_jobs WHERE id=?", (job_id,)
            ).fetchone()
            if row is None:
                raise AudioError("not_found", 404)
            record = AudioJobRecord.model_validate_json(row[0])
            connection.execute("DELETE FROM audio_jobs WHERE id=?", (job_id,))
        return record

    def get_external_config(self) -> dict[str, object] | None:
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT external_url, external_api_style, external_allow_private, updated_at "
                "FROM audio_settings WHERE id=1"
            ).fetchone()
        if row is None:
            return None
        return {
            "external_url": row["external_url"],
            "api_style": row["external_api_style"],
            "allow_private_network": bool(row["external_allow_private"]),
            "updated_at": row["updated_at"],
        }

    def save_external_config(
        self,
        *,
        external_url: str | None,
        api_style: AudioExternalApiStyle = "auto",
        allow_private_network: bool = False,
    ) -> dict[str, object]:
        now = timestamp()
        with self.db.connect() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT INTO audio_settings"
                "(id, external_url, external_api_style, external_allow_private, updated_at) "
                "VALUES(1, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "external_url=excluded.external_url, "
                "external_api_style=excluded.external_api_style, "
                "external_allow_private=excluded.external_allow_private, "
                "updated_at=excluded.updated_at",
                (external_url, api_style, int(bool(allow_private_network)), now),
            )
        return {
            "external_url": external_url,
            "api_style": api_style,
            "allow_private_network": bool(allow_private_network),
            "updated_at": now,
        }

    def clear_external_config(self) -> None:
        with self.db.connect() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM audio_settings WHERE id=1")

    def aggregate_stats(self) -> dict[str, object]:
        with self.db.connect() as connection:
            rows = connection.execute(
                "SELECT record FROM audio_jobs ORDER BY created_at DESC"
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
            st = data.get("state")
            if st == "completed":
                completed += 1
                dur = data.get("total_seconds")
                if isinstance(dur, (int, float)) and dur >= 0:
                    completed_durations.append(float(dur))
                    if last_duration is None:
                        last_duration = float(dur)
            elif st == "cancelled":
                cancelled += 1
            elif st == "failed":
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
