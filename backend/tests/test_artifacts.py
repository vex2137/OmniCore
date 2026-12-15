"""Unit and integration tests for stateful Code Artifacts, diff/patch engine, and compaction."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from omnicore.agents.protocol import ToolCall
from omnicore.agents.tools import schemas as agent_tool_schemas
from omnicore.app import create_app
from omnicore.config import RuntimeConfig
from omnicore.database import Database
from omnicore.events import EventHub
from omnicore.schemas import BackendInfo, Capability, ResourceUsage
from omnicore.text.artifacts import (
    ArtifactEdit,
    ArtifactPatchRequest,
    ArtifactStore,
    process_artifact_directives,
)
from omnicore.text.context import (
    build_artifacts_system_prompt,
    compact_messages_with_artifacts,
    extract_artifact_mentions,
)
from omnicore.text.conversations import Conversations
from omnicore.text.generation import GenerationManager, GenerationRequest
from omnicore.text.models import FilePolicy, ModelManager
from omnicore.text.store import TextStore
from omnicore.text.types import TextChunk, TextError, TextMessage


def _setup_store(tmp_path):
    db = Database(tmp_path / "artifacts.sqlite3")
    db.initialize()
    text_store = TextStore(db)
    text_store.initialize()
    artifacts = ArtifactStore(db)
    artifacts.initialize()
    conv = Conversations(text_store).create(title="Artifact Chat")
    return db, text_store, artifacts, conv


def test_artifact_store_crud_versions_and_validation(tmp_path):
    _, _, store, conv = _setup_store(tmp_path)

    v1 = store.create_or_update(
        conv.id,
        "game.html",
        "<!doctype html>\n<html>\n<body>\n<h1>Pong</h1>\n</body>\n</html>\n",
    )
    assert v1.id.startswith("art_")
    assert v1.filename == "game.html"
    assert v1.language == "html"
    assert v1.version == 1
    assert v1.line_count == 6
    assert v1.added_lines == 6 and v1.removed_lines == 0
    assert len(v1.versions) == 1

    # Overwriting same filename increments version and keeps v1 snapshot.
    v2 = store.create_or_update(
        conv.id,
        "game.html",
        (
            "<!doctype html>\n<html>\n<body>\n<h1>Super Pong</h1>\n"
            "<canvas id='c'></canvas>\n</body>\n</html>\n"
        ),
        summary="Add canvas",
    )
    assert v2.id == v1.id
    assert v2.version == 2
    assert v2.line_count == 7
    assert v2.added_lines == 2 and v2.removed_lines == 1
    assert [ver.version for ver in v2.versions] == [1, 2]
    assert "<h1>Pong</h1>" in v2.versions[0].content
    assert "<canvas" in v2.versions[1].content

    # Default list omits content; include_content=True includes it.
    listed = store.list(conv.id)
    assert len(listed) == 1 and listed[0].content is None
    listed_full = store.list(conv.id, include_content=True)
    assert listed_full[0].content == v2.content

    # Path traversal and invalid filenames are rejected.
    with pytest.raises(TextError) as bad_path:
        store.create_or_update(conv.id, "../escape.py", "print(1)")
    assert bad_path.value.code == "invalid_artifact_filename"

    # Line-slice reading returns numbered lines.
    sliced = store.read_lines(conv.id, v2.id, start_line=3, end_line=5)
    assert sliced["total_lines"] == 7
    assert sliced["truncated"] is True
    assert "4: <h1>Super Pong</h1>" in sliced["content"]


def test_artifact_search_replace_and_unified_diff_patching(tmp_path):
    _, _, store, conv = _setup_store(tmp_path)

    v1 = store.create_or_update(
        conv.id,
        "main.rs",
        (
            "fn add(a: i32, b: i32) -> i32 {\n    a + b\n}\n\n"
            'fn main() {\n    println!("{}", add(1, 2));\n}\n'
        ),
    )
    assert v1.language == "rust"
    assert "add" in v1.outline and "main" in v1.outline

    # 1) Search/replace edit succeeds and increments to v2.
    v2 = store.patch(
        conv.id,
        v1.id,
        ArtifactPatchRequest(
            edits=[
                ArtifactEdit(
                    search='    println!("{}", add(1, 2));',
                    replace='    println!("sum={}", add(2, 3));',
                )
            ]
        ),
    )
    assert v2.version == 2
    assert "add(2, 3)" in v2.content
    assert v2.added_lines == 1 and v2.removed_lines == 1

    # 2) Mismatched search returns clear line hint.
    with pytest.raises(TextError) as mismatch:
        store.patch(
            conv.id,
            v1.id,
            ArtifactPatchRequest(edits=[ArtifactEdit(search="fn missing_fn() {}", replace="x")]),
        )
    assert mismatch.value.code == "artifact_patch_failed"
    assert "Closest line" in (mismatch.value.detail or "")

    # 3) Ambiguous search returns artifact_patch_ambiguous.
    with pytest.raises(TextError) as ambig:
        store.patch(
            conv.id,
            v1.id,
            ArtifactPatchRequest(edits=[ArtifactEdit(search="}", replace="};")]),
        )
    assert ambig.value.code == "artifact_patch_ambiguous"

    # 4) Unified diff patch succeeds and increments to v3.
    diff = (
        "--- a/main.rs\n"
        "+++ b/main.rs\n"
        "@@ -1,3 +1,4 @@\n"
        " fn add(a: i32, b: i32) -> i32 {\n"
        "+    // sum two ints\n"
        "     a + b\n"
        " }\n"
    )
    v3 = store.patch(conv.id, "main.rs", ArtifactPatchRequest(unified_diff=diff))
    assert v3.version == 3
    assert "// sum two ints" in v3.content
    assert v3.added_lines == 1 and v3.removed_lines == 0


def test_context_compaction_stubbing_and_system_index(tmp_path):
    _, _, store, conv = _setup_store(tmp_path)

    big_code = "\n".join(f"def step_{i}(x):\n    return x + {i}" for i in range(45))
    detail = store.create_or_update(conv.id, "llm_bench_suite.py", big_code)
    summaries = store.list(conv.id)

    messages = [
        TextMessage(role="user", content="Build a benchmark suite"),
        TextMessage(
            role="assistant",
            content=(
                f"Created file:\n[[artifact:{detail.id}|llm_bench_suite.py|v1|"
                f"{detail.line_count}|+{detail.line_count}|-0]]\n"
                f"```python\n{big_code}\n```"
            ),
        ),
        TextMessage(role="user", content="Now explain step_1"),
        TextMessage(role="assistant", content="Latest turn stays intact verbatim."),
        TextMessage(role="user", content="Update @artifact:llm_bench_suite.py to log latency"),
    ]

    compacted = compact_messages_with_artifacts(messages, summaries, preserve_recent_turns=1)
    # Older assistant turn had both marker AND huge fenced block replaced with compact stubs!
    older = compacted[1].content
    assert "def step_40" not in older
    assert f"[Artifact: llm_bench_suite.py (id={detail.id}, v1, {detail.line_count} lines)" in older
    assert len(older) < 400
    # Most recent assistant turn is untouched.
    assert compacted[3].content == "Latest turn stays intact verbatim."

    mentions = extract_artifact_mentions(messages[-1].content)
    assert mentions == ["llm_bench_suite.py"]

    sys_prompt = build_artifacts_system_prompt(summaries, mode="chat", referenced_details=[detail])
    assert "Active Code Artifacts" in sys_prompt
    assert f"id={detail.id}" in sys_prompt
    assert "<artifact_patch" in sys_prompt
    assert "Referenced Artifact Contents" in sys_prompt


def test_directive_parser_and_end_to_end_chat_compaction(tmp_path):
    db, text_store, artifacts, conv = _setup_store(tmp_path)
    models = ModelManager(text_store, FilePolicy((tmp_path,)))
    model = text_store.add_model(
        backend="ollama",
        location="qwen4-test",
        name="Qwen4 Test",
        size_bytes=1024,
        format="Ollama",
    )
    hub = EventHub()
    seen_prompts: list[list[TextMessage]] = []

    class DirectiveEngine:
        id = "ollama"

        def __init__(self):
            self.turn = 0

        async def probe(self):
            return BackendInfo(
                id="ollama", version="1.0", available=True, capabilities=[Capability.TEXT]
            )

        async def capabilities(self, model_name):
            return ["text-generation"]

        async def stream(self, model_name, messages, parameters):
            self.turn += 1
            seen_prompts.append(list(messages))
            if self.turn == 1:
                reply = (
                    "Here is your app:\n"
                    '<artifact_create filename="app.py" language="python">\n'
                    "def greet(name):\n"
                    '    return f"Hello {name}"\n'
                    "</artifact_create>\n"
                    "Done."
                )
            else:
                art = artifacts.list(conv.id)[0]
                reply = (
                    "Patched greeting:\n"
                    f'<artifact_patch id="{art.id}">\n'
                    "<<<SEARCH\n"
                    '    return f"Hello {name}"\n'
                    "===\n"
                    '    return f"Hi {name}!"\n'
                    ">>>\n"
                    "</artifact_patch>"
                )
            yield TextChunk(content=reply, input_tokens=20, output_tokens=30, finish_reason="stop")

        async def unload(self, model_name=None):
            pass

        async def stop(self):
            pass

        async def resources(self):
            return ResourceUsage()

    async def exercise():
        engine = DirectiveEngine()
        mgr = GenerationManager(text_store, models, {"ollama": engine}, hub, artifacts=artifacts)
        mgr.initialize()
        with hub.subscribe() as queue:
            rec1 = await mgr.submit(
                conv.id,
                GenerationRequest(
                    content="Create app.py", request_key="art-turn-1", model_id=model.id
                ),
            )
            await mgr.tasks[rec1.id]
            done1 = mgr.record(rec1.id)
            assert done1.state == "completed"
            assert "[[artifact:" in done1.content
            assert "<artifact_create" not in done1.content

            arts1 = artifacts.list(conv.id)
            assert len(arts1) == 1 and arts1[0].filename == "app.py" and arts1[0].version == 1

            rec2 = await mgr.submit(
                conv.id,
                GenerationRequest(
                    content="Update @artifact:app.py to say Hi",
                    request_key="art-turn-2",
                    model_id=model.id,
                ),
            )
            await mgr.tasks[rec2.id]
            done2 = mgr.record(rec2.id)
            assert done2.state == "completed"

            detail = artifacts.get(conv.id, "app.py")
            assert detail.version == 2
            assert 'return f"Hi {name}!"' in detail.content
            assert len(detail.versions) == 2

            # Turn 2 received Active Artifacts Index + @artifact:app.py in system prompt!
            sys_msg = seen_prompts[1][0]
            assert sys_msg.role == "system"
            assert "Active Code Artifacts" in sys_msg.content
            assert "Referenced Artifact Contents" in sys_msg.content

            events = []
            while not queue.empty():
                events.append(queue.get_nowait())
            art_events = [ev for ev in events if ev.type == "artifact_updated"]
            assert len(art_events) == 2
            assert art_events[0].task["action"] == "created"
            assert art_events[1].task["action"] == "patched"

    asyncio.run(exercise())


def test_artifacts_rest_api_and_agent_tools(tmp_path):
    app = create_app(RuntimeConfig(data_dir=tmp_path / "data", ollama_enabled=False))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        conv = client.post("/api/v1/text/conversations", json={"title": "API Artifacts"}).json()
        cid = conv["id"]

        # Create
        created = client.post(
            f"/api/v1/conversations/{cid}/artifacts",
            json={
                "filename": "counter.js",
                "language": "javascript",
                "content": "export function inc(x) {\n  return x + 1;\n}\n",
            },
        )
        assert created.status_code == 201
        art = created.json()
        aid = art["id"]
        assert art["version"] == 1 and art["line_count"] == 3

        # List (metadata only by default)
        listed = client.get(f"/api/v1/conversations/{cid}/artifacts")
        assert listed.status_code == 200
        assert len(listed.json()) == 1
        assert listed.json()[0]["content"] is None

        # Patch (search/replace)
        patched = client.patch(
            f"/api/v1/conversations/{cid}/artifacts/{aid}",
            json={"edits": [{"search": "return x + 1;", "replace": "return x + 2;"}]},
        )
        assert patched.status_code == 200
        assert patched.json()["version"] == 2
        assert "return x + 2;" in patched.json()["content"]
        assert len(patched.json()["versions"]) == 2

        # Patch failure returns 422 with detail
        bad = client.patch(
            f"/api/v1/conversations/{cid}/artifacts/{aid}",
            json={"edits": [{"search": "nonexistent line", "replace": "oops"}]},
        )
        assert bad.status_code == 422
        assert bad.json()["error"]["code"] == "artifact_patch_failed"

        # Get detail
        detail = client.get(f"/api/v1/conversations/{cid}/artifacts/{aid}")
        assert detail.status_code == 200
        assert len(detail.json()["versions"]) == 2

        # Agent tool schemas expose all 3 artifact tools
        tool_names = {s["function"]["name"] for s in agent_tool_schemas()}
        assert {"create_artifact", "read_artifact_lines", "patch_artifact"} <= tool_names

        # Execute agent artifact tools directly via Agents.execute()
        agents = app.state.text.agents
        dummy_record = {
            "id": "run-test-art",
            "conversation_id": cid,
            "state": "running",
            "plan": [],
            "steps": [],
            "web_access": False,
        }
        import threading

        cancelled = threading.Event()
        read_res = asyncio.run(
            agents.execute(
                dummy_record,
                ToolCall(
                    kind="tool",
                    name="read_artifact_lines",
                    arguments={"artifact_id": aid, "start_line": 1, "end_line": 10},
                ),
                cancelled,
            )
        )
        assert read_res["version"] == 2
        assert "2:   return x + 2;" in read_res["content"]

        patch_res = asyncio.run(
            agents.execute(
                dummy_record,
                ToolCall(
                    kind="tool",
                    name="patch_artifact",
                    arguments={
                        "artifact_id": aid,
                        "edits": [{"search": "return x + 2;", "replace": "return x + 10;"}],
                    },
                ),
                cancelled,
            )
        )
        assert patch_res["version"] == 3

        # Delete
        deleted = client.delete(f"/api/v1/conversations/{cid}/artifacts/{aid}")
        assert deleted.status_code == 200
        assert client.get(f"/api/v1/conversations/{cid}/artifacts").json() == []

        # Unknown conversation -> 404
        assert client.get("/api/v1/conversations/nonexistent/artifacts").status_code == 404


def test_process_artifact_directives_handles_patch_failure_gracefully(tmp_path):
    _, _, store, conv = _setup_store(tmp_path)
    store.create_or_update(conv.id, "notes.py", "a = 1\n")
    text = (
        '<artifact_patch id="notes.py">\n<<<SEARCH\nz = 999\n===\nz = 1000\n>>>\n</artifact_patch>'
    )
    rewritten, outcomes = process_artifact_directives(store, conv.id, text)
    assert len(outcomes) == 1 and outcomes[0].action == "failed"
    assert "Artifact patch failed" in rewritten


def test_claude_style_artifact_alias_parsing_version_reuse_and_compaction(tmp_path):
    _, _, store, conv = _setup_store(tmp_path)

    # 1) First turn emits Claude-style <artifact identifier="..." type="text/html" title="...">
    html_v1 = (
        "<!doctype html>\n<html>\n<body>\n<h1>Void Drifter</h1>\n"
        "<canvas id='game'></canvas>\n</body>\n</html>"
    )
    turn1_raw = (
        "Here is the game:\n"
        '<artifact identifier="void-drifter" type="text/html" title="Void Drifter">\n'
        f"{html_v1}\n"
        "</artifact>\n"
        "Enjoy!"
    )
    rewritten1, outcomes1 = process_artifact_directives(store, conv.id, turn1_raw)
    assert len(outcomes1) == 1
    assert outcomes1[0].action == "created"
    assert outcomes1[0].artifact is not None
    assert outcomes1[0].artifact.filename == "void-drifter.html"
    assert outcomes1[0].artifact.language == "html"
    assert outcomes1[0].artifact.version == 1
    assert "<artifact" not in rewritten1
    assert "[[artifact:" in rewritten1

    # 2) Follow-up turn uses identifier="void-drifter-v2" -> reuses existing artifact as v2!
    html_v2 = (
        "<!doctype html>\n<html>\n<body>\n<h1>Void Drifter v2</h1>\n"
        "<canvas id='game'></canvas>\n<script>console.log('ready');</script>\n</body>\n</html>"
    )
    turn2_raw = (
        '<artifact identifier="void-drifter-v2" type="text/html" title="Void Drifter v2">\n'
        f"{html_v2}\n"
        "</artifact>"
    )
    rewritten2, outcomes2 = process_artifact_directives(store, conv.id, turn2_raw)
    assert len(outcomes2) == 1
    assert outcomes2[0].action == "patched"
    assert outcomes2[0].artifact is not None
    assert outcomes2[0].artifact.id == outcomes1[0].artifact.id
    assert outcomes2[0].artifact.filename == "void-drifter.html"
    assert outcomes2[0].artifact.version == 2
    assert len(store.list(conv.id)) == 1
    assert len(store.get(conv.id, outcomes1[0].artifact.id).versions) == 2
    assert "[[artifact:" in rewritten2

    # 3) Standalone identifier="void-drifter-v2" in a fresh chat maps to void-drifter-v2.html
    conv2 = Conversations(TextStore(store.db)).create(title="Fresh Chat")
    fresh_raw = (
        '<artifact identifier="void-drifter-v2" type="text/html" title="Void Drifter">\n'
        f"{html_v2}\n"
        "</artifact>"
    )
    _, outcomes_fresh = process_artifact_directives(store, conv2.id, fresh_raw)
    assert outcomes_fresh[0].artifact is not None
    assert outcomes_fresh[0].artifact.filename == "void-drifter-v2.html"
    assert outcomes_fresh[0].artifact.language == "html"

    # 4) MIME type mapping for application/python and text/rust
    py_raw = (
        '<artifact identifier="bench_runner" type="application/python" title="Bench">\n'
        "def run():\n    return 42\n"
        "</artifact>\n"
        '<artifact identifier="core_lib" type="text/rust" title="Core">\n'
        "pub fn ok() -> bool { true }\n"
        "</artifact>"
    )
    _, py_outcomes = process_artifact_directives(store, conv2.id, py_raw)
    assert [o.artifact.filename for o in py_outcomes] == ["bench_runner.py", "core_lib.rs"]
    assert [o.artifact.language for o in py_outcomes] == ["python", "rust"]

    # 5) compact_messages_with_artifacts compacts raw historical <artifact ...> tags into stubs!
    summaries = store.list(conv.id)
    big_html = "<div>\n" + "\n".join(f"  <p>Line {i}</p>" for i in range(60)) + "\n</div>"
    messages = [
        TextMessage(role="user", content="Create Void Drifter"),
        TextMessage(
            role="assistant",
            content=(
                'Built it:\n<artifact identifier="void-drifter-v2" type="text/html" '
                f'title="Void Drifter">\n{big_html}\n</artifact>'
            ),
        ),
        TextMessage(role="user", content="Add sound"),
        TextMessage(role="assistant", content="Latest turn preserved."),
        TextMessage(role="user", content="Add score HUD"),
    ]
    compacted = compact_messages_with_artifacts(messages, summaries, preserve_recent_turns=1)
    assert "<artifact" not in compacted[1].content
    assert "Line 50" not in compacted[1].content
    assert (
        f"[Artifact: void-drifter.html (id={outcomes1[0].artifact.id}, v2, " in compacted[1].content
    )
    assert compacted[3].content == "Latest turn preserved."


def test_patch_first_system_guidance_and_create_rewrite_guard(tmp_path):
    _, _, store, conv = _setup_store(tmp_path)
    art = store.create_or_update(
        conv.id,
        "index.html",
        "<!doctype html>\n<html><body><h1>Game</h1></body></html>\n",
        language="html",
    )
    summaries = store.list(conv.id)

    # Chat mode enforces strict patch-only edits + modular multi-file guidance
    chat_prompt = build_artifacts_system_prompt(summaries, mode="chat")
    assert "DO NOT output a full `<artifact>` or `<artifact_create>` rewrite" in chat_prompt
    assert '<artifact_patch id="art_id">' in chat_prompt
    assert "<<<SEARCH" in chat_prompt
    assert "physics.js" in chat_prompt and "render.js" in chat_prompt

    # Agent mode enforces read_artifact_lines + patch_artifact + modular split
    agent_prompt = build_artifacts_system_prompt(summaries, mode="agent")
    assert (
        "DO NOT output a full `<artifact>`, `<artifact_create>`, or `create_artifact`"
        in agent_prompt
    )
    assert "read_artifact_lines" in agent_prompt
    assert "patch_artifact" in agent_prompt
    assert "2-3 lines" in agent_prompt

    # Large-output guard: if model still emits <artifact_create> matching an existing filename/stem,
    # it versions cleanly into v2 and compacts into an inline [[artifact:...]] marker.
    rewrite_text = (
        "Rebuilt file:\n"
        '<artifact_create filename="index-v2.html" language="html">\n'
        "<!doctype html>\n<html><body><h1>Game v2</h1></body></html>\n"
        "</artifact_create>"
    )
    rewritten, outcomes = process_artifact_directives(store, conv.id, rewrite_text)
    assert len(outcomes) == 1
    assert outcomes[0].action == "patched"
    assert outcomes[0].artifact is not None
    assert outcomes[0].artifact.id == art.id
    assert outcomes[0].artifact.filename == "index.html"
    assert outcomes[0].artifact.version == 2
    assert "<artifact_create" not in rewritten
    assert "[[artifact:" in rewritten
    assert len(store.list(conv.id)) == 1


def test_empty_chat_prompt_guides_artifact_creation_and_fences_auto_capture(tmp_path):
    _, _, store, conv = _setup_store(tmp_path)

    # Even with zero existing artifacts, Chat mode emits concise artifact creation guidance.
    chat_hint = build_artifacts_system_prompt([], mode="chat")
    assert "<artifact_create" in chat_hint

    # Tiny 2-line shell snippet without filename is NOT auto-captured as spam.
    tiny = "Run this:\n```bash\npip install omnicore\n```\n"
    rewritten_tiny, outcomes_tiny = process_artifact_directives(
        store, conv.id, tiny, auto_capture_fences=True
    )
    assert rewritten_tiny == tiny
    assert outcomes_tiny == []

    # Explicit filename fence + HTML doc + substantial markdown plan are auto-captured
    # non-destructively while keeping chat markdown readable.
    rich_reply = (
        "Here is the script and plan:\n\n"
        "```python:hello.py\n"
        "def hello(name: str) -> str:\n"
        '    return f"Hello {name}"\n\n'
        'if __name__ == "__main__":\n'
        '    print(hello("world"))\n'
        "```\n\n"
        "```html\n"
        "<!doctype html>\n"
        "<html>\n"
        "<body>\n"
        "<h1>Demo</h1>\n"
        "</body>\n"
        "</html>\n"
        "```\n\n"
        "```markdown\n"
        + "\n".join(f"- Step {i}: implement item {i}" for i in range(1, 14))
        + "\n```\n"
    )
    rewritten, outcomes = process_artifact_directives(
        store, conv.id, rich_reply, auto_capture_fences=True
    )
    assert rewritten == rich_reply
    names = [o.artifact.filename for o in outcomes if o.artifact is not None]
    assert "hello.py" in names
    assert "index.html" in names
    assert "plan.md" in names
    stored_names = {a.filename for a in store.list(conv.id)}
    assert {"hello.py", "index.html", "plan.md"} <= stored_names


def test_agent_final_response_captures_artifacts_and_publishes_events(tmp_path):
    from omnicore.agents.service import AgentRequest, AgentSettings

    cfg = RuntimeConfig(data_dir=tmp_path / "data", ollama_enabled=False)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(cfg)
    service = app.state.text
    service.store.db.initialize()
    service.store.initialize()
    service.artifacts.initialize()
    model = service.store.add_model(
        backend="ollama",
        location="agent-art-model",
        name="Agent Art Model",
        size_bytes=1024,
        format="Ollama",
    )
    conv = service.history.create(title="Agent Art Chat", model_id=model.id)
    service.store.save_job(
        "agent-settings",
        conv.id,
        AgentSettings(mode="agent", access_mode="full_access", protocol="structured").model_dump(),
    )

    class FinalArtifactEngine:
        id = "ollama"

        async def probe(self):
            return BackendInfo(
                id="ollama", version="1.0", available=True, capabilities=[Capability.TEXT]
            )

        async def capabilities(self, _model):
            return ["text-generation"]

        async def stream(self, _model, _messages, _params):
            yield TextChunk(
                content=(
                    "Here is the generated widget:\n"
                    '<artifact_create filename="widget.html" language="html">\n'
                    "<!doctype html>\n<html><body><p>Widget</p></body></html>\n"
                    "</artifact_create>"
                ),
                input_tokens=15,
                output_tokens=20,
                finish_reason="stop",
            )

        async def unload(self, _model=None):
            pass

        async def stop(self):
            pass

        async def resources(self):
            return ResourceUsage()

    service.engines["ollama"] = FinalArtifactEngine()
    agents = service.agents

    async def exercise():
        with service.hub.subscribe() as queue:
            rec = await agents.submit(
                conv.id, AgentRequest(content="Create a widget", model_id=model.id)
            )
            await agents.tasks[rec["id"]]
            done = agents.record(rec["id"])
            assert done["state"] == "completed"
            arts = service.artifacts.list(conv.id)
            assert len(arts) == 1
            assert arts[0].filename == "widget.html"
            msgs = service.history.messages(conv.id)
            assert "[[artifact:" in msgs[-1].content
            events = []
            while not queue.empty():
                events.append(queue.get_nowait())
            assert any(e.type == "artifact_updated" for e in events)
        await agents.close()
        await service.generations.close()

    asyncio.run(exercise())
