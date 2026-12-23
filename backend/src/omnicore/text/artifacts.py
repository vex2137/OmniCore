"""Stateful conversation-scoped Code Artifacts with version history and diff/patch editing."""

from __future__ import annotations

import difflib
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator

from omnicore.database import Database
from omnicore.schemas import WireModel
from omnicore.text.types import TextError

MAX_ARTIFACT_CONTENT_CHARS = 500_000
MAX_ARTIFACTS_PER_CONVERSATION = 64

_EXT_TO_LANG: dict[str, str] = {
    ".py": "python",
    ".rs": "rust",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "jsx",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".md": "markdown",
    ".sh": "bash",
    ".bash": "bash",
    ".fish": "fish",
    ".sql": "sql",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".hpp": "cpp",
    ".go": "go",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".xml": "xml",
    ".svg": "xml",
    ".txt": "text",
}

_LANG_TO_EXT: dict[str, str] = {
    "python": ".py",
    "rust": ".rs",
    "javascript": ".js",
    "jsx": ".jsx",
    "typescript": ".ts",
    "tsx": ".tsx",
    "html": ".html",
    "css": ".css",
    "scss": ".scss",
    "json": ".json",
    "yaml": ".yaml",
    "toml": ".toml",
    "markdown": ".md",
    "bash": ".sh",
    "fish": ".fish",
    "sql": ".sql",
    "c": ".c",
    "cpp": ".cpp",
    "go": ".go",
    "java": ".java",
    "kotlin": ".kt",
    "xml": ".xml",
    "svg": ".svg",
}

_MIME_TO_LANG_EXT: dict[str, tuple[str, str]] = {
    "text/html": ("html", ".html"),
    "application/vnd.ant.html": ("html", ".html"),
    "application/python": ("python", ".py"),
    "text/python": ("python", ".py"),
    "text/x-python": ("python", ".py"),
    "text/rust": ("rust", ".rs"),
    "application/rust": ("rust", ".rs"),
    "text/x-rust": ("rust", ".rs"),
    "text/javascript": ("javascript", ".js"),
    "application/javascript": ("javascript", ".js"),
    "text/typescript": ("typescript", ".ts"),
    "application/typescript": ("typescript", ".ts"),
    "application/vnd.ant.react": ("jsx", ".jsx"),
    "text/jsx": ("jsx", ".jsx"),
    "text/tsx": ("tsx", ".tsx"),
    "text/css": ("css", ".css"),
    "application/json": ("json", ".json"),
    "text/json": ("json", ".json"),
    "image/svg+xml": ("xml", ".svg"),
    "text/markdown": ("markdown", ".md"),
    "application/x-sh": ("bash", ".sh"),
    "text/x-shellscript": ("bash", ".sh"),
    "text/bash": ("bash", ".sh"),
    "text/sql": ("sql", ".sql"),
    "application/sql": ("sql", ".sql"),
    "text/xml": ("xml", ".xml"),
    "application/xml": ("xml", ".xml"),
    "text/plain": ("text", ".txt"),
}

_OUTLINE_PATTERNS = (
    re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\("),
    re.compile(r"^\s*class\s+([A-Za-z_]\w*)"),
    re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)"),
    re.compile(r"^\s*(?:pub\s+)?(?:struct|enum|trait|impl)\s+([A-Za-z_]\w*)"),
    re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_]\w*)"),
    re.compile(r"^\s*(?:export\s+)?(?:const|let|class)\s+([A-Za-z_]\w*)\s*="),
    re.compile(r"^\s*#{1,2}\s+(.{1,60})$"),
)

_ARTIFACT_MARKER_RE = re.compile(
    r"\[\[artifact:(?P<id>[a-zA-Z0-9_-]+)\|(?P<filename>[^|\]]+)\|v(?P<version>\d+)\|"
    r"(?P<lines>\d+)\|\+(?P<added>\d+)\|-(?P<removed>\d+)\]\]"
)

_CREATE_TAG_RE = re.compile(
    r"<artifact_create\b(?P<attrs>[^>]*)>(?P<body>[\s\S]*?)</artifact_create>",
    re.IGNORECASE,
)
_PATCH_TAG_RE = re.compile(
    r"<artifact_patch\b(?P<attrs>[^>]*)>(?P<body>[\s\S]*?)</artifact_patch>",
    re.IGNORECASE,
)
_ALIAS_ARTIFACT_TAG_RE = re.compile(
    r"<artifact\b(?P<attrs>[^>]*)>(?P<body>[\s\S]*?)</artifact>",
    re.IGNORECASE,
)
_VERSION_SUFFIX_RE = re.compile(r"(?:[-_\s]+v\d+)$", re.IGNORECASE)
_ATTR_RE = re.compile(r"""([a-zA-Z_][a-zA-Z0-9_-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_SEARCH_BLOCK_RE = re.compile(
    r"<<<SEARCH\r?\n(?P<search>[\s\S]*?)\r?\n===\r?\n(?P<replace>[\s\S]*?)\r?\n>>>",
)
_HUNK_HEADER_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")
_FENCED_CODE_RE = re.compile(r"```(?P<info>[^\r\n]*)\r?\n(?P<body>[\s\S]*?)\r?\n```")
_FENCE_LANG_ALIASES: dict[str, str] = {
    "py": "python",
    "python3": "python",
    "js": "javascript",
    "mjs": "javascript",
    "cjs": "javascript",
    "ts": "typescript",
    "htm": "html",
    "xhtml": "html",
    "sh": "bash",
    "shell": "bash",
    "zsh": "bash",
    "yml": "yaml",
    "md": "markdown",
    "rs": "rust",
    "c++": "cpp",
    "cxx": "cpp",
    "kt": "kotlin",
}
_AUTO_CAPTURE_LANGS = frozenset(_LANG_TO_EXT.keys())
_PRECEDING_FILENAME_RE = re.compile(
    r"(?:^|[\s`*'\"(#:/])([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\."
    r"(?:py|rs|js|jsx|ts|tsx|html|htm|css|scss|json|ya?ml|toml|md|sh|fish|sql|c|h|cpp|hpp|go|java|kt|xml|svg|txt))"
    r"(?:[`*'\"():\s]|$)",
    re.IGNORECASE,
)
_FIRST_LINE_COMMENT_FILE_RE = re.compile(
    r"^\s*(?:#|//|/\*|<!--|--)\s*(?:file(?:name)?\s*[:=]\s*)?"
    r"([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\."
    r"(?:py|rs|js|jsx|ts|tsx|html|htm|css|scss|json|ya?ml|toml|md|sh|fish|sql|c|h|cpp|hpp|go|java|kt|xml|svg|txt))"
    r"\s*(?:\*/|-->)?\s*$",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def sanitize_artifact_filename(raw: str) -> str:
    """Normalize and validate an artifact filename (no traversal or control chars)."""
    cleaned = (raw or "").strip().replace("\\", "/")
    if not cleaned:
        raise TextError("invalid_artifact_filename", 422, detail="Artifact filename is required.")
    if any(ord(ch) < 32 or ch in '<>:"|?*' for ch in cleaned):
        raise TextError(
            "invalid_artifact_filename",
            422,
            detail="Artifact filename contains invalid characters.",
        )
    parts = [part for part in cleaned.split("/") if part and part != "."]
    if not parts or any(part == ".." for part in parts):
        raise TextError(
            "invalid_artifact_filename",
            422,
            detail="Artifact filename cannot traverse parent directories.",
        )
    normalized = "/".join(parts)
    if len(normalized) > 200:
        raise TextError(
            "invalid_artifact_filename",
            422,
            detail="Artifact filename exceeds 200 characters.",
        )
    return normalized


def infer_language(filename: str, explicit: str | None = None) -> str:
    if explicit and explicit.strip():
        lang = re.sub(r"[^a-zA-Z0-9_+#.-]", "", explicit.strip().lower())
        if lang:
            return lang[:64]
    suffix = Path(filename).suffix.lower()
    return _EXT_TO_LANG.get(suffix, "text")


def count_lines(content: str) -> int:
    if not content:
        return 0
    return len(content.splitlines())


def build_outline(content: str, *, max_items: int = 6) -> str:
    """Extract a compact comma-separated symbol/heading outline for prompt indexing."""
    if not content:
        return ""
    items: list[str] = []
    seen: set[str] = set()
    for line in content.splitlines()[:400]:
        for pattern in _OUTLINE_PATTERNS:
            match = pattern.match(line)
            if match:
                symbol = match.group(1).strip()
                if symbol and symbol not in seen:
                    seen.add(symbol)
                    items.append(symbol)
                break
        if len(items) >= max_items:
            break
    summary = ", ".join(items)
    return summary[:240]


def compute_line_delta(old_content: str, new_content: str) -> tuple[int, int]:
    """Return ``(added_lines, removed_lines)`` between two text snapshots."""
    old_lines = old_content.splitlines()
    new_lines = new_content.splitlines()
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
    added = 0
    removed = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "insert":
            added += j2 - j1
        elif tag == "delete":
            removed += i2 - i1
        elif tag == "replace":
            removed += i2 - i1
            added += j2 - j1
    return added, removed


def format_artifact_marker(artifact: ArtifactSummary) -> str:
    """Format the inline marker stored in chat messages and rendered as a UI card."""
    return (
        f"[[artifact:{artifact.id}|{artifact.filename}|v{artifact.version}|"
        f"{artifact.line_count}|+{artifact.added_lines}|-{artifact.removed_lines}]]"
    )


def format_artifact_stub(filename: str, artifact_id: str, version: int, line_count: int) -> str:
    """Compact prompt reference replacing raw code walls in older conversation turns."""
    return (
        f"[Artifact: {filename} (id={artifact_id}, v{version}, {line_count} lines) — "
        "current code available via artifact tools; do not reprint full file unless asked]"
    )


class ArtifactEdit(WireModel):
    search: str = Field(min_length=1, max_length=250_000)
    replace: str = Field(default="", max_length=250_000)


class ArtifactSummary(WireModel):
    id: str = Field(min_length=1, max_length=128)
    conversation_id: str = Field(min_length=1, max_length=128)
    filename: str = Field(min_length=1, max_length=200)
    language: str = Field(default="text", max_length=64)
    version: int = Field(ge=1)
    line_count: int = Field(ge=0)
    added_lines: int = Field(default=0, ge=0)
    removed_lines: int = Field(default=0, ge=0)
    outline: str = Field(default="", max_length=256)
    created_at: str
    updated_at: str
    content: str | None = None


class ArtifactVersionRecord(WireModel):
    version: int = Field(ge=1)
    content: str
    line_count: int = Field(ge=0)
    added_lines: int = Field(default=0, ge=0)
    removed_lines: int = Field(default=0, ge=0)
    summary: str = Field(default="", max_length=256)
    created_at: str


class ArchivedArtifact(WireModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    filename: str = Field(min_length=1, max_length=200)
    language: str = Field(max_length=64)
    versions: list[ArtifactVersionRecord] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_history(self):
        if sanitize_artifact_filename(self.filename) != self.filename:
            raise ValueError("Invalid archive filename")
        for index, item in enumerate(self.versions, 1):
            if item.version != index or len(item.content) > MAX_ARTIFACT_CONTENT_CHARS:
                raise ValueError("Invalid artifact revision")
            if datetime.fromisoformat(item.created_at).tzinfo is None:
                raise ValueError("Missing timezone")
        return self


def remap_artifact_markers(content: str, identifiers: dict[str, str]) -> str:
    def replace(match):
        old = match["id"]
        return match[0].replace(f"artifact:{old}|", f"artifact:{identifiers.get(old, old)}|", 1)

    return _ARTIFACT_MARKER_RE.sub(replace, content) if identifiers else content


class ArtifactDetail(ArtifactSummary):
    content: str
    versions: list[ArtifactVersionRecord] = Field(default_factory=list)


class ArtifactCreateRequest(WireModel):
    filename: str = Field(min_length=1, max_length=200)
    language: str | None = Field(default=None, max_length=64)
    content: str = Field(max_length=MAX_ARTIFACT_CONTENT_CHARS)
    summary: str | None = Field(default=None, max_length=256)

    @field_validator("filename")
    @classmethod
    def _validate_filename(cls, value: str) -> str:
        return sanitize_artifact_filename(value)


class ArtifactPatchRequest(WireModel):
    edits: list[ArtifactEdit] | None = Field(default=None, max_length=64)
    unified_diff: str | None = Field(default=None, max_length=MAX_ARTIFACT_CONTENT_CHARS)
    content: str | None = Field(default=None, max_length=MAX_ARTIFACT_CONTENT_CHARS)
    language: str | None = Field(default=None, max_length=64)
    summary: str | None = Field(default=None, max_length=256)


class ArtifactDirectiveOutcome(WireModel):
    action: Literal["created", "patched", "failed"]
    artifact: ArtifactSummary | None = None
    target: str
    error: str | None = None


def _closest_line_hint(content: str, search: str) -> tuple[int, str]:
    lines = content.splitlines()
    if not lines:
        return 1, "(empty file)"
    needle_first = next((ln.strip() for ln in search.splitlines() if ln.strip()), search.strip())
    best_idx = 0
    best_ratio = -1.0
    for idx, line in enumerate(lines):
        ratio = difflib.SequenceMatcher(None, needle_first, line.strip()).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_idx = idx
    return best_idx + 1, lines[best_idx][:120]


def apply_search_replace_edits(content: str, edits: list[ArtifactEdit]) -> str:
    """Apply ordered search/replace edits with exact or trailing-whitespace-tolerant matching."""
    if not edits:
        raise TextError("artifact_patch_failed", 422, detail="No edits supplied.")
    current = content.replace("\r\n", "\n")
    for idx, edit in enumerate(edits, start=1):
        search = edit.search.replace("\r\n", "\n")
        replace = edit.replace.replace("\r\n", "\n")
        count = current.count(search)
        if count == 1:
            current = current.replace(search, replace, 1)
            continue
        if count > 1:
            raise TextError(
                "artifact_patch_ambiguous",
                422,
                detail=(
                    f"Edit #{idx}: search block matched {count} locations; "
                    "include more surrounding context lines."
                ),
            )
        # Fallback: match line-by-line ignoring trailing spaces on each line.
        cur_lines = current.split("\n")
        src_lines = search.split("\n")
        matches: list[int] = []
        limit = len(cur_lines) - len(src_lines) + 1
        if limit > 0:
            norm_src = [ln.rstrip() for ln in src_lines]
            for pos in range(limit):
                if [cur_lines[pos + off].rstrip() for off in range(len(src_lines))] == norm_src:
                    matches.append(pos)
        if len(matches) == 1:
            pos = matches[0]
            rep_lines = replace.split("\n")
            cur_lines[pos : pos + len(src_lines)] = rep_lines
            current = "\n".join(cur_lines)
            continue
        if len(matches) > 1:
            raise TextError(
                "artifact_patch_ambiguous",
                422,
                detail=(
                    f"Edit #{idx}: search block matched {len(matches)} locations; "
                    "include more surrounding context lines."
                ),
            )
        hint_line, actual_text = _closest_line_hint(current, search)
        expected_preview = search.splitlines()[0][:100] if search.splitlines() else search[:100]
        raise TextError(
            "artifact_patch_failed",
            422,
            detail=(
                f"Edit #{idx}: search block did not match. Closest line {hint_line}: "
                f"{actual_text!r} (expected start: {expected_preview!r})."
            ),
        )
    return current


def apply_unified_diff(content: str, diff_text: str) -> str:
    """Apply a standard unified diff to ``content`` with clear mismatch diagnostics."""
    norm_content = content.replace("\r\n", "\n")
    trailing_nl = norm_content.endswith("\n")
    lines = norm_content.splitlines()
    diff_lines = diff_text.replace("\r\n", "\n").splitlines()

    hunks: list[tuple[int, list[str]]] = []
    idx = 0
    while idx < len(diff_lines):
        line = diff_lines[idx]
        match = _HUNK_HEADER_RE.match(line)
        if match:
            old_start = max(1, int(match.group(1)))
            idx += 1
            body: list[str] = []
            while idx < len(diff_lines) and not _HUNK_HEADER_RE.match(diff_lines[idx]):
                if diff_lines[idx].startswith(("--- ", "+++ ")):
                    break
                if diff_lines[idx].startswith("\\ No newline at end of file"):
                    idx += 1
                    continue
                body.append(diff_lines[idx])
                idx += 1
            hunks.append((old_start, body))
        else:
            idx += 1

    if not hunks:
        raise TextError(
            "artifact_patch_failed",
            422,
            detail="Unified diff contains no valid @@ hunk headers.",
        )

    offset = 0
    for hunk_no, (old_start, body) in enumerate(hunks, start=1):
        expected_old: list[str] = []
        new_block: list[str] = []
        for raw in body:
            if not raw:
                expected_old.append("")
                new_block.append("")
            elif raw[0] == " ":
                expected_old.append(raw[1:])
                new_block.append(raw[1:])
            elif raw[0] == "-":
                expected_old.append(raw[1:])
            elif raw[0] == "+":
                new_block.append(raw[1:])
            else:
                raise TextError(
                    "artifact_patch_failed",
                    422,
                    detail=f"Hunk #{hunk_no}: unexpected diff line prefix {raw[:40]!r}.",
                )

        target_pos = max(0, old_start - 1 + offset)
        matched_pos: int | None = None
        # Exact position first, then bounded fuzzy window (±8 lines).
        for delta in (0, -1, 1, -2, 2, -3, 3, -4, 4, -5, 5, -6, 6, -7, 7, -8, 8):
            cand = target_pos + delta
            if cand < 0 or cand + len(expected_old) > len(lines):
                continue
            if lines[cand : cand + len(expected_old)] == expected_old:
                matched_pos = cand
                break
        if matched_pos is None:
            actual_slice = lines[target_pos : target_pos + max(1, len(expected_old))]
            actual_first = actual_slice[0][:100] if actual_slice else "(EOF)"
            exp_first = expected_old[0][:100] if expected_old else "(empty)"
            raise TextError(
                "artifact_patch_failed",
                422,
                detail=(
                    f"Hunk #{hunk_no} at line {old_start} did not match "
                    f"(expected {exp_first!r}, found {actual_first!r})."
                ),
            )
        lines[matched_pos : matched_pos + len(expected_old)] = new_block
        offset += len(new_block) - len(expected_old)

    result = "\n".join(lines)
    if trailing_nl and result and not result.endswith("\n"):
        result += "\n"
    return result


class ArtifactStore:
    """SQLite-backed store for conversation-scoped code artifacts and version snapshots."""

    def __init__(self, db: Database):
        self.db = db

    def initialize(self) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS artifacts (
                        id TEXT PRIMARY KEY,
                        conversation_id TEXT NOT NULL
                            REFERENCES text_conversations(id) ON DELETE CASCADE,
                        filename TEXT NOT NULL,
                        language TEXT NOT NULL,
                        content TEXT NOT NULL,
                        version INTEGER NOT NULL DEFAULT 1,
                        line_count INTEGER NOT NULL DEFAULT 0,
                        added_lines INTEGER NOT NULL DEFAULT 0,
                        removed_lines INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        UNIQUE(conversation_id, filename)
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS artifact_versions (
                        artifact_id TEXT NOT NULL
                            REFERENCES artifacts(id) ON DELETE CASCADE,
                        version INTEGER NOT NULL,
                        content TEXT NOT NULL,
                        line_count INTEGER NOT NULL DEFAULT 0,
                        added_lines INTEGER NOT NULL DEFAULT 0,
                        removed_lines INTEGER NOT NULL DEFAULT 0,
                        summary TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        PRIMARY KEY(artifact_id, version)
                    )
                    """
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_artifacts_conversation "
                    "ON artifacts(conversation_id, updated_at DESC)"
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    @staticmethod
    def _row_to_summary(row, *, include_content: bool = False) -> ArtifactSummary:
        content = row["content"]
        return ArtifactSummary(
            id=row["id"],
            conversation_id=row["conversation_id"],
            filename=row["filename"],
            language=row["language"],
            version=row["version"],
            line_count=row["line_count"],
            added_lines=row["added_lines"],
            removed_lines=row["removed_lines"],
            outline=build_outline(content),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            content=content if include_content else None,
        )

    def _fetch_row(self, connection, conversation_id: str, identifier: str):
        row = connection.execute(
            "SELECT * FROM artifacts WHERE conversation_id=? AND id=?",
            (conversation_id, identifier),
        ).fetchone()
        if row is not None:
            return row
        return connection.execute(
            "SELECT * FROM artifacts WHERE conversation_id=? AND filename=?",
            (conversation_id, identifier),
        ).fetchone()

    def _fetch_versions(self, connection, artifact_id: str) -> list[ArtifactVersionRecord]:
        rows = connection.execute(
            "SELECT version, content, line_count, added_lines, removed_lines, summary, created_at "
            "FROM artifact_versions WHERE artifact_id=? ORDER BY version ASC",
            (artifact_id,),
        ).fetchall()
        return [
            ArtifactVersionRecord(
                version=r["version"],
                content=r["content"],
                line_count=r["line_count"],
                added_lines=r["added_lines"],
                removed_lines=r["removed_lines"],
                summary=r["summary"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def list(self, conversation_id: str, *, include_content: bool = False) -> list[ArtifactSummary]:
        with self.db.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM artifacts WHERE conversation_id=? ORDER BY updated_at DESC, id ASC",
                (conversation_id,),
            ).fetchall()
        return [self._row_to_summary(row, include_content=include_content) for row in rows]

    def archive(
        self, conversation_id: str, *, boundary=None, messages=()
    ) -> list[ArchivedArtifact]:
        referenced = {}
        for msg in messages:
            for marker in _ARTIFACT_MARKER_RE.finditer(msg.content):
                key = marker["id"]
                referenced[key] = max(referenced.get(key, 0), int(marker["version"]))
        result = []
        with self.db.connect() as connection:
            # Text-only installations can predate the optional artifact tables.
            if not connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='artifacts'"
            ).fetchone():
                return []
            connection.execute("BEGIN")
            for row in connection.execute(
                "SELECT id, filename, language FROM artifacts WHERE conversation_id=? ORDER BY id",
                (conversation_id,),
            ):
                versions = self._fetch_versions(connection, row["id"])
                if boundary:
                    # An assistant message can be created before its final artifact is saved.
                    versions = [
                        v
                        for v in versions
                        if v.version <= referenced.get(row["id"], 0)
                        or datetime.fromisoformat(v.created_at) <= boundary
                    ]
                if versions:
                    result.append(ArchivedArtifact(**dict(row), versions=versions))
        return result

    @staticmethod
    def restore(connection, conversation_id, artifacts):
        identifiers = {}
        for item in artifacts:
            new_id = f"art_{uuid.uuid4().hex[:12]}"
            identifiers[item.id] = new_id
            head = item.versions[-1]
            connection.execute(
                "INSERT INTO artifacts(id,conversation_id,filename,language,content,version,"
                "line_count,added_lines,removed_lines,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    new_id,
                    conversation_id,
                    item.filename,
                    item.language,
                    head.content,
                    head.version,
                    count_lines(head.content),
                    head.added_lines,
                    head.removed_lines,
                    item.versions[0].created_at,
                    head.created_at,
                ),
            )
            connection.executemany(
                "INSERT INTO artifact_versions(artifact_id,version,content,line_count,"
                "added_lines,removed_lines,summary,created_at) VALUES(?,?,?,?,?,?,?,?)",
                [
                    (
                        new_id,
                        v.version,
                        v.content,
                        count_lines(v.content),
                        v.added_lines,
                        v.removed_lines,
                        v.summary,
                        v.created_at,
                    )
                    for v in item.versions
                ],
            )
        return identifiers

    def get(self, conversation_id: str, identifier: str) -> ArtifactDetail:
        with self.db.connect() as connection:
            row = self._fetch_row(connection, conversation_id, identifier)
            if row is None:
                raise TextError(
                    "artifact_not_found", 404, detail=f"Artifact not found: {identifier}"
                )
            versions = self._fetch_versions(connection, row["id"])
        summary = self._row_to_summary(row, include_content=True)
        return ArtifactDetail(
            **summary.model_dump(exclude={"content"}),
            content=row["content"],
            versions=versions,
        )

    def read_lines(
        self,
        conversation_id: str,
        identifier: str,
        *,
        start_line: int = 1,
        end_line: int = 120,
    ) -> dict:
        detail = self.get(conversation_id, identifier)
        lines = detail.content.splitlines()
        total = len(lines)
        start = max(1, int(start_line))
        end = min(total, max(start, int(end_line))) if total > 0 else 0
        numbered = [f"{ln}: {lines[ln - 1]}" for ln in range(start, end + 1)] if total > 0 else []
        return {
            "id": detail.id,
            "filename": detail.filename,
            "language": detail.language,
            "version": detail.version,
            "total_lines": total,
            "start_line": start if total > 0 else 0,
            "end_line": end,
            "truncated": end < total,
            "content": "\n".join(numbered),
        }

    def create_or_update(
        self,
        conversation_id: str,
        filename: str,
        content: str,
        *,
        language: str | None = None,
        summary: str | None = None,
    ) -> ArtifactDetail:
        clean_name = sanitize_artifact_filename(filename)
        norm_content = content.replace("\r\n", "\n")
        if len(norm_content) > MAX_ARTIFACT_CONTENT_CHARS:
            raise TextError(
                "artifact_too_large",
                422,
                detail=f"Artifact content exceeds {MAX_ARTIFACT_CONTENT_CHARS} characters.",
            )
        lang = infer_language(clean_name, language)
        now = _now_iso()
        n_lines = count_lines(norm_content)
        note = (summary or "").strip()[:256]

        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                existing = connection.execute(
                    "SELECT * FROM artifacts WHERE conversation_id=? AND filename=?",
                    (conversation_id, clean_name),
                ).fetchone()
                if existing is None:
                    count_row = connection.execute(
                        "SELECT COUNT(*) FROM artifacts WHERE conversation_id=?",
                        (conversation_id,),
                    ).fetchone()
                    if count_row[0] >= MAX_ARTIFACTS_PER_CONVERSATION:
                        raise TextError(
                            "artifact_limit_reached",
                            422,
                            detail=f"Maximum {MAX_ARTIFACTS_PER_CONVERSATION} artifacts per chat.",
                        )
                    artifact_id = f"art_{uuid.uuid4().hex[:12]}"
                    version = 1
                    added, removed = n_lines, 0
                    connection.execute(
                        """
                        INSERT INTO artifacts(
                            id, conversation_id, filename, language, content,
                            version, line_count, added_lines, removed_lines,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            artifact_id,
                            conversation_id,
                            clean_name,
                            lang,
                            norm_content,
                            version,
                            n_lines,
                            added,
                            removed,
                            now,
                            now,
                        ),
                    )
                else:
                    artifact_id = existing["id"]
                    version = int(existing["version"]) + 1
                    added, removed = compute_line_delta(existing["content"], norm_content)
                    effective_lang = infer_language(clean_name, language or existing["language"])
                    connection.execute(
                        """
                        UPDATE artifacts
                        SET language=?, content=?, version=?, line_count=?,
                            added_lines=?, removed_lines=?, updated_at=?
                        WHERE id=?
                        """,
                        (
                            effective_lang,
                            norm_content,
                            version,
                            n_lines,
                            added,
                            removed,
                            now,
                            artifact_id,
                        ),
                    )
                connection.execute(
                    """
                    INSERT INTO artifact_versions(
                        artifact_id, version, content, line_count,
                        added_lines, removed_lines, summary, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        artifact_id,
                        version,
                        norm_content,
                        n_lines,
                        added,
                        removed,
                        note or ("Initial version" if version == 1 else "Updated content"),
                        now,
                    ),
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        return self.get(conversation_id, artifact_id)

    def patch(
        self, conversation_id: str, identifier: str, request: ArtifactPatchRequest
    ) -> ArtifactDetail:
        if request.edits is None and request.unified_diff is None and request.content is None:
            raise TextError(
                "artifact_patch_failed",
                422,
                detail="Provide edits, unified_diff, or content to patch an artifact.",
            )
        now = _now_iso()
        note = (request.summary or "").strip()[:256]
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self._fetch_row(connection, conversation_id, identifier)
                if existing is None:
                    raise TextError(
                        "artifact_not_found", 404, detail=f"Artifact not found: {identifier}"
                    )
                old_content = existing["content"]
                new_content = old_content
                if request.content is not None:
                    new_content = request.content.replace("\r\n", "\n")
                if request.edits is not None:
                    new_content = apply_search_replace_edits(new_content, request.edits)
                if request.unified_diff is not None:
                    new_content = apply_unified_diff(new_content, request.unified_diff)
                if len(new_content) > MAX_ARTIFACT_CONTENT_CHARS:
                    raise TextError(
                        "artifact_too_large",
                        422,
                        detail=f"Artifact content exceeds {MAX_ARTIFACT_CONTENT_CHARS} characters.",
                    )
                artifact_id = existing["id"]
                version = int(existing["version"]) + 1
                n_lines = count_lines(new_content)
                added, removed = compute_line_delta(old_content, new_content)
                lang = infer_language(
                    existing["filename"], request.language or existing["language"]
                )
                connection.execute(
                    """
                    UPDATE artifacts
                    SET language=?, content=?, version=?, line_count=?,
                        added_lines=?, removed_lines=?, updated_at=?
                    WHERE id=?
                    """,
                    (lang, new_content, version, n_lines, added, removed, now, artifact_id),
                )
                connection.execute(
                    """
                    INSERT INTO artifact_versions(
                        artifact_id, version, content, line_count,
                        added_lines, removed_lines, summary, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        artifact_id,
                        version,
                        new_content,
                        n_lines,
                        added,
                        removed,
                        note or f"Patched (+{added} / -{removed} lines)",
                        now,
                    ),
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        return self.get(conversation_id, artifact_id)

    def delete(self, conversation_id: str, identifier: str) -> None:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self._fetch_row(connection, conversation_id, identifier)
                if existing is None:
                    raise TextError(
                        "artifact_not_found", 404, detail=f"Artifact not found: {identifier}"
                    )
                connection.execute("DELETE FROM artifacts WHERE id=?", (existing["id"],))
                connection.commit()
            except BaseException:
                connection.rollback()
                raise


def _parse_tag_attrs(raw_attrs: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for match in _ATTR_RE.finditer(raw_attrs or ""):
        key = match.group(1).lower()
        val = match.group(2) if match.group(2) is not None else match.group(3)
        attrs[key] = val.strip()
    return attrs


def _strip_single_outer_newline(text: str) -> str:
    if text.startswith("\r\n"):
        text = text[2:]
    elif text.startswith("\n"):
        text = text[1:]
    if text.endswith("\r\n"):
        text = text[:-2]
    elif text.endswith("\n"):
        text = text[:-1]
    return text


def _resolve_type_and_language(attrs: dict[str, str]) -> tuple[str | None, str | None]:
    """Map ``language`` / ``lang`` / MIME ``type`` attributes to ``(language, extension)``."""
    raw_type = (attrs.get("type") or "").strip().lower()
    raw_lang = (attrs.get("language") or attrs.get("lang") or "").strip().lower()
    if raw_type in _MIME_TO_LANG_EXT:
        lang, ext = _MIME_TO_LANG_EXT[raw_type]
        if raw_lang and raw_lang in _LANG_TO_EXT:
            return raw_lang, _LANG_TO_EXT[raw_lang]
        return lang, ext
    if raw_lang:
        clean_lang = re.sub(r"[^a-z0-9_+#.-]", "", raw_lang)[:64]
        return clean_lang or None, _LANG_TO_EXT.get(clean_lang)
    if "/" in raw_type:
        subtype = raw_type.split("/", 1)[1].removeprefix("x-").split("+", 1)[0]
        if subtype in _LANG_TO_EXT:
            return subtype, _LANG_TO_EXT[subtype]
        if subtype:
            return subtype[:64], None
    return None, None


def _normalize_artifact_stem(name: str) -> str:
    """Normalize an artifact filename or identifier to a base stem for v2 matching."""
    base = Path(name.replace("\\", "/")).name
    stem = Path(base).stem if "." in base else base
    stem = stem.strip().lower()
    stem = _VERSION_SUFFIX_RE.sub("", stem)
    stem = re.sub(r"[^a-z0-9]+", "-", stem).strip("-")
    return stem


def _derive_alias_filename(attrs: dict[str, str], default_ext: str | None) -> str:
    """Derive a clean filename from ``filename``, ``identifier``, or ``title`` attributes."""
    raw = (
        attrs.get("filename")
        or attrs.get("name")
        or attrs.get("path")
        or attrs.get("identifier")
        or attrs.get("id")
        or attrs.get("title")
        or ""
    ).strip()
    if not raw:
        return f"artifact{default_ext or '.txt'}"
    # Slugify human-readable titles containing spaces or disallowed chars.
    if "/" not in raw and re.search(r"[\s<>:\"|?*]", raw):
        raw = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw).strip("-._").lower() or "artifact"
    if "." not in Path(raw.replace("\\", "/")).name and default_ext:
        raw = f"{raw}{default_ext}"
    return raw


def _match_existing_artifact_filename(
    existing: list[ArtifactSummary],
    candidate_filename: str,
    language: str | None,
) -> str:
    """Reuse an existing conversation artifact's filename when exact or normalized stem matches."""
    if not existing:
        return candidate_filename
    for art in existing:
        if art.filename == candidate_filename:
            return art.filename
    cand_stem = _normalize_artifact_stem(candidate_filename)
    if not cand_stem:
        return candidate_filename
    cand_lang = infer_language(candidate_filename, language)
    for art in existing:
        if _normalize_artifact_stem(art.filename) == cand_stem and (
            art.language == cand_lang
            or Path(art.filename).suffix == Path(candidate_filename).suffix
        ):
            return art.filename
    return candidate_filename


def _extract_fence_filename_and_lang(
    info: str, body: str, preceding_text: str
) -> tuple[str | None, str | None]:
    """Infer an explicit filename and canonical language for a Markdown code fence."""
    raw_info = (info or "").strip()
    lang: str | None = None
    explicit_file: str | None = None

    if raw_info:
        # Handle ```python:app.py or ```html title="index.html" or ```python app.py
        attr_map = _parse_tag_attrs(raw_info)
        for key in ("filename", "file", "path", "title", "name"):
            cand = attr_map.get(key)
            if cand and "." in Path(cand.replace("\\", "/")).name:
                explicit_file = cand
                break
        first_tok = raw_info.split()[0]
        if ":" in first_tok:
            left, right = first_tok.split(":", 1)
            if left:
                lang = _FENCE_LANG_ALIASES.get(left.lower(), left.lower())
            if right and "." in Path(right.replace("\\", "/")).name and not explicit_file:
                explicit_file = right
        else:
            tok_low = first_tok.lower()
            if "." in first_tok and Path(first_tok).suffix.lower() in _EXT_TO_LANG:
                explicit_file = explicit_file or first_tok
            else:
                lang = _FENCE_LANG_ALIASES.get(tok_low, tok_low)
        if not explicit_file:
            for token in raw_info.split()[1:]:
                cleaned = token.strip("`\"'(),;:")
                if "." in cleaned and Path(cleaned).suffix.lower() in _EXT_TO_LANG:
                    explicit_file = cleaned
                    break

    if not explicit_file and body:
        first_line = body.splitlines()[0] if body.splitlines() else ""
        cm = _FIRST_LINE_COMMENT_FILE_RE.match(first_line)
        if cm:
            explicit_file = cm.group(1)

    if not explicit_file and preceding_text:
        tail_lines = [ln.strip() for ln in preceding_text.splitlines() if ln.strip()][-2:]
        for line in reversed(tail_lines):
            if len(line) > 220:
                continue
            fm = _PRECEDING_FILENAME_RE.search(line)
            if fm:
                explicit_file = fm.group(1)
                break

    if explicit_file and not lang:
        lang = _EXT_TO_LANG.get(Path(explicit_file).suffix.lower())
    if not lang:
        low_body = body.lstrip().lower()
        if low_body.startswith(("<!doctype html", "<html")):
            lang = "html"
        elif low_body.startswith("<svg"):
            lang = "svg"
    return explicit_file, lang


def _capture_fenced_code_artifacts(
    store: ArtifactStore, conversation_id: str, assistant_text: str
) -> list[ArtifactDirectiveOutcome]:
    """Auto-capture substantial fenced code blocks/plans into ArtifactStore non-destructively."""
    outcomes: list[ArtifactDirectiveOutcome] = []
    used_names: set[str] = set()
    existing = store.list(conversation_id)
    for idx, match in enumerate(_FENCED_CODE_RE.finditer(assistant_text), start=1):
        body = _strip_single_outer_newline(match.group("body"))
        if not body.strip():
            continue
        lines = body.splitlines()
        preceding = assistant_text[max(0, match.start() - 260) : match.start()]
        explicit_file, lang = _extract_fence_filename_and_lang(match.group("info"), body, preceding)
        low_body = body.lstrip().lower()
        is_web_doc = lang in {"html", "svg"} or low_body.startswith(
            ("<!doctype html", "<html", "<svg")
        )
        if explicit_file:
            qualifies = len(lines) >= 3
        elif is_web_doc:
            qualifies = len(lines) >= 5
        else:
            qualifies = bool(lang in _AUTO_CAPTURE_LANGS and len(lines) >= 12)
        if not qualifies:
            continue

        ext = _LANG_TO_EXT.get(lang or "", ".txt")
        if explicit_file:
            candidate = explicit_file
        elif lang == "html":
            candidate = "index.html"
        elif lang == "svg":
            candidate = "graphic.svg"
        elif lang == "markdown":
            candidate = "plan.md"
        else:
            candidate = f"code_{idx}{ext}"

        candidate = _match_existing_artifact_filename(existing, candidate, lang)
        try:
            safe_name = sanitize_artifact_filename(candidate)
        except TextError:
            safe_name = f"artifact_{idx}{ext}"
        if safe_name in used_names:
            stem = Path(safe_name).stem
            suffix = Path(safe_name).suffix or ext
            safe_name = f"{stem}_{idx}{suffix}"
        used_names.add(safe_name)

        try:
            detail = store.create_or_update(conversation_id, safe_name, body, language=lang)
            art_summary = ArtifactSummary(**detail.model_dump(exclude={"versions", "content"}))
            outcomes.append(
                ArtifactDirectiveOutcome(
                    action="created" if detail.version == 1 else "patched",
                    artifact=art_summary,
                    target=detail.filename,
                )
            )
            existing = [a for a in existing if a.id != art_summary.id] + [art_summary]
        except TextError:
            continue
    return outcomes


def process_artifact_directives(
    store: ArtifactStore,
    conversation_id: str,
    assistant_text: str,
    *,
    auto_capture_fences: bool = False,
) -> tuple[str, list[ArtifactDirectiveOutcome]]:
    """Parse and apply ``<artifact_create>``, ``<artifact_patch>``, and ``<artifact>`` tags.

    Replaces applied blocks with compact inline artifact markers so chat history stays readable
    and compact while storing full versioned code in SQLite. When ``auto_capture_fences=True``
    and no explicit XML artifact directives were emitted, substantial fenced code blocks/plans
    are also indexed non-destructively in ``ArtifactStore`` so they appear in the Artifacts drawer.
    """
    low = assistant_text.lower()
    if "<artifact_create" not in low and "<artifact_patch" not in low and "<artifact" not in low:
        if auto_capture_fences and "```" in assistant_text:
            captured = _capture_fenced_code_artifacts(store, conversation_id, assistant_text)
            return assistant_text, captured
        return assistant_text, []

    outcomes: list[ArtifactDirectiveOutcome] = []

    def _apply_create(
        filename: str,
        body: str,
        *,
        language: str | None = None,
        summary: str | None = None,
        reuse_stem: bool = False,
    ) -> str:
        target_name = filename
        if reuse_stem and target_name:
            target_name = _match_existing_artifact_filename(
                store.list(conversation_id), target_name, language
            )
        try:
            detail = store.create_or_update(
                conversation_id, target_name, body, language=language, summary=summary
            )
            art_summary = ArtifactSummary(**detail.model_dump(exclude={"versions", "content"}))
            outcomes.append(
                ArtifactDirectiveOutcome(
                    action="created" if detail.version == 1 else "patched",
                    artifact=art_summary,
                    target=detail.filename,
                )
            )
            return format_artifact_marker(art_summary)
        except TextError as exc:
            outcomes.append(
                ArtifactDirectiveOutcome(
                    action="failed",
                    target=target_name or "unknown",
                    error=exc.detail or exc.code,
                )
            )
            return (
                f"[Artifact creation failed for {target_name or 'unknown'}: "
                f"{exc.detail or exc.code}]"
            )

    def _handle_create(match: re.Match) -> str:
        attrs = _parse_tag_attrs(match.group("attrs"))
        language, default_ext = _resolve_type_and_language(attrs)
        filename = (
            attrs.get("filename")
            or attrs.get("name")
            or attrs.get("path")
            or attrs.get("identifier")
            or ""
        )
        if filename and "." not in Path(filename.replace("\\", "/")).name and default_ext:
            filename = f"{filename}{default_ext}"
        summary = attrs.get("summary") or attrs.get("title")
        body = _strip_single_outer_newline(match.group("body"))
        return _apply_create(filename, body, language=language, summary=summary, reuse_stem=True)

    def _handle_patch(match: re.Match) -> str:
        attrs = _parse_tag_attrs(match.group("attrs"))
        target = (
            attrs.get("id")
            or attrs.get("filename")
            or attrs.get("identifier")
            or attrs.get("name")
            or ""
        )
        summary = attrs.get("summary") or attrs.get("title")
        body = _strip_single_outer_newline(match.group("body"))
        try:
            search_blocks = [
                ArtifactEdit(search=m.group("search"), replace=m.group("replace"))
                for m in _SEARCH_BLOCK_RE.finditer(body)
            ]
            if search_blocks:
                req = ArtifactPatchRequest(edits=search_blocks, summary=summary)
            elif _HUNK_HEADER_RE.search(body):
                req = ArtifactPatchRequest(unified_diff=body, summary=summary)
            else:
                raise TextError(
                    "artifact_patch_failed",
                    422,
                    detail="No <<<SEARCH ... === ... >>> blocks or unified diff hunks found.",
                )
            detail = store.patch(conversation_id, target, req)
            art_summary = ArtifactSummary(**detail.model_dump(exclude={"versions", "content"}))
            outcomes.append(
                ArtifactDirectiveOutcome(action="patched", artifact=art_summary, target=detail.id)
            )
            return format_artifact_marker(art_summary)
        except TextError as exc:
            outcomes.append(
                ArtifactDirectiveOutcome(
                    action="failed",
                    target=target or "unknown",
                    error=exc.detail or exc.code,
                )
            )
            return f"[Artifact patch failed for {target or 'unknown'}: {exc.detail or exc.code}]"

    def _handle_alias(match: re.Match) -> str:
        attrs = _parse_tag_attrs(match.group("attrs"))
        language, default_ext = _resolve_type_and_language(attrs)
        filename = _derive_alias_filename(attrs, default_ext)
        summary = attrs.get("summary") or attrs.get("title")
        body = _strip_single_outer_newline(match.group("body"))
        # Support Claude-style <artifact> containing <<<SEARCH ... === ... >>> patch blocks too.
        if _SEARCH_BLOCK_RE.search(body):
            existing = store.list(conversation_id)
            resolved = _match_existing_artifact_filename(existing, filename, language)
            try:
                search_blocks = [
                    ArtifactEdit(search=m.group("search"), replace=m.group("replace"))
                    for m in _SEARCH_BLOCK_RE.finditer(body)
                ]
                detail = store.patch(
                    conversation_id,
                    resolved,
                    ArtifactPatchRequest(edits=search_blocks, summary=summary),
                )
                art_summary = ArtifactSummary(**detail.model_dump(exclude={"versions", "content"}))
                outcomes.append(
                    ArtifactDirectiveOutcome(
                        action="patched", artifact=art_summary, target=detail.id
                    )
                )
                return format_artifact_marker(art_summary)
            except TextError:
                pass
        return _apply_create(filename, body, language=language, summary=summary, reuse_stem=True)

    rewritten = _CREATE_TAG_RE.sub(_handle_create, assistant_text)
    rewritten = _PATCH_TAG_RE.sub(_handle_patch, rewritten)
    rewritten = _ALIAS_ARTIFACT_TAG_RE.sub(_handle_alias, rewritten)
    return rewritten, outcomes


def build_artifacts_system_prompt(
    artifacts,
    *,
    mode: str = "chat",
    referenced_details: list | None = None,
) -> str:
    """Build a compact Active Artifacts Index + strict patch-first editing instructions."""
    lines: list[str] = []
    if artifacts:
        lines.append("## Active Code Artifacts in this conversation")
        for art in artifacts:
            outline_part = f" | outline: {art.outline}" if getattr(art, "outline", "") else ""
            lines.append(
                f"- id={art.id} | filename={art.filename} | lang={art.language} "
                f"| v{art.version} | {art.line_count} lines{outline_part}"
            )
    if referenced_details:
        lines.append("")
        lines.append("## Referenced Artifact Contents (requested via @artifact:)")
        for det in referenced_details:
            numbered = "\n".join(
                f"{idx}: {ln}" for idx, ln in enumerate(det.content.splitlines(), start=1)
            )
            if len(numbered) > 24_000:
                numbered = (
                    numbered[:24_000]
                    + f"\n... (truncated at 24000 chars; total {det.line_count} lines)"
                )
            lines.append(
                f"### {det.filename} (id={det.id}, v{det.version}, {det.line_count} lines)"
            )
            lines.append(f"```{det.language}\n{numbered}\n```")

    if mode == "agent":
        if artifacts or referenced_details:
            lines.append("")
        if artifacts:
            lines.append(
                "STRICT ARTIFACT EDITING RULES:\n"
                "- DO NOT output a full `<artifact>`, `<artifact_create>`, or `create_artifact` "
                "rewrite for an already existing artifact unless the user explicitly asks to "
                "rewrite the entire file from scratch.\n"
                "- ALWAYS inspect existing artifacts with `read_artifact_lines` and apply "
                "targeted edits using `patch_artifact(artifact_id, edits=[{search, replace}])`, "
                "including only the specific functions/sections being modified plus 2-3 lines of "
                "surrounding context.\n"
                "- When creating multi-file projects, split cleanly into modular artifacts "
                "(e.g., `index.html`, `physics.js`, `render.js`, `audio.js`) instead of one "
                "giant monolithic file."
            )
        else:
            lines.append(
                "Artifact tools available: `create_artifact(filename, content, language?)`, "
                "`read_artifact_lines(artifact_id, start_line, end_line)`, and "
                "`patch_artifact(artifact_id, edits=[{search, replace}])`. "
                "Use `edit_file` / `write_text` when editing real files inside granted folders "
                "on disk. Use `create_artifact` / `patch_artifact` for standalone generated code, "
                "HTML apps, scripts, or plans not tied to a local disk file."
            )
    elif artifacts or referenced_details:
        lines.append("")
        lines.append(
            "STRICT ARTIFACT EDITING RULES:\n"
            "- DO NOT output a full `<artifact>` or `<artifact_create>` rewrite for an already "
            "existing file unless the user explicitly asks to rewrite the entire file from "
            "scratch.\n"
            '- ALWAYS update existing artifacts using `<artifact_patch id="...">` with targeted '
            "`<<<SEARCH ... === ... >>>` blocks containing ONLY the specific functions/sections "
            "being modified plus 2-3 lines of surrounding context:\n"
            '<artifact_patch id="art_id">\n'
            "<<<SEARCH\nexact old lines (with 2-3 lines context)\n===\nnew lines\n>>>\n"
            "</artifact_patch>\n"
            '- Only use `<artifact_create filename="name.ext" language="lang">'
            "...</artifact_create>` for genuinely new files. For multi-file projects, split "
            "cleanly into modular artifacts (e.g., `index.html`, `physics.js`, `render.js`, "
            "`audio.js`) rather than one giant monolithic file."
        )
    else:
        lines.append(
            "Code Artifacts: when generating complete standalone files, HTML apps, scripts, or "
            "structured plans, you may wrap each file in "
            '`<artifact_create filename="name.ext" language="lang">...</artifact_create>` so it '
            "appears in the user's Artifacts panel with version history."
        )
    return "\n".join(lines).strip()
