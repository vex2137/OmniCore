import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import Field, field_validator

from omnicore.schemas import WireModel
from omnicore.text.artifacts import (
    MAX_ARTIFACTS_PER_CONVERSATION,
    ArchivedArtifact,
    ArtifactStore,
    remap_artifact_markers,
)
from omnicore.text.store import TextStore, timestamp
from omnicore.text.types import GenerationParameters, GenerationStatistics, TextError


class Conversation(WireModel):
    id: str
    title: str = Field(default="", max_length=256)
    model_id: str | None = None
    parameters: GenerationParameters = Field(default_factory=GenerationParameters)
    created_at: str
    updated_at: str
    title_status: str | None = None
    pinned: bool = False


class MessageRecord(WireModel):
    id: str
    conversation_id: str
    role: Literal["system", "user", "assistant"]
    content: str = Field(default="", max_length=1_000_000)
    images: list[str] = Field(default_factory=list, max_length=16)
    status: Literal["completed", "running", "cancelled", "failed", "interrupted"] = "completed"
    created_at: str
    generation_id: str | None = None
    continuation_of: str | None = Field(default=None, max_length=128)
    parameters: GenerationParameters | None = None
    model_id: str | None = Field(default=None, max_length=128)
    model_name: str | None = Field(default=None, max_length=1024)
    reasoning_content: str = Field(default="", max_length=1_000_000)
    error_code: str | None = Field(default=None, max_length=128)
    statistics: GenerationStatistics | None = None

    @field_validator("created_at")
    @classmethod
    def validate_timestamp(cls, value):
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError("Timestamp requires a timezone")
        return parsed.astimezone(UTC).isoformat()


class ConversationExport(WireModel):
    schema_version: Literal[1, 2] = 1
    title: str = Field(max_length=256)
    model_id: str | None = None
    parameters: GenerationParameters
    messages: list[MessageRecord] = Field(max_length=10000)
    artifacts: list[ArchivedArtifact] = Field(
        default_factory=list, max_length=MAX_ARTIFACTS_PER_CONVERSATION
    )

    @field_validator("artifacts")
    @classmethod
    def unique_artifacts(cls, value):
        if len({a.id for a in value}) != len(value) or len({a.filename for a in value}) != len(
            value
        ):
            raise ValueError("Duplicate artifact")
        return value


class AllConversationsExport(WireModel):
    schema_version: Literal[1, 2] = 1
    exported_at: str
    count: int = Field(ge=0)
    conversations: list[ConversationExport] = Field(default_factory=list)


class Conversations:
    def __init__(self, store: TextStore):
        self.store = store

    def create(self, title="", model_id=None, parameters=None):
        conversation = Conversation(
            id=uuid.uuid4().hex,
            title=title,
            model_id=model_id,
            parameters=parameters or GenerationParameters(),
            created_at=timestamp(),
            updated_at=timestamp(),
        )
        with self.store.db.connect() as connection, connection:
            connection.execute(
                "INSERT INTO text_conversations VALUES(?,?)",
                (conversation.id, conversation.model_dump_json()),
            )
        return conversation

    def get(self, conversation_id):
        with self.store.db.connect() as connection:
            row = connection.execute(
                "SELECT record FROM text_conversations WHERE id=?", (conversation_id,)
            ).fetchone()
        if row is None:
            raise TextError("not_found", 404)
        return Conversation.model_validate_json(row[0])

    def list(self, query="", *, offset=0, limit=None):
        with self.store.db.connect() as connection:
            page = (-1 if limit is None else limit, offset)
            if query:
                # Match literal substrings with Python Unicode casefold. EXISTS stops on
                # the first matching message and uses the conversation/sequence index.
                needle = query.casefold()
                connection.create_function(
                    "contains_text", 1, lambda text: needle in (text or "").casefold()
                )
                rows = connection.execute(
                    "SELECT c.record FROM text_conversations c WHERE "
                    "contains_text(json_extract(c.record, '$.title')) OR EXISTS ("
                    "SELECT 1 FROM text_messages m WHERE m.conversation_id=c.id AND "
                    "contains_text(json_extract(m.record, '$.content'))) "
                    "ORDER BY c.rowid DESC LIMIT ? OFFSET ?",
                    page,
                )
            else:
                rows = connection.execute(
                    "SELECT record FROM text_conversations ORDER BY rowid DESC LIMIT ? OFFSET ?",
                    page,
                )
            return [Conversation.model_validate_json(row[0]) for row in rows]

    def update(self, conversation_id, **changes):
        with self.store.db.connect() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT record FROM text_conversations WHERE id=?", (conversation_id,)
            ).fetchone()
            if row is None:
                raise TextError("not_found", 404)
            record = Conversation.model_validate_json(row[0]).model_dump()
            # PATCH carries only the nested fields that were explicitly supplied.
            # Internal callers may still replace the complete GenerationParameters.
            if isinstance(changes.get("parameters"), dict):
                changes["parameters"] = {**record["parameters"], **changes["parameters"]}
            record.update(changes, updated_at=timestamp())
            updated = Conversation.model_validate(record)
            connection.execute(
                "UPDATE text_conversations SET record=? WHERE id=?",
                (updated.model_dump_json(), conversation_id),
            )
        return updated

    def delete(self, conversation_id):
        self.get(conversation_id)
        with self.store.db.connect() as connection, connection:
            connection.execute("DELETE FROM text_conversations WHERE id=?", (conversation_id,))
            connection.execute(
                "DELETE FROM text_jobs WHERE kind='agent-settings' AND id=?", (conversation_id,)
            )
            connection.execute(
                "DELETE FROM text_generation_keys WHERE job_id IN "
                "(SELECT id FROM text_jobs WHERE kind='generation' "
                "AND json_extract(record, '$.conversation_id')=?)",
                (conversation_id,),
            )
            connection.execute(
                "DELETE FROM text_jobs WHERE kind IN "
                "('generation','agent-run','agent-folder-grant') "
                "AND json_extract(record, '$.conversation_id')=?",
                (conversation_id,),
            )

    def delete_all(self) -> int:
        with self.store.db.connect() as connection, connection:
            removed = connection.execute("SELECT COUNT(*) FROM text_conversations").fetchone()[0]
            connection.execute("DELETE FROM text_conversations")
            connection.execute("DELETE FROM conversation_summaries")
            connection.execute("DELETE FROM text_generation_keys")
            connection.execute(
                "DELETE FROM text_jobs WHERE kind IN "
                "('agent-settings', 'agent-run', 'agent-folder-grant', 'generation')"
            )
        return int(removed)

    def messages(self, conversation_id, query=""):
        self.get(conversation_id)
        with self.store.db.connect() as connection:
            rows = connection.execute(
                "SELECT record FROM text_messages WHERE conversation_id=? ORDER BY seq",
                (conversation_id,),
            ).fetchall()
        records = [MessageRecord.model_validate_json(row[0]) for row in rows]
        return [record for record in records if query.casefold() in record.content.casefold()]

    def add_message(self, conversation_id, role, content, **extra):
        self.get(conversation_id)
        record = MessageRecord(
            id=uuid.uuid4().hex,
            conversation_id=conversation_id,
            role=role,
            content=content,
            created_at=timestamp(),
            **extra,
        )
        with self.store.db.connect() as connection, connection:
            connection.execute(
                "INSERT INTO text_messages(id,conversation_id,generation_id,record) "
                "VALUES(?,?,?,?)",
                (record.id, conversation_id, record.generation_id, record.model_dump_json()),
            )
        return record

    @staticmethod
    def _remove_deleted_jobs(connection, conversation_id):
        # Called after deleting a message range. A retained message still owns its job.
        connection.execute(
            "DELETE FROM text_generation_keys WHERE job_id IN ("
            "SELECT id FROM text_jobs WHERE kind='generation' "
            "AND json_extract(record, '$.conversation_id')=? "
            "AND NOT EXISTS (SELECT 1 FROM text_messages WHERE generation_id=text_jobs.id))",
            (conversation_id,),
        )
        connection.execute(
            "DELETE FROM text_jobs WHERE kind='generation' "
            "AND json_extract(record, '$.conversation_id')=? "
            "AND NOT EXISTS (SELECT 1 FROM text_messages WHERE generation_id=text_jobs.id)",
            (conversation_id,),
        )

    def update_message(
        self, conversation_id: str, message_id: str, content: str, *, truncate_after: bool = False
    ) -> MessageRecord:
        self.get(conversation_id)
        with self.store.db.connect() as connection, connection:
            row = connection.execute(
                "SELECT seq, record FROM text_messages WHERE conversation_id=? AND id=?",
                (conversation_id, message_id),
            ).fetchone()
            if row is None:
                raise TextError("not_found", 404)
            seq, raw = row
            updated = MessageRecord.model_validate_json(raw).model_copy(update={"content": content})
            connection.execute(
                "UPDATE text_messages SET record=? WHERE conversation_id=? AND id=?",
                (updated.model_dump_json(), conversation_id, message_id),
            )
            if truncate_after:
                connection.execute(
                    "DELETE FROM text_messages WHERE conversation_id=? AND seq>?",
                    (conversation_id, seq),
                )
                self._remove_deleted_jobs(connection, conversation_id)
            # Editing a summarized message preserves its ID, so the boundary alone
            # cannot establish that the saved prefix is still current.
            connection.execute(
                "DELETE FROM conversation_summaries WHERE conversation_id=?",
                (conversation_id,),
            )
        return updated

    def delete_message(
        self, conversation_id: str, message_id: str, *, truncate_after: bool = False
    ) -> int:
        self.get(conversation_id)
        with self.store.db.connect() as connection, connection:
            row = connection.execute(
                "SELECT seq FROM text_messages WHERE conversation_id=? AND id=?",
                (conversation_id, message_id),
            ).fetchone()
            if row is None:
                raise TextError("not_found", 404)
            seq = row[0]
            if truncate_after:
                cur = connection.execute(
                    "DELETE FROM text_messages WHERE conversation_id=? AND seq>=?",
                    (conversation_id, seq),
                )
            else:
                cur = connection.execute(
                    "DELETE FROM text_messages WHERE conversation_id=? AND id=?",
                    (conversation_id, message_id),
                )
            connection.execute(
                "DELETE FROM conversation_summaries WHERE conversation_id=?",
                (conversation_id,),
            )
            self._remove_deleted_jobs(connection, conversation_id)
            return int(cur.rowcount or 0)

    def clear_messages(self, conversation_id: str) -> int:
        self.get(conversation_id)
        with self.store.db.connect() as connection, connection:
            cur = connection.execute(
                "DELETE FROM text_messages WHERE conversation_id=?",
                (conversation_id,),
            )
            connection.execute(
                "DELETE FROM conversation_summaries WHERE conversation_id=?",
                (conversation_id,),
            )
            self._remove_deleted_jobs(connection, conversation_id)
            return int(cur.rowcount or 0)

    def branch(
        self,
        conversation_id: str,
        *,
        up_to_message_id: str | None = None,
        title: str | None = None,
    ) -> Conversation:
        source = self.get(conversation_id)
        msgs = self.messages(conversation_id)
        if up_to_message_id is not None:
            idx = next((i for i, m in enumerate(msgs) if m.id == up_to_message_id), None)
            if idx is None:
                raise TextError("not_found", 404)
            msgs = msgs[: idx + 1]
        branch_title = (title or f"{source.title or 'Chat'} (Branch)")[:256]
        return self.import_json(
            ConversationExport(
                title=branch_title,
                model_id=source.model_id,
                parameters=source.parameters,
                messages=msgs,
                artifacts=ArtifactStore(self.store.db).archive(
                    conversation_id,
                    boundary=datetime.fromisoformat(msgs[-1].created_at)
                    if up_to_message_id
                    else None,
                    messages=msgs,
                ),
            )
        )

    def save_assistant(
        self, conversation_id, generation_id, content, status, parameters, **metadata
    ):
        with self.store.db.connect() as connection, connection:
            previous = connection.execute(
                "SELECT record FROM text_messages WHERE generation_id=?", (generation_id,)
            ).fetchone()
            if previous:
                record = MessageRecord.model_validate_json(previous[0])
                record = record.model_copy(
                    update={"content": content, "status": status, **metadata}
                )
                connection.execute(
                    "UPDATE text_messages SET record=? WHERE generation_id=?",
                    (record.model_dump_json(), generation_id),
                )
            else:
                record = MessageRecord(
                    id=uuid.uuid4().hex,
                    conversation_id=conversation_id,
                    generation_id=generation_id,
                    role="assistant",
                    content=content,
                    status=status,
                    parameters=parameters,
                    created_at=timestamp(),
                    **metadata,
                )
                connection.execute(
                    "INSERT INTO text_messages(id,conversation_id,generation_id,record) "
                    "VALUES(?,?,?,?)",
                    (record.id, conversation_id, generation_id, record.model_dump_json()),
                )
        return record

    def export(self, conversation_id, *, include_artifacts=True):
        record = self.get(conversation_id)
        archived = (
            ArtifactStore(self.store.db).archive(conversation_id) if include_artifacts else []
        )
        return ConversationExport(
            schema_version=2 if archived else 1,
            title=record.title,
            model_id=record.model_id,
            parameters=record.parameters,
            messages=self.messages(conversation_id),
            artifacts=archived,
        )

    def export_all(self, *, include_artifacts=True) -> AllConversationsExport:
        items = self.list()
        exported = [self.export(conv.id, include_artifacts=include_artifacts) for conv in items]
        return AllConversationsExport(
            schema_version=2 if any(conv.artifacts for conv in exported) else 1,
            exported_at=timestamp(),
            count=len(exported),
            conversations=exported,
        )

    def import_json(self, document: ConversationExport):
        # New IDs prevent overwriting unrelated history; content, timestamps and parameters survive.
        record = Conversation(
            id=uuid.uuid4().hex,
            title=document.title,
            model_id=document.model_id,
            parameters=document.parameters,
            created_at=timestamp(),
            updated_at=timestamp(),
        )
        with self.store.db.connect() as connection, connection:
            connection.execute(
                "INSERT INTO text_conversations VALUES(?,?)", (record.id, record.model_dump_json())
            )
            identifiers = ArtifactStore.restore(connection, record.id, document.artifacts)
            previous = previous_source = None
            for original in document.messages:
                parent_id = (
                    previous.id
                    if previous
                    and previous.role == "assistant"
                    and original.role == "user"
                    and original.continuation_of == previous_source
                    else None
                )
                imported = original.model_copy(
                    update={
                        "id": uuid.uuid4().hex,
                        "conversation_id": record.id,
                        "generation_id": None,
                        "continuation_of": parent_id,
                        "content": remap_artifact_markers(original.content, identifiers),
                        "status": "interrupted"
                        if original.status == "running"
                        else original.status,
                    }
                )
                connection.execute(
                    "INSERT INTO text_messages(id,conversation_id,generation_id,record) "
                    "VALUES(?,?,NULL,?)",
                    (imported.id, record.id, imported.model_dump_json()),
                )
                previous, previous_source = imported, original.id
        return record
