"""Descriptor-scoped filesystem capabilities and bounded, non-evaluating arithmetic."""

import ast
import ctypes
import difflib
import errno
import hashlib
import math
import operator
import os
import stat
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import Field

from omnicore.agents.web import FetchArgs, FetchUrlArgs, SearchArgs
from omnicore.schemas import WireModel
from omnicore.text.types import TextError

LIMIT = 65536
EDIT_LIMIT = 512 * 1024


class FileArgs(WireModel):
    grant_id: str = Field(min_length=1, max_length=64)
    path: str = Field(default=".", min_length=1, max_length=2048)


class FindArgs(FileArgs):
    query: str = Field(min_length=1, max_length=128)


class WriteArgs(FileArgs):
    mode: Literal["create", "edit", "overwrite"] = "overwrite"
    content: str = Field(max_length=LIMIT)


class EditFileArgs(FileArgs):
    edits: list[dict[str, str]] | None = Field(default=None, max_length=64)
    search: str | None = Field(default=None, max_length=EDIT_LIMIT)
    replace: str | None = Field(default=None, max_length=EDIT_LIMIT)
    unified_diff: str | None = Field(default=None, max_length=EDIT_LIMIT)


class CalculateArgs(WireModel):
    expression: str = Field(min_length=1, max_length=256)


class CreateArtifactArgs(WireModel):
    filename: str = Field(min_length=1, max_length=200)
    content: str = Field(max_length=500_000)
    language: str | None = Field(default=None, max_length=64)
    summary: str | None = Field(default=None, max_length=256)


class ReadArtifactLinesArgs(WireModel):
    artifact_id: str = Field(min_length=1, max_length=200)
    start_line: int = Field(default=1, ge=1, le=500_000)
    end_line: int = Field(default=120, ge=1, le=500_000)


class PatchArtifactArgs(WireModel):
    artifact_id: str = Field(min_length=1, max_length=200)
    edits: list[dict[str, str]] | None = Field(default=None, max_length=64)
    unified_diff: str | None = Field(default=None, max_length=500_000)
    content: str | None = Field(default=None, max_length=500_000)
    summary: str | None = Field(default=None, max_length=256)


TOOLS = {
    "list_files": (FileArgs, "List up to 200 entries in a granted directory."),
    "read_text": (FileArgs, "Read a UTF-8 regular file, at most 64 KiB."),
    "find_files": (FindArgs, "Search filenames below a granted directory, bounded traversal."),
    "search_text": (
        FindArgs,
        "Search UTF-8 file contents below a granted directory; returns matching lines.",
    ),
    "file_info": (
        FileArgs,
        "Get name, extension, size and modification time without file contents.",
    ),
    "write_text": (
        WriteArgs,
        "Create or overwrite a UTF-8 file inside a granted directory "
        "(args: grant_id, path, content, mode='overwrite'|'create'|'edit').",
    ),
    "edit_file": (
        EditFileArgs,
        "Apply targeted in-place edits directly to an existing UTF-8 file inside a granted "
        "directory without rewriting the whole file "
        "(args: grant_id, path, edits=[{search, replace}] OR search+replace OR unified_diff).",
    ),
    "calculate": (
        CalculateArgs,
        "Basic arithmetic: + - * / // % ** and parentheses; no code execution.",
    ),
    "web_search": (
        SearchArgs,
        "Search the public web (only when the user enabled internet access); returns links.",
    ),
    "fetch_url": (
        FetchUrlArgs,
        "Fetch and extract readable text from a public http(s) URL (max_chars default 12000).",
    ),
    "web_fetch": (
        FetchArgs,
        "Read text of a public http(s) page in 3500-character chunks; use next_start to continue.",
    ),
    "create_artifact": (
        CreateArtifactArgs,
        "Create a NEW named conversation code artifact (args: filename, content, language?). "
        "Split multi-file projects into modular files (e.g. index.html, physics.js, render.js). "
        "Do NOT use this to rewrite an already existing artifact unless asked to rewrite from "
        "scratch; use read_artifact_lines + patch_artifact instead.",
    ),
    "read_artifact_lines": (
        ReadArtifactLinesArgs,
        "Read numbered line slices from an existing code artifact before patching "
        "(args: artifact_id, start_line=1, end_line=120).",
    ),
    "patch_artifact": (
        PatchArtifactArgs,
        "ALWAYS use this to edit an existing code artifact via targeted search/replace blocks "
        "(only the modified functions/sections + 2-3 lines of surrounding context) or unified_diff "
        "(args: artifact_id, edits=[{search, replace}] or unified_diff).",
    ),
}
# Extension point: a tool is (arguments model, description) plus a branch in Agents.execute.
# Tools in a permission group are hidden from the model and rejected unless granted.
PERMISSIONS = {"web_search": "web_access", "fetch_url": "web_access", "web_fetch": "web_access"}


def allowed(name, settings):
    permission = PERMISSIONS.get(name)
    return permission is None or bool(getattr(settings, permission, False))


def schemas(settings=None):
    items = []
    for name, (model, description) in TOOLS.items():
        if not allowed(name, settings):
            continue
        params = model.model_json_schema()
        if name in {"read_text", "file_info", "edit_file"}:
            req = list(params.get("required", []))
            if "path" not in req:
                req.append("path")
            params["required"] = req
        items.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": params,
                },
            }
        )
    return items


def calculate(expression):
    binary = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod,
        ast.Pow: operator.pow,
    }
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError as exc:
        raise TextError("agent_invalid_calculation", 422) from exc
    if len(list(ast.walk(tree))) > 64:
        raise TextError("agent_calculation_limit", 422)

    def number(node):
        if isinstance(node, ast.Constant) and type(node.value) in {int, float}:
            value = node.value
        elif isinstance(node, ast.UnaryOp) and type(node.op) in {ast.UAdd, ast.USub}:
            value = number(node.operand) * (-1 if isinstance(node.op, ast.USub) else 1)
        elif isinstance(node, ast.BinOp) and type(node.op) in binary:
            left, right = number(node.left), number(node.right)
            if isinstance(node.op, ast.Pow) and (abs(right) > 12 or abs(left) > 10**12):
                raise TextError("agent_calculation_limit", 422)
            value = binary[type(node.op)](left, right)
        else:
            raise TextError("agent_invalid_calculation", 422)
        if type(value) not in {int, float} or not math.isfinite(value) or abs(value) > 10**100:
            raise TextError("agent_calculation_limit", 422)
        return value

    return {"value": number(tree.body)}


@dataclass
class Grant:
    id: str
    conversation_id: str
    path: str
    fd: int
    sensitive: bool = False
    allow_write: bool = True
    subfolders: bool = True
    persistent: bool = False
    active: bool = True
    lock: threading.RLock = field(default_factory=threading.RLock)


FORBIDDEN_SYSTEM_ROOTS = frozenset(
    {"etc", "usr", "bin", "sbin", "lib", "lib64", "boot", "dev", "proc", "sys", "root"}
)


class FileTools:
    def __init__(self):
        self.grants = {}
        self.write_lock = threading.RLock()

    @staticmethod
    def _is_forbidden_system_path(target: Path) -> bool:
        if str(target) == "/":
            return True
        return len(target.parts) >= 2 and target.parts[1] in FORBIDDEN_SYSTEM_ROOTS

    def grant(
        self,
        conversation_id,
        path,
        sensitive=False,
        *,
        allow_write=True,
        subfolders=True,
        persistent=False,
        grant_id=None,
        create_if_missing=False,
    ):
        if not os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
            raise TextError("agent_filesystem_unsupported", 422)
        raw_str = str(path).strip()
        if not raw_str or "\x00" in raw_str:
            raise TextError(
                "agent_permission_denied", 403, detail="Invalid or empty directory path."
            )
        raw = Path(raw_str).expanduser()
        if not raw.is_absolute():
            raise TextError(
                "agent_permission_denied",
                403,
                detail=f"Directory path must be absolute: {raw_str}",
            )
        candidate = raw.resolve(strict=False)
        if self._is_forbidden_system_path(candidate):
            raise TextError(
                "agent_permission_denied",
                403,
                detail=f"System directory is forbidden: {candidate}",
            )
        if not sensitive and any(part.startswith(".") for part in candidate.parts):
            raise TextError(
                "agent_sensitive_file",
                403,
                detail=f"Hidden or sensitive path requires explicit opt-in: {candidate}",
            )
        if not candidate.exists():
            if not create_if_missing:
                raise TextError(
                    "agent_permission_denied",
                    403,
                    detail=f"Directory does not exist: {candidate}",
                )
            try:
                candidate.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise TextError(
                    "agent_permission_denied",
                    403,
                    detail=f"Could not create directory {candidate}: {exc.strerror or exc}",
                ) from None
        root = candidate.resolve(strict=True)
        if self._is_forbidden_system_path(root):
            raise TextError(
                "agent_permission_denied",
                403,
                detail=f"System directory is forbidden: {root}",
            )
        if not root.is_dir():
            raise TextError(
                "agent_permission_denied",
                403,
                detail=f"Target path is not a directory: {root}",
            )
        if not sensitive and any(part.startswith(".") for part in root.parts):
            raise TextError(
                "agent_sensitive_file",
                403,
                detail=f"Hidden or sensitive path requires explicit opt-in: {root}",
            )
        for existing in list(self.grants.values()):
            if (
                existing.active
                and existing.conversation_id == conversation_id
                and existing.path == str(root)
            ):
                with existing.lock:
                    existing.active = False
                    os.close(existing.fd)
                if grant_id is None:
                    grant_id = existing.id
        if sum(g.active for g in self.grants.values()) >= 32:
            raise TextError("agent_grant_limit", 422)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        grant = Grant(
            grant_id or uuid.uuid4().hex,
            conversation_id,
            str(root),
            fd,
            sensitive,
            bool(allow_write),
            bool(subfolders),
            bool(persistent),
        )
        self.grants[grant.id] = grant
        return self.describe(grant)

    @staticmethod
    def describe(grant):
        return {
            "id": grant.id,
            "path": grant.path,
            "sensitive": grant.sensitive,
            "allow_write": grant.allow_write,
            "subfolders": grant.subfolders,
            "persistent": grant.persistent,
        }

    def revoke(self, grant_id, conversation_id):
        grant = self.get(grant_id, conversation_id)
        with grant.lock:
            grant.active = False
            os.close(grant.fd)

    def get(self, grant_id, conversation_id):
        grant = self.grants.get(grant_id)
        if not grant or not grant.active or grant.conversation_id != conversation_id:
            raise TextError("agent_permission_denied", 403)
        return grant

    @staticmethod
    def check(grant, cancelled):
        if cancelled.is_set() or not grant.active:
            raise TextError("agent_cancelled", 409)

    @staticmethod
    def sensitive(name):
        lower = name.casefold()
        return (
            lower.startswith(".")
            or any(
                word in lower
                for word in (
                    "secret",
                    "credential",
                    "password",
                    "signing",
                    "token",
                    "id_rsa",
                    "id_ed25519",
                )
            )
            or lower.endswith((".pem", ".key", ".p12", ".pfx", ".keystore"))
            or lower in {"shadow", "gshadow"}
        )

    def parts(self, grant, path):
        if "\\" in path or path.startswith("/") or "\x00" in path:
            raise TextError("agent_permission_denied", 403)
        parts = path.split("/")
        if ".." in parts or any(not part for part in parts):
            raise TextError("agent_permission_denied", 403)
        parts = [part for part in parts if part != "."]
        if not grant.subfolders and len(parts) > 1:
            raise TextError("agent_permission_denied", 403)
        if not grant.sensitive and any(self.sensitive(part) for part in parts):
            raise TextError("agent_sensitive_file", 403)
        return parts

    @contextmanager
    def directory(self, grant, parts, cancelled, *, create_missing=False):
        with grant.lock:
            self.check(grant, cancelled)
            fd = os.dup(grant.fd)
        try:
            for part in parts:
                self.check(grant, cancelled)
                try:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                except FileNotFoundError:
                    if not create_missing or not grant.subfolders:
                        raise
                    os.mkdir(part, 0o755, dir_fd=fd)
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def read_at(parent, name, *, max_bytes: int = LIMIT):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > max_bytes:
                raise TextError("agent_file_limit", 422)
            data = bytearray()
            while len(data) <= max_bytes:
                block = os.read(fd, max_bytes + 1 - len(data))
                if not block:
                    break
                data.extend(block)
            after = os.fstat(fd)
            if (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ):
                raise TextError("agent_file_conflict", 409)
            data = bytes(data)
            if len(data) > max_bytes:
                raise TextError("agent_file_limit", 422)
            data.decode("utf-8")
            return data, (info.st_dev, info.st_ino, hashlib.sha256(data).hexdigest())
        finally:
            os.close(fd)

    def read(self, tool, args, conversation_id, cancelled):
        grant = self.get(args.grant_id, conversation_id)
        parts = self.parts(grant, args.path)
        self.check(grant, cancelled)
        if tool in {"read_text", "file_info"}:
            if not parts:
                if tool == "read_text":
                    raise TextError("agent_invalid_path", 422)
                with self.directory(grant, [], cancelled) as folder:
                    return {"name": ".", "type": "directory", "size": os.fstat(folder).st_size}
            with self.directory(grant, parts[:-1], cancelled) as parent:
                info = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    raise TextError("agent_permission_denied", 403)
                if tool == "read_text":
                    result = {"text": self.read_at(parent, parts[-1])[0].decode("utf-8")}
                else:
                    result = {
                        "name": parts[-1],
                        "size": info.st_size,
                        "extension": Path(parts[-1]).suffix,
                        "modified_ns": info.st_mtime_ns,
                    }
        else:
            if not grant.subfolders and parts:
                raise TextError("agent_permission_denied", 403)
            result = {"entries": []}
            queue = [(parts, 0)]
            visited, deadline = 0, time.monotonic() + 2
            while queue and len(result["entries"]) < 200:
                current, depth = queue.pop()
                with (
                    self.directory(grant, current, cancelled) as folder,
                    os.scandir(folder) as entries,
                ):
                    for entry in entries:
                        self.check(grant, cancelled)
                        visited += 1
                        if visited > 4000 or time.monotonic() > deadline:
                            result["limited"] = True
                            return result
                        if not grant.sensitive and self.sensitive(entry.name):
                            continue
                        info = entry.stat(follow_symlinks=False)
                        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                            continue
                        relative = "/".join([*current, entry.name])
                        if tool == "search_text":
                            if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= LIMIT:
                                self.match_lines(folder, entry.name, relative, args.query, result)
                                if len(result["entries"]) >= 50:
                                    result["limited"] = True
                                    return result
                        elif tool == "list_files" or args.query.casefold() in entry.name.casefold():
                            result["entries"].append(
                                {
                                    "path": relative,
                                    "directory": stat.S_ISDIR(info.st_mode),
                                    "size": info.st_size,
                                }
                            )
                            if len(result["entries"]) >= 200:
                                result["limited"] = True
                                break
                        if (
                            grant.subfolders
                            and tool in {"find_files", "search_text"}
                            and stat.S_ISDIR(info.st_mode)
                            and depth < 12
                        ):
                            queue.append(([*current, entry.name], depth + 1))
        self.check(grant, cancelled)
        return result

    def match_lines(self, folder, name, relative, query, result):
        try:
            text = self.read_at(folder, name)[0].decode("utf-8")
        except (OSError, UnicodeDecodeError, TextError):
            return  # Binary, changing or oversized files are skipped, not reported as text.
        needle = query.casefold()
        for number, line in enumerate(text.splitlines(), 1):
            if needle in line.casefold():
                result["entries"].append({"path": relative, "line": number, "text": line[:200]})
                if len(result["entries"]) >= 50:
                    return

    def propose(self, args, conversation_id, cancelled, *, allow_overwrite=False):
        grant = self.get(args.grant_id, conversation_id)
        if not grant.allow_write:
            raise TextError("agent_permission_denied", 403)
        parts = self.parts(grant, args.path)
        if not parts or len(args.content.encode("utf-8")) > LIMIT:
            raise TextError("agent_file_limit", 422)
        with self.directory(
            grant, parts[:-1], cancelled, create_missing=bool(grant.subfolders)
        ) as parent:
            try:
                before, identity = self.read_at(parent, parts[-1])
            except FileNotFoundError:
                before, identity = b"", None
            flexible_overwrite = allow_overwrite or args.mode == "overwrite"
            if not flexible_overwrite and (args.mode == "create") != (identity is None):
                raise TextError("agent_file_conflict", 409)
        return {
            "grant": grant,
            "parts": parts,
            "path": args.path,
            "before": before,
            "identity": identity,
            "content": args.content,
            "max_bytes": LIMIT,
            "diff": "".join(
                difflib.unified_diff(
                    before.decode("utf-8").splitlines(True),
                    args.content.splitlines(True),
                    fromfile=args.path,
                    tofile=args.path,
                )
            ),
        }

    def propose_edit(self, args: EditFileArgs, conversation_id, cancelled):
        from omnicore.text.artifacts import (
            ArtifactEdit,
            apply_search_replace_edits,
            apply_unified_diff,
            compute_line_delta,
        )

        grant = self.get(args.grant_id, conversation_id)
        if not grant.allow_write:
            raise TextError("agent_permission_denied", 403)
        parts = self.parts(grant, args.path)
        if not parts:
            raise TextError("agent_invalid_path", 422)
        with self.directory(grant, parts[:-1], cancelled, create_missing=False) as parent:
            before, identity = self.read_at(parent, parts[-1], max_bytes=EDIT_LIMIT)
        original_text = before.decode("utf-8")

        edit_items: list[ArtifactEdit] = []
        if args.edits:
            for item in args.edits:
                if not isinstance(item, dict):
                    raise TextError(
                        "agent_invalid_arguments",
                        422,
                        detail="Each edit item must be an object with search and replace.",
                    )
                search = item.get("search")
                replace = item.get("replace")
                if not isinstance(search, str) or not search:
                    raise TextError(
                        "agent_invalid_arguments",
                        422,
                        detail="Each edit item requires a non-empty 'search' string.",
                    )
                edit_items.append(
                    ArtifactEdit(search=search, replace="" if replace is None else str(replace))
                )
        elif args.search is not None:
            if not args.search:
                raise TextError(
                    "agent_invalid_arguments",
                    422,
                    detail="'search' must be a non-empty string.",
                )
            edit_items.append(
                ArtifactEdit(
                    search=args.search,
                    replace="" if args.replace is None else args.replace,
                )
            )

        if edit_items:
            updated_text = apply_search_replace_edits(original_text, edit_items)
        elif args.unified_diff is not None:
            updated_text = apply_unified_diff(original_text, args.unified_diff)
        else:
            raise TextError(
                "agent_invalid_arguments",
                422,
                detail="edit_file requires 'edits', 'search'+'replace', or 'unified_diff'.",
            )

        if len(updated_text.encode("utf-8")) > EDIT_LIMIT:
            raise TextError("agent_file_limit", 422)
        added_lines, removed_lines = compute_line_delta(original_text, updated_text)
        return {
            "grant": grant,
            "parts": parts,
            "path": args.path,
            "before": before,
            "identity": identity,
            "content": updated_text,
            "max_bytes": EDIT_LIMIT,
            "added_lines": added_lines,
            "removed_lines": removed_lines,
            "diff": "".join(
                difflib.unified_diff(
                    original_text.splitlines(True),
                    updated_text.splitlines(True),
                    fromfile=args.path,
                    tofile=args.path,
                )
            ),
        }

    @staticmethod
    def exchange(parent, first, second):
        libc = ctypes.CDLL(None, use_errno=True)
        rename = getattr(libc, "renameat2", None)
        if rename is None:
            raise TextError("agent_atomic_edit_unsupported", 422)
        rename.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        rename.restype = ctypes.c_int
        if rename(parent, os.fsencode(first), parent, os.fsencode(second), 2):
            number = ctypes.get_errno()
            raise OSError(number, os.strerror(number))

    def commit(self, proposal, cancelled):
        grant, parts = proposal["grant"], proposal["parts"]
        max_bytes = int(proposal.get("max_bytes") or LIMIT)
        with self.write_lock, grant.lock, self.directory(grant, parts[:-1], cancelled) as parent:
            self.check(grant, cancelled)
            existing_mode: int | None = None
            try:
                _, current = self.read_at(parent, parts[-1], max_bytes=max_bytes)
                existing_mode = stat.S_IMODE(
                    os.stat(parts[-1], dir_fd=parent, follow_symlinks=False).st_mode
                )
            except FileNotFoundError:
                current = None
            if current != proposal["identity"]:
                raise TextError("agent_file_conflict", 409)
            temp = ".omnicore-backup-" + uuid.uuid4().hex
            fd = os.open(
                temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent
            )
            if existing_mode is not None:
                try:
                    os.fchmod(fd, existing_mode)
                except OSError:
                    pass
            staged = os.fstat(fd)
            keep = False
            backup_name: str | None = None
            try:
                data = proposal["content"].encode("utf-8")
                while data:
                    self.check(grant, cancelled)
                    data = data[os.write(fd, data) :]
                os.fsync(fd)
                self.check(grant, cancelled)
                # Check that the parent still resolves through the granted root.
                with self.directory(grant, parts[:-1], cancelled) as fresh:
                    fresh_info, parent_info = os.fstat(fresh), os.fstat(parent)
                    if (fresh_info.st_dev, fresh_info.st_ino) != (
                        parent_info.st_dev,
                        parent_info.st_ino,
                    ):
                        raise TextError("agent_file_conflict", 409)
                staged_path = os.stat(temp, dir_fd=parent, follow_symlinks=False)
                if (staged_path.st_dev, staged_path.st_ino) != (staged.st_dev, staged.st_ino):
                    raise TextError("agent_file_conflict", 409)
                if current is None:
                    # Hard-link creation is atomic and cannot overwrite a concurrent new file.
                    os.link(
                        temp, parts[-1], src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False
                    )
                else:
                    # Preserve the exchanged original inode; a concurrent replacement is
                    # detected AFTER the atomic exchange and is never silently destroyed.
                    try:
                        self.exchange(parent, temp, parts[-1])
                        keep = True
                        backup_name = temp
                        try:
                            _, exchanged = self.read_at(parent, temp, max_bytes=max_bytes)
                        except (OSError, TextError, UnicodeError):
                            exchanged = None
                        if exchanged != current:
                            self.exchange(parent, temp, parts[-1])
                            keep = False
                            backup_name = None
                            raise TextError("agent_file_conflict", 409)
                    except OSError as exc:
                        if exc.errno not in (errno.ENOSYS, errno.EOPNOTSUPP, errno.EINVAL):
                            raise
                        # Filesystems without RENAME_EXCHANGE (e.g., FUSE/NTFS/exFAT):
                        # snapshot original into backup file, then atomically replace target.
                        backup_file = ".omnicore-backup-" + uuid.uuid4().hex
                        bfd = os.open(
                            backup_file,
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                            0o600,
                            dir_fd=parent,
                        )
                        try:
                            before_bytes = proposal["before"]
                            while before_bytes:
                                before_bytes = before_bytes[os.write(bfd, before_bytes) :]
                            os.fsync(bfd)
                        finally:
                            os.close(bfd)
                        _, verify_cur = self.read_at(parent, parts[-1], max_bytes=max_bytes)
                        if verify_cur != current:
                            os.unlink(backup_file, dir_fd=parent)
                            raise TextError("agent_file_conflict", 409) from None
                        os.replace(temp, parts[-1], src_dir_fd=parent, dst_dir_fd=parent)
                        backup_name = backup_file
                result_payload: dict = {
                    "written": True,
                    "path": proposal.get("path") or "/".join(parts),
                    "bytes": len(proposal["content"].encode("utf-8")),
                    "backup": backup_name,
                }
                if "added_lines" in proposal:
                    result_payload["added_lines"] = proposal["added_lines"]
                    result_payload["removed_lines"] = proposal["removed_lines"]
                proposal["committed_result"] = result_payload
                os.fsync(parent)
                return proposal["committed_result"]
            except FileExistsError as exc:
                raise TextError("agent_file_conflict", 409) from exc
            finally:
                os.close(fd)
                if not keep:
                    try:
                        leftover = os.stat(temp, dir_fd=parent, follow_symlinks=False)
                        if (leftover.st_dev, leftover.st_ino) == (staged.st_dev, staged.st_ino):
                            os.unlink(temp, dir_fd=parent)
                    except FileNotFoundError:
                        pass

    def signal_cancel(self, cancelled):
        # Acknowledge cancellation only after any approved atomic commit has exited.
        with self.write_lock:
            cancelled.set()

    def close(self):
        for grant in list(self.grants.values()):
            if grant.active:
                self.revoke(grant.id, grant.conversation_id)
