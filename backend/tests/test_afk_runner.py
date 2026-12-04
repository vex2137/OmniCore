"""Unit tests for autonomous AFK runner: branch isolation, commits, and rollback guardrails."""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

from omnicore.agents.afk_runner import (
    MAX_FIX_ATTEMPTS,
    MAX_TASK_TOKENS,
    AfkRunner,
    AfkRunnerConfig,
    AttemptOutcome,
    load_afk_tasks,
)


def _git(repo: Path, *args: str) -> str:
    git_bin = shutil.which("git") or "/usr/bin/git"
    proc = subprocess.run(  # noqa: S603
        [git_bin, *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_temp_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "afk-test@example.com")
    _git(repo, "config", "user.name", "AFK Test")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "initial commit")
    return repo


def test_afk_runner_rolls_back_on_repeated_failure_and_continues_to_green_task(tmp_path):
    repo = _init_temp_repo(tmp_path)
    main_head_before = _git(repo, "rev-parse", "HEAD")

    tasks_file = repo / "afk_tasks.json"
    tasks_file.write_text(
        json.dumps(
            {
                "verify_command": "python3 -c 'import app; assert app.VALUE == 42'",
                "tasks": [
                    {
                        "id": "bad-task",
                        "title": "Break app repeatedly",
                        "prompt": "Try to update VALUE but fail tests",
                    },
                    {
                        "id": "good-task",
                        "title": "Set VALUE to 42",
                        "prompt": "Update VALUE to 42 so verification passes",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    attempts_by_task: dict[str, int] = {"bad-task": 0, "good-task": 0}

    def executor(task, attempt, last_error, remaining_tokens):
        attempts_by_task[task.id] += 1
        if task.id == "bad-task":
            # Write broken tracked edit and an untracked junk file on every attempt.
            (repo / "app.py").write_text(f"VALUE = {attempt}  # broken\n", encoding="utf-8")
            (repo / "broken_scratch.py").write_text("BROKEN = True\n", encoding="utf-8")
            return AttemptOutcome(generated_tokens=200)
        # Second task succeeds on attempt 1.
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
        assert not (repo / "broken_scratch.py").exists()
        (repo / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
        return AttemptOutcome(generated_tokens=150)

    cfg = AfkRunnerConfig(
        repo_path=repo,
        tasks_file=tasks_file,
        max_attempts=MAX_FIX_ATTEMPTS,
        max_tokens_per_task=MAX_TASK_TOKENS,
    )
    summary = asyncio.run(AfkRunner(cfg, executor=executor).run())

    # Branch isolation: isolated afk-agent/<ts> branch created; main untouched.
    assert summary.branch.startswith("afk-agent/")
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == summary.branch
    assert _git(repo, "rev-parse", "main") == main_head_before

    # Circuit breaker stopped bad-task at 5 attempts and rolled back partial broken edits.
    assert attempts_by_task["bad-task"] == 5
    assert attempts_by_task["good-task"] == 1
    assert summary.failed_count == 1
    assert summary.done_count == 1

    bad_res, good_res = summary.results
    assert bad_res.status == "FAILED"
    assert bad_res.attempts == 5
    assert bad_res.commit_hash is None
    assert bad_res.error_summary

    assert good_res.status == "DONE"
    assert good_res.attempts == 1
    assert good_res.commit_hash is not None
    assert _git(repo, "log", "-1", "--pretty=%s") == "afk: Set VALUE to 42"
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 42\n"
    assert not (repo / "broken_scratch.py").exists()

    # Report file contains concise entries for both FAILED and DONE tasks.
    report_text = (repo / "afk_report.md").read_text(encoding="utf-8")
    assert "## [FAILED] Break app repeatedly" in report_text
    assert "## [DONE] Set VALUE to 42" in report_text
    assert good_res.commit_hash in report_text


def test_afk_runner_trips_token_circuit_breaker_and_reverts(tmp_path):
    repo = _init_temp_repo(tmp_path)
    tasks_file = repo / "afk_tasks.md"
    tasks_file.write_text(
        "- [x] Already done task\n"
        "- [ ] Runaway token task: Exceed 15k generated tokens\n",
        encoding="utf-8",
    )
    parsed_tasks, _ = load_afk_tasks(tasks_file)
    assert len(parsed_tasks) == 1
    assert parsed_tasks[0].title == "Runaway token task"

    calls = 0

    def runaway_executor(task, attempt, last_error, remaining_tokens):
        nonlocal calls
        calls += 1
        (repo / "app.py").write_text("VALUE = 999  # partial\n", encoding="utf-8")
        return AttemptOutcome(generated_tokens=8000)

    cfg = AfkRunnerConfig(
        repo_path=repo,
        tasks_file=tasks_file,
        verify_command="python3 -c 'import sys; sys.exit(1)'",
    )
    summary = asyncio.run(AfkRunner(cfg, executor=runaway_executor).run())

    # Attempt 1 uses 8,000 tokens (fails verify); attempt 2 reaches 16,000 > 15,000 -> rollback.
    assert calls == 2
    assert summary.failed_count == 1
    assert summary.results[0].status == "FAILED"
    assert "Token budget exceeded" in summary.results[0].error_summary
    # Partial broken edit was reverted cleanly by git reset --hard HEAD.
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
