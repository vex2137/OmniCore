"""Tests for universal two-stage automatic context compaction (Chat & Agent modes)."""

from __future__ import annotations

import asyncio

from omnicore.agents.service import AgentRequest, Agents, AgentSettings
from omnicore.config import RuntimeConfig
from omnicore.database import Database
from omnicore.events import EventHub
from omnicore.schemas import BackendInfo, Capability, ResourceUsage
from omnicore.text.api import TextService
from omnicore.text.artifacts import ArtifactStore
from omnicore.text.context import (
    COMPACTION_BULKY_TOOL_MAX_CHARS,
    COMPACTION_SUMMARY_HEADER,
    auto_compact_conversation_messages,
    estimate_prompt_tokens,
)
from omnicore.text.conversations import Conversations, MessageRecord
from omnicore.text.generation import (
    GenerationManager,
    GenerationRequest,
    clamp_max_tokens_for_context,
)
from omnicore.text.models import FilePolicy, ModelManager
from omnicore.text.store import TextStore, timestamp
from omnicore.text.types import (
    GenerationParameters,
    TextChunk,
    TextMessage,
)


def _setup_text_stack(tmp_path):
    db = Database(tmp_path / "compaction.sqlite3")
    db.initialize()
    store = TextStore(db)
    store.initialize()
    artifacts = ArtifactStore(db)
    artifacts.initialize()
    conversations = Conversations(store)
    conv = conversations.create(title="Long Coding Session")
    return db, store, artifacts, conversations, conv


def test_below_threshold_does_not_trigger_compaction(tmp_path):
    _, _, artifacts, _, conv = _setup_text_stack(tmp_path)
    entries = [
        ("m1", TextMessage(role="user", content="Build a tiny counter app.")),
        ("m2", TextMessage(role="assistant", content="Sure, let's outline the counter.")),
        ("m3", TextMessage(role="user", content="Add a reset button.")),
    ]
    res = auto_compact_conversation_messages(
        "You are a helpful coding assistant.",
        entries,
        context_limit=8192,
        artifacts=artifacts.list(conv.id),
    )
    assert res.compacted is False
    assert res.stage == 0
    assert res.summary_updated is False
    assert len(res.messages) == 4  # 1 system + 3 history


def test_stage1_compacts_code_blocks_artifacts_and_bulky_traces_preserving_last_4(tmp_path):
    _, _, artifacts, _, conv = _setup_text_stack(tmp_path)
    art = artifacts.create_or_update(
        conv.id,
        "physics.js",
        "\n".join(f"export function step{i}(dt) {{ return dt * {i}; }}" for i in range(40)),
        language="javascript",
    )
    art_list = artifacts.list(conv.id)

    big_py_block = (
        "```python\n" + "\n".join(f"value_{i} = {i} * 2  # line" for i in range(45)) + "\n```"
    )
    big_js_block = (
        "```javascript\n"
        + "\n".join(f"export function step{i}(dt) {{ return dt * {i}; }}" for i in range(40))
        + "\n```"
    )
    bulky_traceback = (
        "Traceback (most recent call last):\n"
        + "\n".join(
            f'  File "/app/module_{i}.py", line {10 + i}, in run_step_{i}\n'
            f"    result = execute_pipeline_stage(payload_chunk_{i}, strict=True)"
            for i in range(18)
        )
        + "\nRuntimeError: Final root cause at tail of traceback"
    )
    bulky_search = "[Web search results]\n" + "\n".join(
        f"- Result {i}: https://example.com/docs/page-{i} — Detailed documentation snippet "
        f"explaining shader buffers and memory layout in depth ({i})."
        for i in range(12)
    )

    entries = [
        ("m1", TextMessage(role="user", content="Create physics engine and helper script.")),
        (
            "m2",
            TextMessage(
                role="assistant",
                content=f"Created JS module:\n{big_js_block}\nAnd helper:\n{big_py_block}",
            ),
        ),
        ("m3", TextMessage(role="user", content=bulky_traceback)),
        ("m4", TextMessage(role="user", content=bulky_search)),
        # Preserved last 4 messages
        ("m5", TextMessage(role="assistant", content="Recent reply 1 preserved verbatim.")),
        ("m6", TextMessage(role="user", content="Recent user turn 2 preserved verbatim.")),
        ("m7", TextMessage(role="assistant", content="Recent reply 3 preserved verbatim.")),
        ("m8", TextMessage(role="user", content="Recent user turn 4 preserved verbatim.")),
    ]

    # Pick context_limit so before_tokens is ~78% of context_limit -> triggers Stage 1 (>72%)
    raw_tokens = estimate_prompt_tokens(
        [TextMessage(role="system", content="Sys"), *(m for _, m in entries)]
    )
    ctx_limit = int(raw_tokens / 0.78)

    res = auto_compact_conversation_messages(
        "Sys",
        entries,
        context_limit=ctx_limit,
        artifacts=art_list,
    )
    assert res.compacted is True
    assert res.stage == 1
    assert res.summary_updated is False
    assert res.before_pct >= 75
    assert res.after_pct <= 40
    assert res.after_tokens < res.before_tokens

    # Inspect compacted older turns (indices 1..4 in res.messages after system message at 0)
    msg_m2 = res.messages[2].content
    assert f"[Artifact: physics.js (id={art.id}, v1, 40 lines)" in msg_m2
    assert "[Code omitted: python, 45 lines]" in msg_m2
    assert "value_30" not in msg_m2

    msg_m3 = res.messages[3].content
    assert len(msg_m3) <= COMPACTION_BULKY_TOOL_MAX_CHARS
    assert "Traceback" in msg_m3 and "Final root cause" in msg_m3

    msg_m4 = res.messages[4].content
    assert len(msg_m4) <= COMPACTION_BULKY_TOOL_MAX_CHARS
    assert "truncated" in msg_m4

    # Last 4 messages remain completely verbatim
    assert [m.content for m in res.messages[-4:]] == [
        "Recent reply 1 preserved verbatim.",
        "Recent user turn 2 preserved verbatim.",
        "Recent reply 3 preserved verbatim.",
        "Recent user turn 4 preserved verbatim.",
    ]


def test_stage2_rolling_summary_checkpoint_and_kv_prefix_reuse(tmp_path):
    _, store, artifacts, conversations, conv = _setup_text_stack(tmp_path)
    art = artifacts.create_or_update(
        conv.id,
        "render.js",
        "export function drawFrame(ctx, dt) {\n  ctx.clearRect(0, 0, 800, 600);\n}\n",
        language="javascript",
    )
    art_list = artifacts.list(conv.id)

    # Create 12 plain prose turns (no big code blocks) that push usage past 78% of context_limit
    entries: list[tuple[str, TextMessage]] = []
    for i in range(1, 7):
        entries.append(
            (
                f"u{i}",
                TextMessage(
                    role="user",
                    content=(
                        f"Goal {i}: Implement modular stage {i} for the starfighter game with "
                        f"clean physics separation and deterministic frame timing. "
                        + ("Detailed specification context for architecture planning. " * 6)
                    ),
                ),
            )
        )
        entries.append(
            (
                f"a{i}",
                TextMessage(
                    role="assistant",
                    content=(
                        f"Decision {i}: Separated renderer and fixed-step collision bug fix for "
                        f"stage {i}; updated render.js accordingly. "
                        + ("Architectural implementation notes and design rationale. " * 6)
                    ),
                ),
            )
        )

    raw_tokens = estimate_prompt_tokens(
        [TextMessage(role="system", content="System rules"), *(m for _, m in entries)]
    )
    ctx_limit = max(1024, int(raw_tokens / 0.79))

    res1 = auto_compact_conversation_messages(
        "System rules",
        entries,
        context_limit=ctx_limit,
        artifacts=art_list,
    )
    assert res1.compacted is True
    assert res1.stage == 2
    assert res1.summary_updated is True
    assert (
        res1.summary_upto_message_id == "a4"
    )  # 12 messages -> older 8 (u1..a4), kept last 4 (u5..a6)
    assert res1.after_pct <= 45
    assert res1.summary_text is not None
    assert COMPACTION_SUMMARY_HEADER in res1.summary_text
    assert f"id={art.id}" in res1.summary_text
    assert "render.js" in res1.summary_text
    assert len(res1.messages) == 5  # 1 system (with summary) + last 4 messages

    # Persist checkpoint in SQLite and verify round-trip
    saved = store.save_conversation_summary(
        conv.id,
        res1.summary_text,
        res1.summary_upto_message_id,
        message_count=res1.summary_message_count,
    )
    loaded = store.get_conversation_summary(conv.id)
    assert loaded is not None
    assert loaded["context_summary"] == saved["context_summary"]
    assert loaded["summary_upto_message_id"] == "a4"

    # Next turn appends a short user message -> reuses EXACT summary prefix verbatim (KV cache hit!)
    next_entries = [
        *entries,
        ("u7", TextMessage(role="user", content="Add subtle camera shake on hit.")),
    ]
    res2 = auto_compact_conversation_messages(
        "System rules",
        next_entries,
        context_limit=ctx_limit,
        artifacts=art_list,
        existing_summary=loaded,
    )
    assert res2.compacted is False
    assert res2.summary_updated is False
    assert res2.messages[0].content == res1.messages[0].content
    assert res2.messages[-1].content == "Add subtle camera shake on hit."
    assert len(res2.messages) == 6  # system + u5, a5, u6, a6, u7

    # Clearing conversation messages clears the SQLite summary checkpoint
    conversations.clear_messages(conv.id)
    assert store.get_conversation_summary(conv.id) is None


def test_hard_ceiling_shrinks_tail_down_to_last_2_messages(tmp_path):
    _, _, artifacts, _, conv = _setup_text_stack(tmp_path)
    art = artifacts.create_or_update(
        conv.id, "core.py", "def main():\n    return 1\n", language="python"
    )

    # Even the last 4 messages alone exceed 80% of a 1024-token context window,
    # and m4 alone (~750 tokens) keeps 3 tail messages above 80% so it must shrink all the way to 2!
    entries = [
        ("m1", TextMessage(role="user", content="Initial project setup goal.")),
        ("m2", TextMessage(role="assistant", content="Set up core.py module.")),
        ("m3", TextMessage(role="user", content="Huge older tail prompt: " + ("alpha " * 320))),
        ("m4", TextMessage(role="assistant", content="Huge older tail reply: " + ("beta " * 600))),
        ("m5", TextMessage(role="assistant", content="Short recent assistant note.")),
        ("m6", TextMessage(role="user", content="Now fix the off-by-one bug in core.py.")),
    ]
    res = auto_compact_conversation_messages(
        "System prompt.",
        entries,
        context_limit=1024,
        artifacts=artifacts.list(conv.id),
    )
    assert res.compacted is True
    assert res.stage == 2
    assert res.after_pct <= 80
    # Tail shrunk down to last 2 messages (+ 1 system message = 3 total)
    assert len(res.messages) == 3
    assert res.messages[-1].content == "Now fix the off-by-one bug in core.py."
    assert f"id={art.id}" in res.messages[0].content


def test_chat_generation_manager_auto_compacts_persists_and_emits_event(tmp_path):
    _, store, artifacts, conversations, conv = _setup_text_stack(tmp_path)
    models = ModelManager(store, FilePolicy((tmp_path / "models",)))
    model = store.add_model(
        backend="ollama",
        location="mock-chat-model",
        name="Mock Chat",
        size_bytes=1024,
        format="Ollama",
    )
    hub = EventHub()
    seen_prompts: list[list[TextMessage]] = []

    class CaptureEngine:
        id = "ollama"
        name = "Mock"

        async def probe(self):
            return BackendInfo(
                id="ollama", version="1.0", available=True, capabilities=[Capability.TEXT]
            )

        async def capabilities(self, model_name):
            return ["text-generation"]

        async def stream(self, model_name, messages, parameters):
            seen_prompts.append(list(messages))
            yield TextChunk(
                content="Acknowledged.", input_tokens=40, output_tokens=5, finish_reason="stop"
            )

        async def unload(self, model_name=None):
            pass

        async def stop(self):
            pass

        async def resources(self):
            return ResourceUsage()

    # Seed 10 completed turns into text_messages so prompt exceeds 80% of 1024 ctx.
    with store.db.connect() as conn, conn:
        for i in range(5):
            u_msg = MessageRecord(
                id=f"hist-u-{i}",
                conversation_id=conv.id,
                role="user",
                content=f"User task {i}: " + ("Long architectural requirements prose. " * 14),
                status="completed",
                created_at=timestamp(),
            )
            a_msg = MessageRecord(
                id=f"hist-a-{i}",
                conversation_id=conv.id,
                role="assistant",
                content=f"Assistant design {i}: fixed issue {i}. "
                + ("Detailed design decisions. " * 14),
                status="completed",
                created_at=timestamp(),
            )
            conn.execute(
                "INSERT INTO text_messages(id, conversation_id, record) VALUES(?,?,?)",
                (u_msg.id, conv.id, u_msg.model_dump_json()),
            )
            conn.execute(
                "INSERT INTO text_messages(id, conversation_id, record) VALUES(?,?,?)",
                (a_msg.id, conv.id, a_msg.model_dump_json()),
            )

    async def exercise():
        mgr = GenerationManager(
            store, models, {"ollama": CaptureEngine()}, hub, artifacts=artifacts
        )
        mgr.initialize()
        with hub.subscribe() as queue:
            rec1 = await mgr.submit(
                conv.id,
                GenerationRequest(
                    content="Continue with step 6.",
                    request_key="compact-chat-1",
                    model_id=model.id,
                    parameters=GenerationParameters(context_size=1024, max_tokens=128),
                ),
            )
            await mgr.tasks[rec1.id]
            assert mgr.record(rec1.id).state == "completed"

            # Verify rolling checkpoint persisted in SQLite
            saved = store.get_conversation_summary(conv.id)
            assert saved is not None
            assert COMPACTION_SUMMARY_HEADER in saved["context_summary"]

            # Verify prompt sent to engine was compacted far below 1024 tokens
            sent1 = seen_prompts[0]
            assert estimate_prompt_tokens(sent1) <= int(1024 * 0.80)
            assert COMPACTION_SUMMARY_HEADER in sent1[0].content

            # Verify context_compacted event emitted with before_pct > after_pct
            events = []
            while not queue.empty():
                events.append(queue.get_nowait())
            comp_events = [ev for ev in events if ev.type == "context_compacted"]
            assert len(comp_events) == 1
            assert comp_events[0].task["conversation_id"] == conv.id
            assert comp_events[0].task["compacted"] is True
            assert comp_events[0].task["before_pct"] > comp_events[0].task["after_pct"]

            # Turn 2 reuses the exact persisted system+summary prefix (KV cache friendly!)
            rec2 = await mgr.submit(
                conv.id,
                GenerationRequest(
                    content="One more quick tweak.",
                    request_key="compact-chat-2",
                    model_id=model.id,
                    parameters=GenerationParameters(context_size=1024, max_tokens=128),
                ),
            )
            await mgr.tasks[rec2.id]
            assert mgr.record(rec2.id).state == "completed"
            assert seen_prompts[1][0].content == seen_prompts[0][0].content
        await mgr.close()

    asyncio.run(exercise())


def test_agent_pipeline_uses_auto_compaction_and_emits_event(tmp_path):
    cfg = RuntimeConfig(data_dir=tmp_path / "agent-data", ollama_enabled=False)
    db = Database(cfg.data_dir / "omnicore.sqlite3")
    db.initialize()
    hub = EventHub()
    seen_agent_messages: list[list[dict]] = []

    class AgentMockEngine:
        id = "ollama"
        name = "Mock"

        async def probe(self):
            return BackendInfo(
                id="ollama", version="1.0", available=True, capabilities=[Capability.TEXT]
            )

        async def capabilities(self, model_name):
            return ["text-generation"]

        async def stream(self, model_name, messages, parameters):
            seen_agent_messages.append([{"role": m.role, "content": m.content} for m in messages])
            yield TextChunk(
                content='{"kind":"final","text":"Agent finished cleanly."}',
                input_tokens=50,
                output_tokens=12,
                finish_reason="stop",
            )

        async def unload(self, model_name=None):
            pass

        async def stop(self):
            pass

        async def resources(self):
            return ResourceUsage()

    service = TextService(db, cfg, hub)
    service.engines["ollama"] = AgentMockEngine()
    service.initialize()
    model = service.store.add_model(
        backend="ollama",
        location="mock-agent-model",
        name="Mock Agent",
        size_bytes=1024,
        format="Ollama",
    )
    conv = service.history.create(title="Bloated Agent Chat", model_id=model.id)
    service.store.save_job(
        "agent-settings",
        conv.id,
        AgentSettings(mode="agent", access_mode="locked", max_steps=3).model_dump(),
    )

    # Seed long history exceeding 80% of a 2048-token agent context window
    with service.store.db.connect() as conn, conn:
        for i in range(6):
            u_msg = MessageRecord(
                id=f"ag-u-{i}",
                conversation_id=conv.id,
                role="user",
                content=f"Agent step goal {i}: " + ("Long module architecture description. " * 20),
                status="completed",
                created_at=timestamp(),
            )
            a_msg = MessageRecord(
                id=f"ag-a-{i}",
                conversation_id=conv.id,
                role="assistant",
                content=f"Agent decision {i}: fixed parser error {i}. "
                + ("Implementation log. " * 20),
                status="completed",
                created_at=timestamp(),
            )
            conn.execute(
                "INSERT INTO text_messages(id, conversation_id, record) VALUES(?,?,?)",
                (u_msg.id, conv.id, u_msg.model_dump_json()),
            )
            conn.execute(
                "INSERT INTO text_messages(id, conversation_id, record) VALUES(?,?,?)",
                (a_msg.id, conv.id, a_msg.model_dump_json()),
            )

    async def exercise():
        agents: Agents = service.agents
        with hub.subscribe() as queue:
            started = await agents.submit(
                conv.id,
                AgentRequest(
                    content="Finish the refactor now.",
                    model_id=model.id,
                    parameters=GenerationParameters(context_size=2048, max_tokens=256),
                ),
            )
            task = agents.tasks.get(started["id"])
            if task is not None:
                await task
            final_rec = agents.record(started["id"])
            assert final_rec["state"] == "completed"
            assert final_rec.get("compaction", {}).get("compacted") is True

            # Checkpoint persisted in SQLite and header included in system prompt sent to model
            saved = service.store.get_conversation_summary(conv.id)
            assert saved is not None
            assert COMPACTION_SUMMARY_HEADER in saved["context_summary"]
            assert seen_agent_messages
            assert COMPACTION_SUMMARY_HEADER in seen_agent_messages[0][0]["content"]

            events = []
            while not queue.empty():
                events.append(queue.get_nowait())
            comp_events = [ev for ev in events if ev.type == "context_compacted"]
            assert len(comp_events) >= 1
            assert comp_events[0].task["source"] == "agent"
            assert comp_events[0].task["before_pct"] > comp_events[0].task["after_pct"]
        await agents.close()
        await service.generations.close()

    asyncio.run(exercise())


def test_clamp_max_tokens_and_output_reserve_trigger(tmp_path):
    # 1) Direct max_tokens clamping prevents prompt_tokens + max_tokens > active_n_ctx
    large_msg = [TextMessage(role="user", content="x" * (23_200 * 4))]  # ~23,206 tokens
    params = GenerationParameters(context_size=32768, max_tokens=16384)
    clamped = clamp_max_tokens_for_context(large_msg, params, 32768)
    prompt_tok = estimate_prompt_tokens(large_msg)
    assert clamped.max_tokens is not None
    assert clamped.max_tokens >= 512
    assert clamped.max_tokens <= 32768 - prompt_tok - 256
    assert prompt_tok + clamped.max_tokens <= 32768

    # Unlimited (None / -1) is also clamped concretely within remaining headroom
    unlimited = clamp_max_tokens_for_context(
        large_msg, GenerationParameters(context_size=32768, max_tokens=None), 32768
    )
    assert unlimited.max_tokens is not None
    assert prompt_tok + unlimited.max_tokens <= 32768

    # Explicit small max_tokens stays untouched
    small = clamp_max_tokens_for_context(
        [TextMessage(role="user", content="hi")],
        GenerationParameters(context_size=32768, max_tokens=128),
        32768,
    )
    assert small.max_tokens == 128

    # 2) Output-reserve trigger: on n_ctx=12288, prompt at 55% (~6750 tok) + 4096 > 12288 * 0.85
    # triggers compaction even below the 60% soft threshold.
    _, _, artifacts, _, conv = _setup_text_stack(tmp_path)
    entries = []
    for i in range(6):
        entries.append((f"u{i}", TextMessage(role="user", content=f"Task {i}: " + ("word " * 430))))
        entries.append(
            (f"a{i}", TextMessage(role="assistant", content=f"Reply {i}: " + ("info " * 430)))
        )
    raw_tok = estimate_prompt_tokens([m for _, m in entries])
    # Choose context_limit where raw_tok is ~55% (< 60%) but raw_tok + 4096 > context_limit * 0.85
    ctx_limit = int(raw_tok / 0.55)
    assert raw_tok / ctx_limit < 0.60
    assert raw_tok + 4096 > ctx_limit * 0.85
    res = auto_compact_conversation_messages(
        None, entries, context_limit=ctx_limit, artifacts=artifacts.list(conv.id)
    )
    assert res.compacted is True
    assert res.after_tokens < res.before_tokens


def test_strata_70pct_continue_generation_compacts_and_clamps_max_tokens(tmp_path):
    """Regression: ~70% context on Strata (n_ctx=32768) must compact & clamp max_tokens."""
    _, store, artifacts, _, conv = _setup_text_stack(tmp_path)
    models = ModelManager(store, FilePolicy((tmp_path / "models",)))
    model = store.add_model(
        backend="strata",
        location="Qwen4-35B-A3B",
        name="Qwen4 Strata",
        size_bytes=1024,
        format="Strata",
        metadata={"context_length": 32768},
    )
    hub = EventHub()
    observed: list[tuple[list[TextMessage], GenerationParameters]] = []

    class StrictStrataEngine:
        id = "strata"
        is_running = True
        context_size = 32768
        execution_device = "CUDA0"

        async def probe(self):
            return BackendInfo(
                id="strata", version="1.0", available=True, capabilities=[Capability.TEXT]
            )

        async def capabilities(self, model_name):
            return ["text-generation"]

        async def stream(self, model_name, messages, parameters):
            observed.append((list(messages), parameters))
            prompt_tok = estimate_prompt_tokens(messages)
            assert parameters.max_tokens is not None and parameters.max_tokens > 0
            # Simulate Strata rejecting prompt_tokens + max_tokens > n_ctx
            assert prompt_tok + parameters.max_tokens <= self.context_size, (
                f"context_limit_exceeded: {prompt_tok} + {parameters.max_tokens} "
                f"> {self.context_size}"
            )
            yield TextChunk(
                content="Continued cleanly.",
                input_tokens=prompt_tok,
                output_tokens=16,
                finish_reason="stop",
            )

        async def unload(self, model_name=None):
            pass

        async def stop(self):
            pass

        async def resources(self):
            return ResourceUsage()

    # Seed 16 completed messages totaling ~23,000 tokens (~70.2% of 32,768)
    with store.db.connect() as conn, conn:
        for i in range(8):
            u_msg = MessageRecord(
                id=f"s70-u-{i}",
                conversation_id=conv.id,
                role="user",
                content=f"Feature step {i}: "
                + ("Modular architecture specification prose. " * 140),
                status="completed",
                created_at=timestamp(),
            )
            a_msg = MessageRecord(
                id=f"s70-a-{i}",
                conversation_id=conv.id,
                role="assistant",
                content=f"Implemented step {i}: " + ("Detailed engineering decision notes. " * 140),
                status="completed",
                created_at=timestamp(),
            )
            conn.execute(
                "INSERT INTO text_messages(id, conversation_id, record) VALUES(?,?,?)",
                (u_msg.id, conv.id, u_msg.model_dump_json()),
            )
            conn.execute(
                "INSERT INTO text_messages(id, conversation_id, record) VALUES(?,?,?)",
                (a_msg.id, conv.id, a_msg.model_dump_json()),
            )

    async def exercise():
        mgr = GenerationManager(
            store, models, {"strata": StrictStrataEngine()}, hub, artifacts=artifacts
        )
        mgr.initialize()
        with hub.subscribe() as queue:
            # User clicks "Continue generation" with large max_tokens=32768 at ~70% context
            rec = await mgr.submit(
                conv.id,
                GenerationRequest(
                    content="Continue generation from where you left off.",
                    request_key="strata-70pct-continue",
                    model_id=model.id,
                    parameters=GenerationParameters(context_size=32768, max_tokens=32768),
                ),
            )
            await mgr.tasks[rec.id]
            final = mgr.record(rec.id)
            assert final.state == "completed"
            assert final.content == "Continued cleanly."

            # Verify compaction fired at ~70% and brought prompt well below 35-40%
            sent_msgs, sent_params = observed[0]
            sent_prompt_tokens = estimate_prompt_tokens(sent_msgs)
            assert sent_prompt_tokens <= int(32768 * 0.40)
            assert sent_params.max_tokens is not None
            assert sent_prompt_tokens + sent_params.max_tokens <= 32768
            assert sent_params.max_tokens <= 32768 - sent_prompt_tokens - 256
            # Saved user preference on record.parameters is not overwritten by clamping
            assert final.parameters.max_tokens == 32768

            events = []
            while not queue.empty():
                events.append(queue.get_nowait())
            comp_events = [ev for ev in events if ev.type == "context_compacted"]
            assert len(comp_events) == 1
            assert 65 <= comp_events[0].task["before_pct"] <= 75
            assert comp_events[0].task["after_pct"] <= 40
        await mgr.close()

    asyncio.run(exercise())
