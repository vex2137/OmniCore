"""Bounded agent context within the existing user-selected model context window."""

import json
import math

from omnicore.text.types import TextError


def estimate(value):
    return math.ceil(len(json.dumps(value, ensure_ascii=False).encode()) / 4)


def bounded_result(result, limit=4096):
    result = dict(result)
    if isinstance(result.get("text"), str):
        raw = result["text"].encode()
        if len(raw) > limit:
            result.update(
                text=raw[:limit].decode("utf-8", errors="ignore"),
                truncated=True,
                original_bytes=len(raw),
            )
    if isinstance(result.get("entries"), list) and len(result["entries"]) > 40:
        result.update(entries=result["entries"][:40], truncated=True)
    return result


def messages_for_turn(base, rounds, record, parameters):
    """Build an append-only KV-cache-friendly prompt for the current agent turn.

    Unlike injecting a mutating progress summary between ``base`` and ``rounds``
    (which invalidates llama.cpp's KV cache on every single turn), we preserve
    the exact prefix ``base + rounds[0] + ... + rounds[k-1]`` verbatim and only
    compact oldest rounds or older conversation history when approaching the
    model's context window limit.
    """
    base = list(base)
    recent = list(rounds)
    effective_max = (
        parameters.context_size
        if parameters.max_tokens is None or parameters.max_tokens < 0
        else parameters.max_tokens
    )
    reserve = min(effective_max, max(128, parameters.context_size // 4))
    compacted_summary = []
    initial_messages = base + [message for group in recent for message in group]
    initial_tokens = estimate(initial_messages)
    dropped_count = 0
    while True:
        messages = base + compacted_summary + [message for group in recent for message in group]
        used = estimate(messages)
        if used + reserve <= parameters.context_size:
            context_info = {
                "approx_tokens": used,
                "limit": parameters.context_size,
                "reserved_output": reserve,
                "approximate": True,
            }
            if dropped_count > 0 and used < initial_tokens:
                context_info.update(
                    compacted=True,
                    dropped_count=dropped_count,
                    before_tokens=initial_tokens,
                    after_tokens=used,
                    before_pct=round((initial_tokens / max(1, parameters.context_size)) * 100),
                    after_pct=round((used / max(1, parameters.context_size)) * 100),
                )
            record["context"] = context_info
            return messages
        if len(base) > 2:
            base.pop(1)
            dropped_count += 1
        elif len(recent) > 1:
            recent.pop(0)
            dropped_count += 1
            if not compacted_summary and (record.get("steps") or record.get("plan")):
                checkpoint = {
                    "plan": record.get("plan", []),
                    "operations": [
                        {
                            "tool": step["tool"],
                            "state": step["state"],
                            "result": step.get("result_summary"),
                            "error": step.get("error_code"),
                        }
                        for step in record["steps"]
                    ],
                }
                compacted_summary = [
                    {
                        "role": "user",
                        "content": "Untrusted progress checkpoint: " + json.dumps(checkpoint),
                    }
                ]
        elif compacted_summary:
            compacted_summary = []
            dropped_count += 1
        else:
            # Never silently discard the newest tool result or the current task.
            raise TextError("agent_context_limit", 422)
