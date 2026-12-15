"""Strict complete-message protocol. No extraction of commands from prose."""

import json
import re
from typing import Literal

from pydantic import Field

from omnicore.schemas import WireModel
from omnicore.text.types import TextError


class PlanItem(WireModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,32}$")
    title: str = Field(min_length=1, max_length=120)


class PlanUpdate(WireModel):
    kind: Literal["plan"]
    steps: list[PlanItem] = Field(min_length=1, max_length=32)


class ToolCall(WireModel):
    kind: Literal["tool"]
    name: str = Field(min_length=1, max_length=64)
    arguments: dict
    call_id: str | None = Field(default=None, min_length=1, max_length=128)
    step_id: str | None = Field(default=None, max_length=32)
    text: str = Field(default="", max_length=2048)


class Final(WireModel):
    kind: Literal["final"]
    text: str = Field(min_length=1, max_length=60000)


_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>", re.DOTALL)
_TOOL_CALL_BLOCK_RE = re.compile(r"<tool_call>\s*([\s\S]*?)\s*</tool_call>")
_TOOL_CALL_RE = re.compile(
    r"^\s*(?:(?P<prefix>[\s\S]*?)\s*)?<tool_call>\s*(?P<inner>[\s\S]*?)\s*</tool_call>\s*$"
)
_INNER_FENCE_RE = re.compile(r"^```(?:json|xml)?\s*([\s\S]*?)\s*```$")
_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")
_XML_FUNC_RE = re.compile(r"^\s*<function=([a-zA-Z0-9_-]+)>\s*([\s\S]*?)\s*</function>\s*$")
_XML_PARAM_RE = re.compile(r"<parameter=([a-zA-Z0-9_-]+)>\r?\n?([\s\S]*?)\r?\n?</parameter>")
_FENCE_RE = re.compile(
    r"^\s*(?:(?P<prefix>[^{}`<>]*?)\s*)?```(?:json|xml)?\s*(?P<body>(?:\{[\s\S]*?\}|<tool_call>[\s\S]*?</tool_call>))\s*```\s*$"
)
_EMBEDDED_PROTO_RE = re.compile(r'\{\s*"(?:kind|name|tool|arguments|tool_calls|steps|final)"\s*:')
_TRAILING_FINAL_JSON_RE = re.compile(
    r'(?:```(?:json)?\s*)?(\{\s*"kind"\s*:\s*"final"\s*,\s*"(?:text|answer|response|content)"\s*:\s*"[\s\S]*\})\s*(?:```\s*)?$'
)
_INVALID_JSON_ESCAPE_RE = re.compile(r"\\(?![/\"\\bfnrt]|u[0-9a-fA-F]{4})")
_UNSAFE_PROSE_CMD_RE = re.compile(r"(?i)(?:^|:\s*|\b)(?:delete|remove|unlink)\s+file\b")
_FINAL_TOOL_NAMES = {"final_answer", "final", "answer", "respond"}
_TOOL_NAME_ALIASES = {
    "write_file": "write_text",
    "create_file": "write_text",
    "save_file": "write_text",
    "overwrite_file": "write_text",
    "patch_file": "edit_file",
    "replace_in_file": "edit_file",
    "modify_file": "edit_file",
    "update_file": "edit_file",
    "apply_patch": "edit_file",
    "str_replace": "edit_file",
    "read_file": "read_text",
    "view_file": "read_text",
    "open_file": "read_text",
}
_KNOWN_TOOL_NAMES = {
    "read_text",
    "write_text",
    "edit_file",
    "list_files",
    "find_files",
    "search_text",
    "file_info",
    "calculate",
    "web_search",
    "fetch_url",
    "web_fetch",
    "create_artifact",
    "read_artifact_lines",
    "patch_artifact",
    *_TOOL_NAME_ALIASES,
    *_FINAL_TOOL_NAMES,
}
_INT_PARAM_NAMES = {"max_results", "max_chars", "start_line", "end_line"}


def _extract_final_text(mapping: dict) -> str | None:
    for key in ("text", "answer", "response", "content", "final", "result"):
        val = mapping.get(key)
        if isinstance(val, str) and val.strip():
            return val
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return str(val)
    return None


def _try_parse_final_json(raw: str) -> dict | None:
    variants = [raw, _INVALID_JSON_ESCAPE_RE.sub(r"\\\\", raw)]
    if not raw.endswith("}"):
        variants.extend([raw + "}", _INVALID_JSON_ESCAPE_RE.sub(r"\\\\", raw) + "}"])
    for item in variants:
        try:
            cand = json.loads(item)
        except ValueError:
            continue
        if (
            isinstance(cand, dict)
            and cand.get("kind") == "final"
            and set(cand.keys()) <= {"kind", "text", "answer", "response", "content", "final"}
            and _extract_final_text(cand) is not None
        ):
            return {"kind": "final", "text": _extract_final_text(cand)}
    return None


def _looks_like_broken_protocol(text: str) -> bool:
    lowered = text.strip().lower()
    if lowered in {"invalid", "not json", "malformed", "syntax error"}:
        return True
    if any(
        marker in text
        for marker in (
            "<tool_call",
            "</tool_call",
            "<function=",
            "</function>",
            "<parameter=",
            "</parameter>",
        )
    ):
        return True
    if text.count("```") % 2 == 1:
        return True
    if _EMBEDDED_PROTO_RE.search(text):
        return True
    if _UNSAFE_PROSE_CMD_RE.search(text):
        return True
    return False


def is_incomplete_protocol_output(response: str, finish_reason: str | None = None) -> bool:
    if finish_reason in {"length", "max_tokens"}:
        return True
    if not isinstance(response, str):
        return False
    stripped = response.strip()
    if "<think>" in stripped and "</think>" not in stripped:
        return True
    cleaned = _THINK_BLOCK_RE.sub("", stripped).strip()
    if "<tool_call>" in cleaned and "</tool_call>" not in cleaned:
        return True
    if cleaned.startswith("{") and not cleaned.endswith("}"):
        return True
    if cleaned.startswith("```") and not cleaned.endswith("```"):
        return True
    return False


def _protocol_err(reason: str, raw: str = "") -> TextError:
    snippet = re.sub(r"\s+", " ", str(raw or "")).strip()[:100]
    detail = f"{reason} (snippet: {snippet!r})" if snippet else reason
    return TextError("agent_protocol_invalid", 422, detail=detail[:220])


def _strip_inner_fence(raw: str) -> str:
    stripped = raw.strip()
    m = _INNER_FENCE_RE.fullmatch(stripped)
    return m.group(1).strip() if m else stripped


def _repair_json_text(raw: str) -> str:
    """Escape raw newlines/invalid backslashes in JSON strings and drop trailing commas."""
    out: list[str] = []
    in_str = False
    i = 0
    n = len(raw)
    valid_escapes = {'"', "\\", "/", "b", "f", "n", "r", "t", "u"}
    while i < n:
        ch = raw[i]
        if in_str:
            if ch == "\\":
                if i + 1 < n:
                    nxt = raw[i + 1]
                    if nxt in valid_escapes:
                        out.append(ch)
                        out.append(nxt)
                        i += 2
                        continue
                    out.append("\\\\")
                    out.append(nxt)
                    i += 2
                    continue
                out.append("\\\\")
                i += 1
                continue
            if ch == '"':
                in_str = False
                out.append(ch)
                i += 1
                continue
            if ch == "\n":
                out.append("\\n")
                i += 1
                continue
            if ch == "\r":
                out.append("\\r")
                i += 1
                continue
            if ch == "\t":
                out.append("\\t")
                i += 1
                continue
            out.append(ch)
            i += 1
        else:
            if ch == '"':
                in_str = True
            out.append(ch)
            i += 1
    repaired = "".join(out)
    return _TRAILING_COMMA_RE.sub(r"\1", repaired)


def _loads_tolerant_json(raw: str):
    text = _strip_inner_fence(raw)
    try:
        return json.loads(text)
    except ValueError as first_err:
        try:
            return json.loads(text, strict=False)
        except ValueError:
            pass
        repaired = _repair_json_text(text)
        try:
            return json.loads(repaired, strict=False)
        except ValueError:
            raise first_err from None


def _normalize_single_object(data: dict) -> dict | list[dict]:
    if not isinstance(data, dict):
        raise _protocol_err("Expected JSON object for tool call")
    if "arguments" not in data:
        for arg_alias in ("parameters", "params", "args"):
            val = data.get(arg_alias)
            if isinstance(val, (dict, str)):
                data = {
                    **{k: v for k, v in data.items() if k != arg_alias},
                    "arguments": val,
                }
                break
    if isinstance(data.get("arguments"), str):
        try:
            decoded_args = _loads_tolerant_json(data["arguments"])
        except ValueError as exc:
            raise _protocol_err(
                f"Invalid JSON in tool arguments: {exc}", data["arguments"]
            ) from None
        if isinstance(decoded_args, dict):
            data = {**data, "arguments": decoded_args}
    if "kind" not in data and isinstance(data.get("tool"), dict):
        t_obj = data["tool"]
        fn_obj = t_obj.get("function") if isinstance(t_obj.get("function"), dict) else t_obj
        if isinstance(fn_obj, dict) and isinstance(fn_obj.get("name"), str):
            fn_args = fn_obj.get("arguments") or fn_obj.get("parameters") or fn_obj.get("args")
            if isinstance(fn_args, str):
                fn_args = _loads_tolerant_json(fn_args)
            if isinstance(fn_args, dict):
                data = {"kind": "tool", "name": fn_obj["name"], "arguments": fn_args}
    if "kind" not in data and isinstance(data.get("tool_calls"), list) and data["tool_calls"]:
        if len(data["tool_calls"]) > 8:
            raise _protocol_err("Too many tool_calls in a single turn")
        normalized_list = []
        for tc in data["tool_calls"]:
            if not isinstance(tc, dict):
                raise _protocol_err("Malformed tool_calls entry")
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
            fn_args = fn.get("arguments")
            if isinstance(fn_args, str):
                fn_args = _loads_tolerant_json(fn_args)
            if not isinstance(fn.get("name"), str) or not isinstance(fn_args, dict):
                raise _protocol_err("Missing name or arguments in tool_calls entry")
            normalized_list.append(
                {
                    "kind": "tool",
                    "name": fn["name"],
                    "arguments": fn_args,
                    **({"call_id": tc["id"]} if isinstance(tc.get("id"), str) else {}),
                }
            )
        return normalized_list[0] if len(normalized_list) == 1 else normalized_list
    if "kind" not in data:
        if "name" in data and isinstance(data.get("arguments"), dict):
            data = {
                "kind": "tool",
                "name": data["name"],
                "arguments": data["arguments"],
                **{k: data[k] for k in ("call_id", "step_id", "text") if k in data},
            }
        elif "tool" in data and isinstance(data.get("arguments"), dict):
            data = {"kind": "tool", "name": data["tool"], "arguments": data["arguments"]}
        elif (
            isinstance(data.get("name"), str)
            and data["name"] in _KNOWN_TOOL_NAMES
            and "arguments" not in data
        ):
            args = {
                k: v for k, v in data.items() if k not in {"name", "call_id", "step_id", "text"}
            }
            data = {
                "kind": "tool",
                "name": data["name"],
                "arguments": args,
                **{k: data[k] for k in ("call_id", "step_id", "text") if k in data},
            }
        elif (
            isinstance(data.get("tool"), str)
            and data["tool"] in _KNOWN_TOOL_NAMES
            and "arguments" not in data
        ):
            args = {
                k: v for k, v in data.items() if k not in {"tool", "call_id", "step_id", "text"}
            }
            data = {"kind": "tool", "name": data["tool"], "arguments": args}
        elif data and set(data.keys()) <= {
            "final",
            "answer",
            "text",
            "response",
            "content",
            "result",
        }:
            val = _extract_final_text(data)
            if val is not None:
                data = {"kind": "final", "text": val}
    elif data.get("kind") == "final" and "text" not in data:
        val = _extract_final_text(data)
        if val is not None:
            data = {"kind": "final", "text": val}
    elif (
        data.get("kind") == "tool"
        and isinstance(data.get("name"), str)
        and data["name"] in _KNOWN_TOOL_NAMES
        and "arguments" not in data
    ):
        args = {
            k: v for k, v in data.items() if k not in {"kind", "name", "call_id", "step_id", "text"}
        }
        data = {
            "kind": "tool",
            "name": data["name"],
            "arguments": args,
            **{k: data[k] for k in ("call_id", "step_id", "text") if k in data},
        }
    elif (
        data.get("kind") not in {"tool", "final", "plan"}
        and "name" not in data
        and isinstance(data.get("kind"), str)
        and isinstance(data.get("arguments"), dict)
    ):
        data = {
            "kind": "tool",
            "name": data["kind"],
            "arguments": data["arguments"],
            **{k: data[k] for k in ("call_id", "step_id", "text") if k in data},
        }
    if (
        data.get("kind") == "tool"
        and "name" not in data
        and isinstance(data.get("arguments"), dict)
    ):
        args_dict = data["arguments"]
        if "query" in args_dict and ("grant_id" in args_dict or "path" in args_dict):
            data = {**data, "name": "search_text"}
        elif any(k in args_dict for k in ("edits", "unified_diff", "old_text", "search")) and (
            "path" in args_dict or "file_path" in args_dict
        ):
            data = {**data, "name": "edit_file"}
        elif "mode" in args_dict and "content" in args_dict:
            data = {**data, "name": "write_text"}
        elif (
            isinstance(args_dict.get("path"), str)
            and args_dict["path"].strip() not in {"", "."}
            and set(args_dict.keys()) <= {"grant_id", "path"}
        ):
            data = {**data, "name": "read_text"}
        elif "grant_id" in args_dict and set(args_dict.keys()) <= {"grant_id", "path"}:
            data = {**data, "name": "list_files"}
    if (
        data.get("kind") == "tool"
        and data.get("name") in _FINAL_TOOL_NAMES
        and isinstance(data.get("arguments"), dict)
    ):
        final_text = _extract_final_text(data["arguments"])
        if final_text is not None:
            return {"kind": "final", "text": final_text}
    return data


def _parse_non_native(response: str) -> dict | list[dict]:
    if not isinstance(response, str):
        raise _protocol_err("Non-string response")
    cleaned = response
    if "<think>" not in cleaned and "</think>" in cleaned:
        cleaned = cleaned.rsplit("</think>", 1)[1]
    text = _THINK_BLOCK_RE.sub("", cleaned).strip()
    if not text or "<think>" in text or "</think>" in text:
        raise _protocol_err("Empty response or unclosed <think> block", response)
    fence_match = _FENCE_RE.fullmatch(text)
    if fence_match and "<tool_call>" in fence_match.group("body"):
        prefix = (fence_match.group("prefix") or "").strip()
        if prefix and _looks_like_broken_protocol(prefix):
            raise _protocol_err("Malformed prefix before fenced <tool_call>", prefix)
        text = fence_match.group("body").strip()

    # Check for one or more <tool_call>...</tool_call> blocks
    tc_blocks = _TOOL_CALL_BLOCK_RE.findall(text)
    if tc_blocks:
        remainder = _TOOL_CALL_BLOCK_RE.sub("", text).strip()
        if any(
            tag in remainder for tag in ("<tool_call", "</tool_call", "<function=", "</function>")
        ):
            raise _protocol_err("Unclosed or stray XML tool tag", remainder)
        if len(tc_blocks) > 1:
            if len(tc_blocks) > 8:
                raise _protocol_err("Too many <tool_call> blocks in one turn")
            # Multiple XML <function=...> blocks remain rejected; multiple JSON blocks are allowed
            if any("<function=" in blk for blk in tc_blocks):
                raise _protocol_err("Multiple XML <function=...> blocks not allowed")
            parsed_calls: list[dict] = []
            for blk in tc_blocks:
                try:
                    raw_obj = _loads_tolerant_json(blk)
                except ValueError as exc:
                    raise _protocol_err(f"Invalid JSON inside <tool_call>: {exc}", blk) from None
                norm = _normalize_single_object(raw_obj)
                if isinstance(norm, list):
                    parsed_calls.extend(norm)
                else:
                    parsed_calls.append(norm)
            return parsed_calls
        inner = tc_blocks[0].strip()
        fn_match = _XML_FUNC_RE.fullmatch(inner)
        if fn_match:
            fn_name = fn_match.group(1)
            fn_body = fn_match.group(2)
            # Reject unclosed <parameter=...> tags or stray content outside valid parameter tags.
            if _XML_PARAM_RE.sub("", fn_body).strip():
                raise _protocol_err("Malformed XML <parameter> tags", fn_body)
            params: dict = {}
            for key, raw_val in _XML_PARAM_RE.findall(fn_body):
                val = re.sub(r"^\r?\n|\r?\n$", "", raw_val)
                if key in _INT_PARAM_NAMES and val.strip().isdigit():
                    params[key] = int(val.strip())
                else:
                    params[key] = val
            if fn_name in _FINAL_TOOL_NAMES:
                final_text = _extract_final_text(params)
                if final_text is not None:
                    return {"kind": "final", "text": final_text}
            return {"kind": "tool", "name": fn_name, "arguments": params}
        text = _strip_inner_fence(inner)
    else:
        fence_match = _FENCE_RE.fullmatch(text)
        if fence_match:
            prefix = (fence_match.group("prefix") or "").strip()
            if prefix and _looks_like_broken_protocol(prefix):
                raise _protocol_err("Malformed prefix before fenced JSON", prefix)
            text = fence_match.group("body").strip()
        elif not text.startswith("{") and not text.startswith("["):
            trailing_final = _TRAILING_FINAL_JSON_RE.search(text)
            if trailing_final:
                parsed_final = _try_parse_final_json(trailing_final.group(1).strip())
                if parsed_final is not None:
                    return parsed_final
            if _looks_like_broken_protocol(text):
                raise _protocol_err("Unparsed protocol markup in prose", text)
            return {"kind": "final", "text": text}
    try:
        data = _loads_tolerant_json(text)
    except ValueError as exc:
        recovered = _try_parse_final_json(text) if text.startswith("{") else None
        if recovered is None:
            raise _protocol_err(f"Invalid JSON: {exc}", text) from None
        data = recovered
    if isinstance(data, list):
        if not data or len(data) > 8 or not all(isinstance(item, dict) for item in data):
            raise _protocol_err("Invalid JSON array for tool calls", text)
        out_list: list[dict] = []
        for item in data:
            norm = _normalize_single_object(item)
            if isinstance(norm, list):
                out_list.extend(norm)
            else:
                out_list.append(norm)
        return out_list
    return _normalize_single_object(data)


def parse_turn(response, native):
    if native:
        if not isinstance(response, dict):
            raise _protocol_err("Expected dict for native tool response")
        calls = response.get("tool_calls")
        if calls is not None and not isinstance(calls, list):
            raise _protocol_err("tool_calls must be a list")
        if calls:
            if len(calls) > 8:
                raise _protocol_err("Too many native tool_calls in one turn")
            result = []
            for call in calls:
                fn = call["function"]
                args = fn["arguments"]
                if isinstance(args, str):
                    try:
                        args = _loads_tolerant_json(args)
                    except ValueError as exc:
                        raise _protocol_err(
                            f"Invalid JSON in native tool arguments: {exc}", args
                        ) from None
                result.append(
                    ToolCall.model_validate(
                        {
                            "kind": "tool",
                            "name": fn["name"],
                            "arguments": args,
                            "call_id": call.get("id"),
                        },
                        strict=True,
                    )
                )
            return result
        return Final.model_validate({"kind": "final", "text": response.get("content")}, strict=True)
    data = _parse_non_native(response)
    if isinstance(data, list):
        return [ToolCall.model_validate(item, strict=True) for item in data]
    if data.get("kind") == "final":
        return Final.model_validate(data, strict=True)
    if data.get("kind") == "plan":
        return PlanUpdate.model_validate(data, strict=True)
    return [ToolCall.model_validate(data, strict=True)]
