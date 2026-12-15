"""Autonomous AFK coding task queue runner with branch isolation and circuit breakers."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx
from pydantic import Field, field_validator

from omnicore.schemas import WireModel
from omnicore.text.strata import DEFAULT_STRATA_URL, build_strata_preset, normalize_strata_base_url

logger = logging.getLogger(__name__)

MAX_FIX_ATTEMPTS = 5
MAX_TASK_TOKENS = 15_000
PROTECTED_BRANCHES = frozenset({"main", "master"})
DEFAULT_VERIFY_COMMAND = "uv run pytest"
DEFAULT_VERIFY_TIMEOUT_SECONDS = 300.0
DEFAULT_REPORT_FILENAME = "afk_report.md"


class AfkTask(WireModel):
    id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=160)
    prompt: str = Field(min_length=1, max_length=16_000)
    verify_command: str | None = Field(default=None, max_length=512)


class AfkRunnerConfig(WireModel):
    repo_path: Path
    tasks_file: Path
    report_file: Path | None = None
    verify_command: str = Field(default=DEFAULT_VERIFY_COMMAND, min_length=1, max_length=512)
    verify_timeout: float = Field(default=DEFAULT_VERIFY_TIMEOUT_SECONDS, ge=1.0, le=3600.0)
    max_attempts: int = Field(default=MAX_FIX_ATTEMPTS, ge=1, le=MAX_FIX_ATTEMPTS)
    max_tokens_per_task: int = Field(default=MAX_TASK_TOKENS, ge=1, le=MAX_TASK_TOKENS)
    branch_prefix: str = Field(default="afk-agent", min_length=1, max_length=48)
    endpoint_url: str = Field(default=DEFAULT_STRATA_URL, min_length=8, max_length=512)
    model: str | None = Field(default=None, max_length=160)
    strata_preset: str = Field(default="qwen4_max_deep_afk", max_length=64)

    @field_validator("max_attempts")
    @classmethod
    def _cap_attempts(cls, value: int) -> int:
        if value > MAX_FIX_ATTEMPTS:
            raise ValueError(f"max_attempts cannot exceed {MAX_FIX_ATTEMPTS}")
        return value

    @field_validator("max_tokens_per_task")
    @classmethod
    def _cap_tokens(cls, value: int) -> int:
        if value > MAX_TASK_TOKENS:
            raise ValueError(f"max_tokens_per_task cannot exceed {MAX_TASK_TOKENS}")
        return value

    def resolved_report_file(self) -> Path:
        if self.report_file is not None:
            return self.report_file
        return self.repo_path / DEFAULT_REPORT_FILENAME


@dataclass
class AttemptOutcome:
    generated_tokens: int = 0
    summary: str = ""
    error: str | None = None


@dataclass
class AfkTaskResult:
    task_id: str
    title: str
    status: Literal["DONE", "FAILED"]
    attempts: int
    tokens_used: int
    branch: str
    commit_hash: str | None = None
    error_summary: str = ""
    finished_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "title": self.title,
            "status": self.status,
            "attempts": self.attempts,
            "tokens_used": self.tokens_used,
            "branch": self.branch,
            "commit_hash": self.commit_hash,
            "error_summary": self.error_summary,
            "finished_at": self.finished_at,
        }


@dataclass
class AfkRunSummary:
    branch: str
    report_file: Path
    results: list[AfkTaskResult] = field(default_factory=list)

    @property
    def done_count(self) -> int:
        return sum(1 for item in self.results if item.status == "DONE")

    @property
    def failed_count(self) -> int:
        return sum(1 for item in self.results if item.status == "FAILED")

    def to_dict(self) -> dict:
        return {
            "branch": self.branch,
            "report_file": str(self.report_file),
            "done": self.done_count,
            "failed": self.failed_count,
            "total": len(self.results),
            "results": [item.to_dict() for item in self.results],
        }


TaskExecutor = Callable[
    [AfkTask, int, str, int],
    AttemptOutcome | Awaitable[AttemptOutcome],
]


def load_afk_tasks(path: Path) -> tuple[list[AfkTask], str | None]:
    """Load coding tasks from ``afk_tasks.json`` or ``afk_tasks.md``.

    Returns ``(tasks, optional_default_verify_command)``.
    """
    if not path.is_file():
        raise FileNotFoundError(f"AFK tasks file not found: {path}")
    raw = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        payload = json.loads(raw)
        default_verify = None
        if isinstance(payload, dict):
            default_verify = payload.get("verify_command")
            items = payload.get("tasks", [])
        elif isinstance(payload, list):
            items = payload
        else:
            raise ValueError("afk_tasks.json must be a list or an object containing 'tasks'")
        tasks: list[AfkTask] = []
        for idx, item in enumerate(items, 1):
            if isinstance(item, str):
                title = item.strip()
                if title:
                    tasks.append(AfkTask(id=f"task-{idx}", title=title, prompt=title))
                continue
            if not isinstance(item, dict):
                continue
            if item.get("done") is True or item.get("status") == "DONE":
                continue
            title = str(item.get("title") or item.get("name") or f"Task {idx}").strip()
            prompt = str(item.get("prompt") or item.get("description") or title).strip()
            tasks.append(
                AfkTask(
                    id=str(item.get("id") or f"task-{idx}"),
                    title=title,
                    prompt=prompt,
                    verify_command=item.get("verify_command"),
                )
            )
        return tasks, default_verify

    # Markdown format: checklist items `- [ ] ...` or `## Heading` sections.
    tasks = []
    default_verify = None
    checklist_matches = list(re.finditer(r"^\s*-\s+\[([ xX])\]\s+(.+)$", raw, flags=re.M))
    if checklist_matches:
        for idx, match in enumerate(checklist_matches, 1):
            checked, body = match.group(1), match.group(2).strip()
            if checked.lower() == "x" or not body:
                continue
            verify_cmd = None
            verify_match = re.search(r"\|\s*verify:\s*(.+)$", body)
            if verify_match:
                verify_cmd = verify_match.group(1).strip()
                body = body[: verify_match.start()].strip()
            title = body.split(":", 1)[0].strip()[:160]
            tasks.append(
                AfkTask(
                    id=f"task-{idx}",
                    title=title or f"Task {idx}",
                    prompt=body,
                    verify_command=verify_cmd,
                )
            )
        return tasks, default_verify

    sections = re.split(r"^##\s+", raw, flags=re.M)
    for idx, section in enumerate(sections[1:], 1):
        lines = section.splitlines()
        if not lines:
            continue
        title = lines[0].strip()
        if not title or title.lower().startswith("[x]"):
            continue
        body_lines = []
        verify_cmd = None
        for line in lines[1:]:
            m = re.match(r"^\s*verify\s*:\s*(.+)$", line, flags=re.I)
            if m:
                verify_cmd = m.group(1).strip()
            else:
                body_lines.append(line)
        prompt = "\n".join(body_lines).strip() or title
        tasks.append(
            AfkTask(id=f"task-{idx}", title=title, prompt=prompt, verify_command=verify_cmd)
        )
    return tasks, default_verify


def _run_git(repo_path: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    git_bin = shutil.which("git") or "/usr/bin/git"
    return subprocess.run(  # noqa: S603
        [git_bin, *args],
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        check=check,
    )


def _current_branch(repo_path: Path) -> str:
    return _run_git(repo_path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def _untracked_files(repo_path: Path) -> set[str]:
    proc = _run_git(repo_path, "ls-files", "--others", "--exclude-standard", check=False)
    if proc.returncode != 0:
        return set()
    return {line.strip() for line in proc.stdout.splitlines() if line.strip()}


def _run_verification_command(
    repo_path: Path, command: str, *, timeout: float = DEFAULT_VERIFY_TIMEOUT_SECONDS
) -> tuple[int, str]:
    """Run verification with a wall-clock timeout and return (exit_code, output_tail)."""
    needs_shell = any(tok in command for tok in ("&&", "||", "|", ";", ">", "<", "$(", "`"))
    argv = ["/bin/sh", "-c", command] if needs_shell else shlex.split(command)
    try:
        proc = subprocess.run(  # noqa: S603
            argv,
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        out_raw = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        err_raw = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )
        tail = (out_raw + "\n" + err_raw).strip()[-500:]
        msg = f"Verification command timed out after {int(timeout)}s"
        return 124, f"{msg}: {tail}" if tail else msg
    combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    snippet = combined[-800:] if len(combined) > 800 else combined
    return proc.returncode, snippet


def append_afk_report(report_file: Path, result: AfkTaskResult, *, max_attempts: int) -> None:
    """Append a concise Markdown status entry to ``afk_report.md``."""
    report_file.parent.mkdir(parents=True, exist_ok=True)
    header_needed = not report_file.exists() or report_file.stat().st_size == 0
    commit_display = f"`{result.commit_hash}`" if result.commit_hash else "none (reverted)"
    error_line = ""
    if result.error_summary:
        single_line = " ".join(result.error_summary.splitlines()).strip()
        if len(single_line) > 300:
            single_line = single_line[-300:]
        error_line = f"- **Error:** `{single_line}`\n"
    summary_line = ""
    if getattr(result, "summary", ""):
        clean_sum = " ".join(str(result.summary).splitlines()).strip()
        if clean_sum:
            summary_line = f"- **Summary:** {clean_sum}\n"
    diff_stat_block = ""
    if result.commit_hash and report_file.parent.exists():
        proc = _run_git(
            report_file.parent,
            "show",
            "--stat",
            "--format=",
            result.commit_hash,
            check=False,
        )
        stat_text = (proc.stdout or "").strip()
        if stat_text:
            diff_stat_block = f"```text\n{stat_text}\n```\n"
    entry = (
        f"## [{result.status}] {result.title}\n"
        f"- **Task ID:** `{result.task_id}`\n"
        f"- **Branch:** `{result.branch}`\n"
        f"- **Attempts:** {result.attempts}/{max_attempts}\n"
        f"- **Tokens Generated:** {result.tokens_used}/{MAX_TASK_TOKENS}\n"
        f"- **Commit:** {commit_display}\n"
        f"{summary_line}"
        f"{error_line}"
        f"- **Timestamp:** {result.finished_at}\n"
        f"{diff_stat_block}\n"
    )
    with report_file.open("a", encoding="utf-8") as handle:
        if header_needed:
            handle.write("# OmniCore AFK Runner Report\n\n")
        handle.write(entry)


def _collect_task_file_context(repo_path: Path, *texts: str, max_total_chars: int = 48000) -> str:
    root = repo_path.resolve()
    combined = "\n".join(texts)
    candidates = re.findall(
        r"(?<![\w./-])([\w./-]+\.(?:py|ts|tsx|js|jsx|rs|toml|json|yaml|yml|md))(?<![\w./-])",
        combined,
    )
    seen: set[str] = set()
    sections: list[str] = []
    used = 0
    for rel in candidates:
        if rel in seen:
            continue
        seen.add(rel)
        target = (root / rel).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            continue
        if ".git" in target.relative_to(root).parts:
            continue
        try:
            body = target.read_text(encoding="utf-8")
        except OSError:
            continue
        if len(body) > 24000:
            body = body[:12000] + "\n# ... [truncated] ...\n" + body[-10000:]
        block = f"### File: {rel}\n```\n{body}\n```"
        if used + len(block) > max_total_chars:
            break
        sections.append(block)
        used += len(block)
    return "\n\n".join(sections)


def _apply_safe_edits(repo_path: Path, edits: list[dict]) -> int:
    root = repo_path.resolve()
    applied = 0
    for item in edits:
        if not isinstance(item, dict):
            continue
        rel = item.get("path")
        if not isinstance(rel, str) or not rel.strip():
            continue
        target = (root / rel).resolve()
        if not target.is_relative_to(root) or ".git" in target.relative_to(root).parts:
            continue
        search = item.get("search")
        replace = item.get("replace")
        content = item.get("content")
        if isinstance(search, str) and isinstance(replace, str) and search:
            if not target.is_file():
                raise ValueError(f"Target file does not exist for search/replace: {rel}")
            current = target.read_text(encoding="utf-8")
            hits = current.count(search)
            if hits == 0:
                raise ValueError(f"Search block not found in {rel}")
            if hits > 1:
                raise ValueError(
                    f"Search block matched {hits} times in {rel}; provide more context"
                )
            target.write_text(current.replace(search, replace, 1), encoding="utf-8")
            applied += 1
        elif isinstance(content, str):
            if target.exists() and target.stat().st_size > 0:
                raise ValueError(
                    f"Refusing full-file overwrite of existing file {rel}; "
                    "use search/replace instead"
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            applied += 1
    return applied


def _extract_json_object(text: str) -> dict | None:
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", text or "", flags=re.DOTALL).strip()
    candidates: list[str] = [cleaned]
    for fence in re.finditer(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned):
        candidates.insert(0, fence.group(1).strip())
    decoder = json.JSONDecoder()
    for candidate in candidates:
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
        start = candidate.find("{")
        while start != -1:
            try:
                parsed, _ = decoder.raw_decode(candidate, start)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
            start = candidate.find("{", start + 1)
    return None


def build_default_executor(config: AfkRunnerConfig) -> TaskExecutor:
    """Build an OpenAI-compatible Strata/local executor with read timeout disabled."""
    base_url, _ = normalize_strata_base_url(config.endpoint_url)
    preset = build_strata_preset(config.strata_preset)
    resolved_model: str | None = config.model

    async def execute(
        task: AfkTask, attempt: int, last_error: str, remaining_tokens: int
    ) -> AttemptOutcome:
        if remaining_tokens <= 0:
            return AttemptOutcome(generated_tokens=0, error="token_budget_exhausted")
        system_prompt = (
            "You are OmniCore AFK coding agent. Apply minimal, surgical edits to solve the task. "
            "For existing files, ALWAYS use exact search/replace blocks "
            "(never overwrite existing files). "
            "Use content ONLY when creating a brand-new file. "
            'Respond ONLY with JSON: {"summary":"...",'
            '"edits":[{"path":"rel/path","search":"exact existing snippet",'
            '"replace":"replacement snippet"}]}.'
        )
        user_parts = [f"Task: {task.title}", f"Instructions:\n{task.prompt}"]
        file_ctx = _collect_task_file_context(config.repo_path, task.title, task.prompt)
        if file_ctx:
            user_parts.append(f"Current repository file contents:\n{file_ctx}")
        if attempt > 1 and last_error:
            user_parts.append(
                f"Previous verification failed (attempt {attempt - 1}):\n{last_error}"
            )
        nonlocal resolved_model
        timeout = httpx.Timeout(connect=5.0, read=None, write=30.0, pool=None)
        async with httpx.AsyncClient(base_url=base_url, timeout=timeout, trust_env=False) as client:
            if not resolved_model:
                try:
                    m_resp = await client.get("/v1/models")
                    if m_resp.is_success:
                        m_data = m_resp.json().get("data") or []
                        if m_data and isinstance(m_data[0], dict) and m_data[0].get("id"):
                            resolved_model = str(m_data[0]["id"])
                except Exception as exc:
                    logger.debug(
                        "Failed to probe /v1/models; falling back to preset model: %s", exc
                    )
            model_name = resolved_model or preset.model
            body = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": "\n\n".join(user_parts)},
                ],
                "temperature": 0.2,
                "max_tokens": min(remaining_tokens, 4096),
                "stream": False,
            }
            response = await client.post("/v1/chat/completions", json=body)
            response.raise_for_status()
            payload = response.json()
        choices = payload.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = str(msg.get("content") or "")
        usage = payload.get("usage") or {}
        tokens = usage.get("completion_tokens")
        if not isinstance(tokens, int) or tokens < 0:
            tokens = max(1, len(content.encode("utf-8")) // 4)
        parsed = _extract_json_object(content)
        if not parsed or not isinstance(parsed.get("edits"), list):
            return AttemptOutcome(
                generated_tokens=tokens,
                error="Model response did not contain valid JSON edits",
            )
        try:
            changed = _apply_safe_edits(config.repo_path, parsed["edits"])
        except ValueError as exc:
            return AttemptOutcome(generated_tokens=tokens, error=str(exc))
        if changed == 0:
            return AttemptOutcome(generated_tokens=tokens, error="No valid edits applied")
        return AttemptOutcome(
            generated_tokens=tokens,
            summary=str(parsed.get("summary") or "")[:300],
        )

    return execute


class AfkRunner:
    """Sequential unattended task runner with branch isolation, verification, and rollback."""

    def __init__(
        self,
        config: AfkRunnerConfig,
        *,
        executor: TaskExecutor | None = None,
        verifier: Callable[[Path, str], tuple[int, str]] | None = None,
    ):
        self.config = config
        self.repo_path = config.repo_path.resolve()
        self.report_file = config.resolved_report_file().resolve()
        self.tasks_file = config.tasks_file.resolve()
        self.executor = executor or build_default_executor(config)
        self.verifier = verifier or (
            lambda repo, cmd: _run_verification_command(
                repo, cmd, timeout=self.config.verify_timeout
            )
        )

    def ensure_isolated_branch(self, timestamp_slug: str | None = None) -> str:
        """Create and switch to a dedicated ``afk-agent/<timestamp>`` branch."""
        slug = timestamp_slug or datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        candidate = f"{self.config.branch_prefix}/{slug}"
        suffix = 1
        while True:
            exists = _run_git(
                self.repo_path,
                "show-ref",
                "--verify",
                "--quiet",
                f"refs/heads/{candidate}",
                check=False,
            )
            if exists.returncode != 0:
                break
            candidate = f"{self.config.branch_prefix}/{slug}-{suffix}"
            suffix += 1
        _run_git(self.repo_path, "checkout", "-b", candidate)
        active = _current_branch(self.repo_path)
        if active in PROTECTED_BRANCHES:
            raise RuntimeError(f"Refusing to run AFK queue on protected branch: {active}")
        return active

    def _protected_relative_paths(self) -> set[str]:
        protected: set[str] = set()
        for path in (self.report_file, self.tasks_file):
            try:
                rel = path.relative_to(self.repo_path).as_posix()
                protected.add(rel)
            except ValueError:
                continue
        return protected

    def _stage_and_commit(self, title: str, branch: str) -> str:
        active = _current_branch(self.repo_path)
        if active in PROTECTED_BRANCHES or active != branch:
            raise RuntimeError(f"Branch isolation violation: expected '{branch}', got '{active}'")
        _run_git(self.repo_path, "add", "-A")
        for rel in self._protected_relative_paths():
            _run_git(self.repo_path, "reset", "HEAD", "--", rel, check=False)
        diff_check = _run_git(self.repo_path, "diff", "--cached", "--quiet", check=False)
        commit_msg = f"afk: {title}"
        if diff_check.returncode == 0:
            _run_git(self.repo_path, "commit", "--allow-empty", "-m", commit_msg)
        else:
            _run_git(self.repo_path, "commit", "-m", commit_msg)
        return _run_git(self.repo_path, "rev-parse", "--short", "HEAD").stdout.strip()

    def _rollback_failed_task(self, baseline_untracked: set[str]) -> None:
        """Execute ``git reset --hard HEAD`` and remove new untracked task artifacts."""
        _run_git(self.repo_path, "reset", "--hard", "HEAD")
        protected = self._protected_relative_paths()
        current_untracked = _untracked_files(self.repo_path)
        for rel in sorted(current_untracked - baseline_untracked):
            if rel in protected:
                continue
            target = (self.repo_path / rel).resolve()
            if target.is_relative_to(self.repo_path) and target.is_file():
                try:
                    os.unlink(target)
                except OSError:
                    pass

    async def _invoke_executor(
        self, task: AfkTask, attempt: int, last_error: str, remaining_tokens: int
    ) -> AttemptOutcome:
        result = self.executor(task, attempt, last_error, remaining_tokens)
        if inspect.isawaitable(result):
            return await result
        return result

    async def run(
        self,
        tasks: list[AfkTask] | None = None,
        *,
        cancelled: asyncio.Event | None = None,
    ) -> AfkRunSummary:
        default_verify = self.config.verify_command
        if tasks is None:
            tasks, file_verify = load_afk_tasks(self.tasks_file)
            if file_verify:
                default_verify = file_verify

        branch = self.ensure_isolated_branch()
        summary = AfkRunSummary(branch=branch, report_file=self.report_file)

        for task in tasks:
            if cancelled is not None and cancelled.is_set():
                break
            verify_cmd = task.verify_command or default_verify
            baseline_untracked = _untracked_files(self.repo_path)
            attempts = 0
            tokens_used = 0
            last_error = ""
            commit_hash: str | None = None
            status: Literal["DONE", "FAILED"] = "FAILED"

            while attempts < self.config.max_attempts:
                if cancelled is not None and cancelled.is_set():
                    last_error = "Cancelled"
                    break
                remaining = self.config.max_tokens_per_task - tokens_used
                if remaining <= 0:
                    last_error = (
                        f"Token budget exceeded ({tokens_used}/{self.config.max_tokens_per_task})"
                    )
                    break

                attempts += 1
                try:
                    outcome = await self._invoke_executor(task, attempts, last_error, remaining)
                except Exception as exc:
                    last_error = f"Executor error: {exc}"
                    continue

                tokens_used += max(0, int(outcome.generated_tokens))
                if tokens_used > self.config.max_tokens_per_task:
                    last_error = (
                        f"Token budget exceeded ({tokens_used}/{self.config.max_tokens_per_task})"
                    )
                    break

                if outcome.error:
                    last_error = outcome.error
                    continue

                exit_code, output_snippet = await asyncio.to_thread(
                    self.verifier, self.repo_path, verify_cmd
                )
                if exit_code == 0:
                    commit_hash = self._stage_and_commit(task.title, branch)
                    status = "DONE"
                    last_error = ""
                    break

                last_error = output_snippet or f"Verification failed with exit code {exit_code}"

            if status != "DONE":
                self._rollback_failed_task(baseline_untracked)
                commit_hash = None

            task_result = AfkTaskResult(
                task_id=task.id,
                title=task.title,
                status=status,
                attempts=attempts,
                tokens_used=tokens_used,
                branch=branch,
                commit_hash=commit_hash,
                error_summary=last_error,
            )
            append_afk_report(self.report_file, task_result, max_attempts=self.config.max_attempts)
            summary.results.append(task_result)

        return summary


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Run OmniCore AFK task queue")
    parser.add_argument("--tasks", type=Path, default=Path("afk_tasks.md"))
    parser.add_argument("--report", type=Path, default=Path("afk_report.md"))
    parser.add_argument(
        "--strata-url",
        "--endpoint-url",
        dest="strata_url",
        default=DEFAULT_STRATA_URL,
        help="OpenAI-compatible /v1 endpoint URL (Strata or local llama-server)",
    )
    parser.add_argument("--model", default=None)
    parser.add_argument("--verify", default=DEFAULT_VERIFY_COMMAND)
    args = parser.parse_args()

    cfg = AfkRunnerConfig(
        repo_path=Path.cwd(),
        tasks_file=args.tasks,
        report_file=args.report,
        endpoint_url=args.strata_url,
        model=args.model,
        verify_command=args.verify,
    )
    runner = AfkRunner(cfg)
    summary = asyncio.run(runner.run())
    done = sum(1 for r in summary.results if r.status == "DONE")
    failed = sum(1 for r in summary.results if r.status != "DONE")
    print(
        f"AFK queue complete on branch {summary.branch}: "
        f"{done} DONE, {failed} FAILED (report: {cfg.report_file})"
    )


if __name__ == "__main__":
    main()
