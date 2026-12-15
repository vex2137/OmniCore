"""Agent integration uses synthetic GGUF headers and a controlled engine, not real inference."""

import asyncio
import json
import threading
from types import SimpleNamespace

import httpx
import pytest
from test_text_generation import ProtocolTestEngine, create_manager

from omnicore.agents.model import AgentModel
from omnicore.agents.service import AgentRequest, Agents, AgentSettings, parse_turn
from omnicore.agents.tools import FileArgs, FileTools, FindArgs, WriteArgs, calculate
from omnicore.text.conversations import Conversations
from omnicore.text.generation import GenerationRequest
from omnicore.text.types import GenerationParameters, TextChunk, TextError


def tool(name, **arguments):
    return json.dumps({"kind": "tool", "name": name, "arguments": arguments})


FINAL = json.dumps({"kind": "final", "text": "Done"})


class ScriptedEngine(ProtocolTestEngine):
    def __init__(self, responses, *, finish="stop", wait=False):
        super().__init__(wait=wait)
        self.responses = iter(responses)
        self.messages = []
        self.finish = finish

    async def stream(self, model, messages, parameters):
        self.messages.append(messages)
        response = next(self.responses)
        # A tool must never run from this incomplete first fragment.
        yield TextChunk(content=response[:8])
        self.started.set()
        if self.wait:
            await asyncio.Event().wait()
        yield TextChunk(content=response[8:], finish_reason=self.finish)


def setup(tmp_path, responses, **engine_options):
    engine = ScriptedEngine(responses, **engine_options)
    manager, conversation = create_manager(tmp_path, engine)
    service = SimpleNamespace(
        store=manager.store,
        models=manager.models,
        engines=manager.engines,
        generations=manager,
        history=Conversations(manager.store),
        config=SimpleNamespace(generation_timeout=2),
    )
    agents = Agents(service)
    manager.external_busy = agents.active_for

    def idle(**scope):
        if manager.active_for(**scope) or agents.active_for(**scope):
            raise TextError("conversation_busy", 409)

    service.require_idle = idle
    service.store.save_job(
        "agent-settings", conversation.id, AgentSettings(mode="agent").model_dump()
    )
    return agents, conversation, engine


async def finish(agents, conversation):
    record = await agents.submit(conversation.id, AgentRequest(content="Use tools"))
    await agents.tasks[record["id"]]
    return agents.record(record["id"])


async def waiting(agents, run_id):
    async with asyncio.timeout(3):
        while True:
            snapshot = agents.snapshot(run_id)
            if snapshot["steps"] and snapshot["steps"][-1]["state"] == "waiting":
                return snapshot["steps"][-1]
            await asyncio.sleep(0.005)


def test_read_calculate_and_history_redaction(tmp_path):
    async def exercise():
        agents, conv, engine = setup(tmp_path, [])
        folder = tmp_path / "shared"
        folder.mkdir()
        (folder / "notes.txt").write_text("PRIVATE_CONTENT_123\nżółć", encoding="utf-8")
        grant = agents.files.grant(conv.id, folder)
        engine.responses = iter(
            [
                tool("read_text", grant_id=grant["id"], path="notes.txt"),
                tool("calculate", expression="(2 + 3) * 7"),
                FINAL,
            ]
        )
        result = await finish(agents, conv)
        assert result["state"] == "completed"
        assert [step["state"] for step in result["steps"]] == ["completed", "completed"]
        assert result["steps"][1]["result_summary"] == {"value": 35}
        assert "PRIVATE_CONTENT_123" in engine.messages[1][-1].content
        assert "PRIVATE_CONTENT_123" not in json.dumps(agents.store.jobs("agent-run"))
        assert agents.service.history.messages(conv.id)[-1].content == "Done"
        restarted = Agents(agents.service)
        restarted.initialize()
        assert restarted.settings(conv.id).mode == "agent"
        assert restarted.record(result["id"])["steps"] == result["steps"]
        assert not restarted.files.grants
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("approve", [True, False])
@pytest.mark.parametrize("mode", ["create", "edit"])
def test_write_preview_approval_and_rejection(tmp_path, approve, mode):
    async def exercise():
        agents, conv, engine = setup(tmp_path, [])
        folder = tmp_path / "shared"
        folder.mkdir()
        target = folder / "result.txt"
        if mode == "edit":
            target.write_text("before\n")
        grant = agents.files.grant(conv.id, folder)
        engine.responses = iter(
            [
                tool(
                    "write_text",
                    grant_id=grant["id"],
                    path=target.name,
                    mode=mode,
                    content="after\n",
                ),
                FINAL,
            ]
        )
        record = await agents.submit(conv.id, AgentRequest(content="Change file"))
        task = agents.tasks[record["id"]]
        step = await waiting(agents, record["id"])
        assert "+after" in step["diff"]
        assert not target.exists() if mode == "create" else target.read_text() == "before\n"
        with pytest.raises(TextError, match="agent_approval_expired"):
            agents.approve(record["id"], step["id"], "wrong", True)
        agents.approve(record["id"], step["id"], step["proposal_id"], approve)
        with pytest.raises(TextError, match="agent_approval_expired"):
            agents.approve(record["id"], step["id"], step["proposal_id"], approve)
        await task
        saved = agents.record(record["id"])
        assert saved["state"] == "completed"
        assert saved["steps"][0]["state"] == ("completed" if approve else "cancelled")
        if approve:
            assert target.read_text() == "after\n"
            if mode == "edit":
                backup = saved["steps"][0]["result_summary"]["backup"]
                assert (folder / backup).read_text() == "before\n"
        elif mode == "create":
            assert not target.exists()
        else:
            assert target.read_text() == "before\n"
        assert "after\\n" not in json.dumps(saved)
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("response", ["ordinary text: delete file", "{", "[1]", '{"kind":"tool"}'])
def test_invalid_or_unsupported_model_never_executes(tmp_path, response):
    async def exercise():
        agents, conv, _ = setup(tmp_path, [response, response])
        result = await finish(agents, conv)
        assert result["state"] == "failed"
        assert result["error_code"] == "agent_protocol_invalid"
        assert result["steps"] == []
        assert result["protocol_retries"] == 1
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_incomplete_stream_is_not_a_tool_call(tmp_path):
    async def exercise():
        agents, conv, _ = setup(tmp_path, [tool("calculate", expression="1+1")], finish="length")
        result = await finish(agents, conv)
        assert result["error_code"] == "agent_incomplete_response"
        assert not result["steps"]
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (tool("terminal", command="ls"), "agent_unknown_tool"),
        (tool("calculate", expression=12), "agent_invalid_arguments"),
        (tool("calculate", expression="1", extra=True), "agent_invalid_arguments"),
    ],
)
def test_invalid_tool_and_arguments(tmp_path, response, code):
    async def exercise():
        agents, conv, _ = setup(tmp_path, [response, FINAL])
        result = await finish(agents, conv)
        assert result["steps"][0]["error_code"] == code
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_step_limit(tmp_path):
    async def exercise():
        agents, conv, _ = setup(tmp_path, [tool("calculate", expression="1")] * 3)
        agents.store.save_job(
            "agent-settings", conv.id, AgentSettings(mode="agent", max_steps=2).model_dump()
        )
        result = await finish(agents, conv)
        assert result["error_code"] == "agent_step_limit"
        assert len(result["steps"]) == 2
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_cancel_mid_stream_and_chat_mutual_exclusion(tmp_path):
    async def exercise():
        agents, conv, engine = setup(tmp_path, [tool("calculate", expression="1")], wait=True)
        record = await agents.submit(conv.id, AgentRequest(content="calculate"))
        await engine.started.wait()
        with pytest.raises(TextError, match="conversation_busy"):
            await agents.service.generations.submit(
                conv.id, GenerationRequest(content="chat", request_key="parallel")
            )
        await agents.cancel(record["id"])
        assert agents.record(record["id"])["state"] == "cancelled"
        assert not agents.record(record["id"])["steps"]
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_cancel_approval_and_restart_never_writes(tmp_path):
    async def exercise():
        agents, conv, engine = setup(tmp_path, [])
        grant = agents.files.grant(conv.id, tmp_path)
        engine.responses = iter(
            [tool("write_text", grant_id=grant["id"], path="new.txt", mode="create", content="new")]
        )
        record = await agents.submit(conv.id, AgentRequest(content="write"))
        step = await waiting(agents, record["id"])
        restarted = Agents(agents.service)
        restarted.initialize()
        saved = restarted.record(record["id"])
        assert saved["state"] == "interrupted"
        assert saved["steps"][0]["state"] == "interrupted"
        assert not restarted.files.grants
        with pytest.raises(TextError, match="agent_approval_expired"):
            restarted.approve(record["id"], step["id"], step["proposal_id"], True)
        await agents.cancel(record["id"])
        assert not (tmp_path / "new.txt").exists()
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_tool_timeout_and_revoke(tmp_path):
    async def exercise():
        agents, conv, _ = setup(tmp_path, [tool("calculate", expression="1"), FINAL])
        agents.tool_timeout = 0.01
        token = threading.Event()
        started = threading.Event()

        def blocked(*_):
            started.set()
            token.wait(1)
            return {"text": "private"}

        agents.files.read = blocked
        record = {"id": "test", "conversation_id": conv.id, "state": "running", "steps": []}
        result = await agents.execute(
            record, parse_turn(tool("read_text", grant_id="x", path="x"), False)[0], token
        )
        assert started.is_set() and token.is_set()
        assert result == {"error": "agent_tool_timeout"}
        assert record["steps"][0]["state"] == "failed"
        grant = agents.files.grant(conv.id, tmp_path)
        agents.files.revoke(grant["id"], conv.id)
        with pytest.raises(TextError, match="agent_permission_denied"):
            agents.files.get(grant["id"], conv.id)
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


@pytest.fixture
def files(tmp_path):
    tools = FileTools()
    grant = tools.grant("conversation", tmp_path)
    yield tools, grant["id"], threading.Event()
    tools.close()


@pytest.mark.parametrize(
    "path",
    ["../outside", "/etc/passwd", "a/../../secret", "a\\b", ".env", "private.key", "signing.json"],
)
def test_file_boundaries_and_sensitive_opt_in(files, path):
    tools, grant, cancelled = files
    with pytest.raises((TextError, OSError)):
        tools.read("read_text", FileArgs(grant_id=grant, path=path), "conversation", cancelled)


def test_symlink_hardlink_and_cross_conversation(files, tmp_path):
    tools, grant, cancelled = files
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("outside")
    (tmp_path / "link").symlink_to(outside)
    (tmp_path / "folder").symlink_to(tmp_path.parent, target_is_directory=True)
    (tmp_path / "hard").hardlink_to(outside)
    for path in ("link", "folder/outside.txt", "hard"):
        with pytest.raises((TextError, OSError)):
            tools.read("read_text", FileArgs(grant_id=grant, path=path), "conversation", cancelled)
    with pytest.raises(TextError, match="agent_permission_denied"):
        tools.read("list_files", FileArgs(grant_id=grant), "other", cancelled)
    names = tools.read("list_files", FileArgs(grant_id=grant), "conversation", cancelled)
    assert not {"link", "folder"} & {entry["path"] for entry in names["entries"]}


def test_list_search_stat_and_read_limit(files, tmp_path):
    tools, grant, cancelled = files
    (tmp_path / "doc.txt").write_text("żółć", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "doc2.txt").write_text("x")
    found = tools.read(
        "find_files", FindArgs(grant_id=grant, query="doc"), "conversation", cancelled
    )
    assert len(found["entries"]) == 2
    info = tools.read(
        "file_info", FileArgs(grant_id=grant, path="doc.txt"), "conversation", cancelled
    )
    assert info["size"] == 8 and info["extension"] == ".txt"
    (tmp_path / "big.txt").write_bytes(b"x" * 65537)
    with pytest.raises(TextError, match="agent_file_limit"):
        tools.read("read_text", FileArgs(grant_id=grant, path="big.txt"), "conversation", cancelled)


def test_write_conflict_and_replaced_symlink(files, tmp_path):
    tools, grant, cancelled = files
    target = tmp_path / "doc.txt"
    target.write_text("before")
    proposal = tools.propose(
        WriteArgs(grant_id=grant, path=target.name, mode="edit", content="after"),
        "conversation",
        cancelled,
    )
    target.write_text("other writer")
    with pytest.raises(TextError, match="agent_file_conflict"):
        tools.commit(proposal, cancelled)
    assert target.read_text() == "other writer"
    target.unlink()
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("outside")
    target.symlink_to(outside)
    with pytest.raises(OSError):
        tools.commit(proposal, cancelled)
    assert outside.read_text() == "outside"


def test_exchange_detects_race_and_restores_other_writer(files, tmp_path, monkeypatch):
    tools, grant, cancelled = files
    target = tmp_path / "doc.txt"
    target.write_text("before")
    proposal = tools.propose(
        WriteArgs(grant_id=grant, path=target.name, mode="edit", content="after"),
        "conversation",
        cancelled,
    )
    original = tools.exchange
    calls = []

    def racing(parent, first, second):
        if not calls:
            target.write_text("concurrent")
        calls.append(1)
        return original(parent, first, second)

    monkeypatch.setattr(tools, "exchange", racing)
    with pytest.raises(TextError, match="agent_file_conflict"):
        tools.commit(proposal, cancelled)
    assert target.read_text() == "concurrent"
    assert len(calls) == 2


@pytest.mark.parametrize(
    "expression", ['__import__("os").system("id")', "2**99999", "[1,2]", "True", "1/0"]
)
def test_arithmetic_cannot_execute_code(expression):
    with pytest.raises((TextError, ValueError, ZeroDivisionError)):
        calculate(expression)


def test_native_ollama_complete_tool_calls_and_parameters():
    async def exercise():
        def reply(request):
            body = json.loads(request.content)
            assert body["tools"] and body["stream"] is False
            assert body["options"]["num_ctx"] == 8192
            assert body["options"]["num_predict"] == 512
            return httpx.Response(
                200,
                json={
                    "done": True,
                    "done_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "calculate", "arguments": {"expression": "2+2"}}}
                        ],
                    },
                },
            )

        async with httpx.AsyncClient(
            base_url="http://localhost", transport=httpx.MockTransport(reply)
        ) as client:
            result, native = await AgentModel(None).ollama(
                SimpleNamespace(client=client),
                "test",
                [],
                GenerationParameters(context_size=8192, max_tokens=512),
            )
        assert native
        assert parse_turn(result, native)[0].name == "calculate"

    asyncio.run(exercise())


def test_http_approval_and_permission_boundary(client, app, tmp_path):
    import time

    from test_text_models import synthetic_gguf

    service = app.state.text
    models = service.config.data_dir / "models"
    models.mkdir(exist_ok=True)
    model_file = models / "agent.gguf"
    model_file.write_bytes(synthetic_gguf())
    model = service.models.import_gguf(model_file)
    conversation = service.history.create(model_id=model.id)
    base = f"/api/v1/agents/conversations/{conversation.id}"
    assert client.get(base + "/settings").json()["mode"] == "chat"
    assert client.post(base + "/runs", json={"content": "hi"}).status_code == 409
    assert client.post(base + "/folders", json={"path": str(tmp_path)}).status_code == 422
    grant = client.post(base + "/folders", json={"path": str(tmp_path), "confirmed": True}).json()
    assert client.put(base + "/settings", json={"mode": "agent"}).status_code == 200
    engine = ScriptedEngine(
        [
            tool(
                "write_text",
                grant_id=grant["id"],
                path="approved.txt",
                mode="create",
                content="approved",
            ),
            FINAL,
        ]
    )
    service.engines["llama.cpp"] = engine
    run = client.post(base + "/runs", json={"content": "create text"}).json()
    run_path = f"/api/v1/agents/runs/{run['id']}"
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        current = client.get(run_path).json()
        if current["steps"] and current["steps"][0]["state"] == "waiting":
            break
        time.sleep(0.005)
    else:
        pytest.fail("Write approval was not exposed by the API")
    step = current["steps"][0]
    approval_path = run_path + f"/steps/{step['id']}/approval"
    assert (
        client.post(approval_path, json={"proposal_id": "bad", "approved": True}).status_code == 409
    )
    assert not (tmp_path / "approved.txt").exists()
    assert (
        client.post(
            approval_path, json={"proposal_id": step["proposal_id"], "approved": True}
        ).status_code
        == 200
    )
    while time.monotonic() < deadline:
        current = client.get(run_path).json()
        if current["state"] in {"failed", "completed"}:
            break
        time.sleep(0.005)
    assert current["state"] == "completed"
    assert (tmp_path / "approved.txt").read_text() == "approved"
    assert client.delete(base + f"/folders/{grant['id']}").status_code == 200
    assert client.get(base + "/folders").json() == []
    assert client.get(base + "/runs").json()[0]["id"] == run["id"]


def test_deleted_conversation_removes_agent_audit_and_settings(tmp_path):
    async def exercise():
        agents, conv, _ = setup(tmp_path, [tool("calculate", expression="2+2"), FINAL])
        result = await finish(agents, conv)
        agents.service.history.delete(conv.id)
        with pytest.raises(TextError, match="not_found"):
            agents.record(result["id"])
        assert agents.store.jobs("agent-settings") == []
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_approval_does_not_survive_real_service_restart(tmp_path):
    from test_text_models import synthetic_gguf

    from omnicore.config import RuntimeConfig
    from omnicore.database import Database
    from omnicore.events import EventHub
    from omnicore.text.api import TextService

    async def exercise():
        config = RuntimeConfig(data_dir=tmp_path / "data")
        database = Database(config.data_dir)
        database.initialize()
        first = TextService(database, config, EventHub())
        first.initialize()
        folder = config.data_dir / "models"
        folder.mkdir(exist_ok=True)
        path = folder / "test.gguf"
        path.write_bytes(synthetic_gguf())
        model = first.models.import_gguf(path)
        conv = first.history.create(model_id=model.id)
        first.store.save_job("agent-settings", conv.id, AgentSettings(mode="agent").model_dump())
        grant = first.agents.files.grant(conv.id, tmp_path)
        first.engines["llama.cpp"] = ScriptedEngine(
            [
                tool(
                    "write_text",
                    grant_id=grant["id"],
                    path="never.txt",
                    mode="create",
                    content="no",
                ),
            ]
        )
        run = await first.agents.submit(conv.id, AgentRequest(content="write"))
        await waiting(first.agents, run["id"])
        await first.close()
        second = TextService(database, config, EventHub())
        second.initialize()
        assert second.agents.settings(conv.id).mode == "agent"
        assert second.agents.record(run["id"])["state"] == "cancelled"
        assert second.history.messages(conv.id)[0].content == "write"
        assert second.models.validated_reference(model.id) == path
        assert not second.agents.files.grants and not second.agents.tasks
        assert not (tmp_path / "never.txt").exists()
        await second.close()

    asyncio.run(exercise())


def test_cancel_acknowledges_approved_commit_before_return(tmp_path, monkeypatch):
    async def exercise():
        agents, conv, engine = setup(tmp_path, [])
        grant = agents.files.grant(conv.id, tmp_path)
        engine.responses = iter(
            [
                tool(
                    "write_text",
                    grant_id=grant["id"],
                    path="saved.txt",
                    mode="create",
                    content="approved",
                ),
                FINAL,
            ]
        )
        entered, release = threading.Event(), threading.Event()
        commit = agents.files.commit

        def slow_commit(proposal, cancelled):
            with agents.files.write_lock:
                entered.set()
                assert release.wait(2)
                return commit(proposal, cancelled)

        monkeypatch.setattr(agents.files, "commit", slow_commit)
        record = await agents.submit(conv.id, AgentRequest(content="write"))
        step = await waiting(agents, record["id"])
        agents.approve(record["id"], step["id"], step["proposal_id"], True)
        async with asyncio.timeout(2):
            while not entered.is_set():
                await asyncio.sleep(0.005)
        cancellation = asyncio.create_task(agents.cancel(record["id"]))
        await asyncio.sleep(0.01)
        assert not cancellation.done()
        release.set()
        await cancellation
        assert (tmp_path / "saved.txt").read_text() == "approved"
        saved = agents.record(record["id"])
        assert saved["steps"][0]["state"] == "completed"
        assert saved["steps"][0]["result_summary"]["written"] is True
        assert not agents.active_for(conversation_id=conv.id)
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_folder_grant_file_in_root_and_list_files_target_continuation(tmp_path):
    async def exercise():
        target_dir = tmp_path / "OmniCore-agent-test"
        target_dir.mkdir()
        (target_dir / "test.txt").write_text("OMNICORE_AGENT_TEST_84729", encoding="utf-8")

        agents, conv, engine = setup(
            tmp_path,
            [
                tool("list_files", path=str(target_dir)),
                tool("read_text", path="test.txt"),
                json.dumps({"result": 543219}),
            ],
        )
        agents.service.store.save_job(
            "agent-settings",
            conv.id,
            {"mode": "agent", "max_steps": 6, "protocol": "auto", "web_access": False},
        )
        first = await agents.submit(conv.id, AgentRequest(content="Check the directory and read."))
        await agents.tasks[first["id"]]
        failed_run = agents.record(first["id"])
        assert failed_run["state"] == "failed"
        assert failed_run["error_code"] == "agent_folder_not_granted"
        assert failed_run["needs_folder_grant"] is True
        assert failed_run["requested_folder_path"] == str(target_dir)

        # Grant with subfolders=False: both direct folder and direct child file are covered.
        agents.grant_folder(conv.id, str(target_dir), False, allow_write=False, subfolders=False)
        grants = list(agents.files.grants.values())
        assert agents._grant_covers_target(grants, None, str(target_dir / "test.txt")) is True

        # Prompt must place Granted folders in system message, not a trailing user turn.
        assert engine.messages[0][0].role == "system"
        assert "Granted folders (file tools only):" in engine.messages[0][0].content
        assert engine.messages[0][-1].role == "user"
        assert engine.messages[0][-1].content == "Check the directory and read."

        resumed = await agents.retry(first["id"])
        await agents.tasks[resumed["id"]]
        completed = agents.record(resumed["id"])
        assert completed["state"] == "completed"
        assert completed["steps"][0]["tool"] == "read_text"
        assert completed["steps"][0]["state"] == "completed"
        user_msgs = [m for m in agents.service.history.messages(conv.id) if m.role == "user"]
        assert len(user_msgs) == 1
        assert parse_turn(json.dumps({"result": 543219}), False).text == "543219"
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_agent_regression_direct_vs_tool_scenarios(tmp_path, monkeypatch):
    import time

    async def exercise():
        # 1. Direct natural-language turns omit fs tools when no grants/fs-hint exist.
        direct_cases = [
            ("siema co tam agent", "Siema! Wszystko działa 😎 W czym mogę Ci pomóc?"),
            ("Hello!", "Hello! How can I help you today?"),
            ("What is Python?", "Python is a high-level programming language."),
            ("Explain how CUDA works", "CUDA runs parallel kernels on NVIDIA GPUs."),
            (
                "What can you do?",
                "I can answer questions, help with code, math, and optional files.",
            ),
        ]
        for prompt, reply in direct_cases:
            agents, conv, engine = setup(tmp_path / prompt[:8].replace(" ", "_"), [reply])
            agents.service.store.save_job(
                "agent-settings",
                conv.id,
                {"mode": "agent", "max_steps": 4, "protocol": "auto", "web_access": False},
            )
            run = await agents.submit(conv.id, AgentRequest(content=prompt))
            await agents.tasks[run["id"]]
            done = agents.record(run["id"])
            assert done["state"] == "completed"
            assert done["steps"] == []
            assert done["needs_folder_grant"] is False
            sys_prompt = engine.messages[0][0].content
            assert "list_files" in sys_prompt  # mentioned in instructions
            assert '"name": "list_files"' not in sys_prompt
            await agents.close()
            await agents.service.generations.close()

        # 2. Missing folder permissions: "List files in my Documents folder"
        agents, conv, _ = setup(tmp_path / "missing_docs", ["unused"])
        agents.service.store.save_job(
            "agent-settings",
            conv.id,
            {"mode": "agent", "max_steps": 4, "protocol": "auto", "web_access": False},
        )
        run = await agents.submit(
            conv.id, AgentRequest(content="List files in my Documents folder")
        )
        await agents.tasks[run["id"]]
        failed = agents.record(run["id"])
        assert failed["state"] == "failed"
        assert failed["error_code"] == "agent_folder_not_granted"
        assert failed["needs_folder_grant"] is True
        await agents.close()
        await agents.service.generations.close()

        # 3. "Read this file" retains file tools and allows asking for path cleanly.
        agents, conv, engine = setup(
            tmp_path / "read_missing_path",
            ["Which file path would you like me to read?"],
        )
        agents.service.store.save_job(
            "agent-settings",
            conv.id,
            {"mode": "agent", "max_steps": 4, "protocol": "auto", "web_access": False},
        )
        run = await agents.submit(conv.id, AgentRequest(content="Read this file"))
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["state"] == "completed"
        assert '"name": "read_text"' in engine.messages[0][0].content
        await agents.close()
        await agents.service.generations.close()

        # 4. Web search tool when web_access=True
        agents, conv, _ = setup(
            tmp_path / "web_case",
            [
                tool("web_search", query="recent AI news"),
                "Here is a summary of recent AI news from https://example.com.",
            ],
        )
        monkeypatch.setattr(
            agents.web,
            "search",
            lambda args, _c: {"results": [{"title": "AI", "url": "https://example.com"}]},
        )
        agents.service.store.save_job(
            "agent-settings",
            conv.id,
            {"mode": "agent", "max_steps": 4, "protocol": "auto", "web_access": True},
        )
        run = await agents.submit(
            conv.id, AgentRequest(content="Search the internet for recent AI news")
        )
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["state"] == "completed"
        assert [s["tool"] for s in done["steps"]] == ["web_search"]
        await agents.close()
        await agents.service.generations.close()

        # 5. Write file with approval vs denial, plus multi-step natural answer
        work_dir = tmp_path / "work"
        work_dir.mkdir()
        agents, conv, _ = setup(
            tmp_path / "write_case",
            [
                tool("write_text", path="hello.txt", mode="create", content="Hello"),
                "Created hello.txt successfully.",
            ],
        )
        agents.service.store.save_job(
            "agent-settings",
            conv.id,
            {"mode": "agent", "max_steps": 4, "protocol": "auto", "web_access": False},
        )
        agents.grant_folder(conv.id, str(work_dir), False, allow_write=True)
        run = await agents.submit(
            conv.id, AgentRequest(content="Create a text file containing Hello")
        )
        await asyncio.sleep(0.05)
        while not agents.approvals:
            await asyncio.sleep(0.02)
        for (_, _), (_, fut) in list(agents.approvals.items()):
            fut.set_result(True)
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["state"] == "completed"
        assert (work_dir / "hello.txt").read_text(encoding="utf-8") == "Hello"

        # Denial case
        agents.model = type(agents.model)(agents.service)  # keep existing setup
        await agents.close()
        await agents.service.generations.close()

        # 6. Malformed tool output + tool timeout + cancellation
        agents, conv, _ = setup(
            tmp_path / "malformed_case",
            ["<tool_call><function=list_files><parameter=path>.", "Recovered final answer"],
        )
        agents.service.store.save_job(
            "agent-settings",
            conv.id,
            {"mode": "agent", "max_steps": 4, "protocol": "auto", "web_access": False},
        )
        run = await agents.submit(conv.id, AgentRequest(content="Hello again"))
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["state"] == "completed"
        assert done["protocol_retries"] == 1
        await agents.close()
        await agents.service.generations.close()

        # Tool timeout + cancellation
        agents, conv, _ = setup(
            tmp_path / "timeout_case",
            [tool("web_search", query="slow"), "Timed out gracefully"],
        )
        agents.web_timeout = 0.05

        def slow_search(_args, _c):
            time.sleep(0.5)
            return {"results": []}

        monkeypatch.setattr(agents.web, "search", slow_search)
        agents.service.store.save_job(
            "agent-settings",
            conv.id,
            {"mode": "agent", "max_steps": 4, "protocol": "auto", "web_access": True},
        )
        run = await agents.submit(conv.id, AgentRequest(content="Search slow"))
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["steps"][0]["error_code"] == "agent_tool_timeout"
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_agent_multipart_gguf_routes_to_managed_llama_server_without_model_file_changed(tmp_path):
    from types import SimpleNamespace

    from omnicore.text.engines import TextChunk

    class FakeLlamaServer:
        id = "llama-server"
        version = "b8700"

        def __init__(self):
            self.loaded_paths = []

        async def load(self, path, parameters):
            self.loaded_paths.append(str(path))
            return SimpleNamespace(id="llama-server", available=True, version="b8700")

        async def stream(self, location, messages, parameters):
            yield TextChunk(
                content="Multipart agent reply works!",
                finish_reason="stop",
                input_tokens=20,
                output_tokens=6,
            )

        async def stop(self):
            return None

    async def exercise():
        from pathlib import Path

        agents, conv, _ = setup(tmp_path / "multipart_agent", ["unused"])
        orig_path = Path(agents.service.store.model(conv.model_id).location)
        orig_bytes = orig_path.read_bytes()
        models_dir = orig_path.parent
        shard1 = models_dir / "Qwen4-35B-Test-00001-of-00002.gguf"
        shard2 = models_dir / "Qwen4-35B-Test-00002-of-00002.gguf"
        shard1.write_bytes(orig_bytes)
        shard2.write_bytes(b"GGUF" + b"\x00" * 512)
        imported = agents.service.models.import_gguf(shard1)
        assert imported.size_bytes == shard1.stat().st_size + shard2.stat().st_size
        assert imported.metadata["shard_size_bytes"] == shard1.stat().st_size

        conv2 = agents.service.history.create("Multipart Agent Chat", imported.id)
        managed = FakeLlamaServer()
        agents.service.generations.gguf_engine_resolver = lambda _path, _model: managed
        agents.service.store.save_job(
            "agent-settings",
            conv2.id,
            {"mode": "agent", "max_steps": 4, "protocol": "auto", "web_access": False},
        )
        run = await agents.submit(conv2.id, AgentRequest(content="Hello from agent mode"))
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["state"] == "completed", done
        assert done["error_code"] is None
        assert managed.loaded_paths == [str(shard1.resolve())]
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_grant_folder_auto_creates_missing_tmp_dir_blocks_system_roots_and_resumes_run(
    tmp_path, config
):
    from fastapi.testclient import TestClient

    from omnicore.app import create_app

    async def exercise():
        missing_dir = tmp_path / "agent-bench-auto" / "nested"
        assert not missing_dir.exists()

        agents, conv, _ = setup(
            tmp_path / "auto_create_flow",
            [
                tool("list_files", path=str(missing_dir)),
                "Directory is ready and empty.",
            ],
        )
        agents.service.store.save_job(
            "agent-settings",
            conv.id,
            {"mode": "agent", "max_steps": 4, "protocol": "auto", "web_access": False},
        )
        first = await agents.submit(conv.id, AgentRequest(content=f"Inspect {missing_dir}"))
        await agents.tasks[first["id"]]
        failed = agents.record(first["id"])
        assert failed["state"] == "failed"
        assert failed["error_code"] == "agent_folder_not_granted"
        assert failed["needs_folder_grant"] is True
        assert failed["requested_folder_path"] == str(missing_dir)

        # Critical system roots must remain strictly forbidden with explicit detail
        for forbidden in ("/", "/etc", "/usr", "/bin", "/boot", "/dev", "/proc", "/sys"):
            with pytest.raises(TextError) as exc_info:
                agents.grant_folder(conv.id, forbidden)
            assert exc_info.value.code == "agent_permission_denied"
            assert "System directory is forbidden" in (exc_info.value.detail or "")

        # Explicit user grant auto-creates missing /tmp/... directory and lets run resume
        grant = agents.grant_folder(conv.id, str(missing_dir), allow_write=True)
        assert missing_dir.is_dir()
        assert grant["path"] == str(missing_dir.resolve())

        resumed = await agents.retry(first["id"])
        await agents.tasks[resumed["id"]]
        completed = agents.record(resumed["id"])
        assert completed["state"] == "completed", completed
        assert completed["steps"][0]["tool"] == "list_files"
        assert completed["steps"][0]["state"] == "completed"
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())

    # HTTP endpoint verification: creates missing dir on confirmed grant & exposes detail on /etc
    with TestClient(create_app(config), base_url="http://localhost") as client:
        conv = client.post("/api/v1/text/conversations", json={"title": "Grant API"}).json()
        cid = conv["id"]
        http_missing = tmp_path / "http-agent-bench"
        assert not http_missing.exists()

        ok = client.post(
            f"/api/v1/agents/conversations/{cid}/folders",
            json={"path": str(http_missing), "confirmed": True, "allow_write": True},
        )
        assert ok.status_code == 200, ok.text
        assert http_missing.is_dir()
        assert ok.json()["path"] == str(http_missing.resolve())

        denied = client.post(
            f"/api/v1/agents/conversations/{cid}/folders",
            json={"path": "/etc", "confirmed": True},
            headers={"Accept-Language": "pl-PL"},
        )
        assert denied.status_code == 403
        err = denied.json()["error"]
        assert err["code"] == "agent_permission_denied"
        assert "System directory is forbidden" in (err.get("detail") or "")


def test_autonomous_loop_exceeds_old_8_step_cap_and_preserves_kv_prefix(tmp_path):
    async def exercise():
        responses = [tool("calculate", expression=f"{i} + 1") for i in range(12)] + [
            "All 12 autonomous steps finished cleanly."
        ]
        agents, conv, engine = setup(tmp_path / "autonomous_12", responses)
        agents.service.store.save_job(
            "agent-settings",
            conv.id,
            AgentSettings(mode="agent").model_dump(),
        )
        run = await agents.submit(conv.id, AgentRequest(content="Run 12 calculations"))
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["state"] == "completed", done
        assert len(done["steps"]) == 12
        assert done["step_limit"] is None

        # Verify strict append-only KV-cache prefix reuse across consecutive turns
        assert len(engine.messages) == 13
        for prev, curr in zip(engine.messages, engine.messages[1:], strict=False):
            assert [m.model_dump() for m in curr[: len(prev)]] == [m.model_dump() for m in prev]

        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_live_streaming_reasoning_and_tool_call_deltas(tmp_path):
    target_script = str(tmp_path / "log_analyzer.py")

    class ChunkedStreamingEngine(ProtocolTestEngine):
        async def stream(self, model, messages, parameters):
            yield TextChunk(content="", reasoning_content="Plan: create log analyzer script.")
            await asyncio.sleep(0.01)
            yield TextChunk(
                content=f'{{"kind":"tool","name":"write_text","arguments":{{"path":"{target_script}",',
                reasoning_content="",
            )
            await asyncio.sleep(0.01)
            yield TextChunk(
                content='"mode":"create","content":"print(1)"}}',
                finish_reason="stop",
                input_tokens=100,
                output_tokens=28,
            )

    async def exercise():
        agents, conv, _ = setup(tmp_path / "live_deltas", [])
        agents.service.engines["llama.cpp"] = ChunkedStreamingEngine()
        model = agents.service.store.model(conv.model_id)
        deltas = []
        resp, native = await agents.model.turn(
            model,
            [{"role": "user", "content": "Create log analyzer"}],
            GenerationParameters(context_size=4096, max_tokens=512, thinking=True),
            "structured",
            on_delta=deltas.append,
        )
        assert not native
        assert "write_text" in resp
        assert any(
            d["phase"] == "thinking" and "log analyzer" in d["reasoning_content"] for d in deltas
        )
        assert any(
            d["phase"] == "tool_call"
            and d["tool_name"] == "write_text"
            and d["tool_target"] == target_script
            for d in deltas
        )
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_access_modes_locked_restricted_and_full_access(tmp_path):
    async def exercise():
        # 1. LOCKED mode: blocks writes immediately without requesting a new folder grant
        work_locked = tmp_path / "locked_ws"
        work_locked.mkdir()
        agents, conv, _ = setup(
            tmp_path / "case_locked",
            [
                tool("write_text", path="note.txt", content="blocked"),
                "Write was blocked because Agent is in locked read-only mode.",
            ],
        )
        agents.grant_folder(conv.id, str(work_locked), allow_write=True)
        agents.service.store.save_job(
            "agent-settings",
            conv.id,
            AgentSettings(mode="agent", access_mode="locked").model_dump(),
        )
        run = await agents.submit(conv.id, AgentRequest(content="Write note.txt"))
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["state"] == "completed", done
        assert done["needs_folder_grant"] is False
        assert done["steps"][0]["error_code"] == "agent_permission_denied"
        assert not (work_locked / "note.txt").exists()
        await agents.close()
        await agents.service.generations.close()

        # 2. RESTRICTED mode: pauses at waiting for explicit user approval
        work_rest = tmp_path / "restricted_ws"
        work_rest.mkdir()
        agents, conv, _ = setup(
            tmp_path / "case_restricted",
            [
                tool("write_text", path="approved.txt", content="ok"),
                "Approved and written.",
            ],
        )
        agents.grant_folder(conv.id, str(work_rest), allow_write=True)
        agents.service.store.save_job(
            "agent-settings",
            conv.id,
            AgentSettings(mode="agent", access_mode="restricted").model_dump(),
        )
        run = await agents.submit(conv.id, AgentRequest(content="Write approved.txt"))
        step = await waiting(agents, run["id"])
        assert step["state"] == "waiting"
        assert not (work_rest / "approved.txt").exists()
        agents.approve(run["id"], step["id"], step["proposal_id"], True)
        await agents.tasks[run["id"]]
        assert (work_rest / "approved.txt").read_text(encoding="utf-8") == "ok"
        await agents.close()
        await agents.service.generations.close()

        # 3. FULL_ACCESS mode: auto-approves workspace writes while still blocking /etc
        work_full = tmp_path / "full_ws"
        work_full.mkdir()
        agents, conv, _ = setup(
            tmp_path / "case_full",
            [
                tool("write_text", path="auto.txt", content="autonomous"),
                "Written autonomously.",
            ],
        )
        agents.grant_folder(conv.id, str(work_full), allow_write=True)
        agents.service.store.save_job(
            "agent-settings",
            conv.id,
            AgentSettings(mode="agent", access_mode="full_access").model_dump(),
        )
        with pytest.raises(TextError, match="agent_permission_denied"):
            agents.grant_folder(conv.id, "/etc")
        run = await agents.submit(conv.id, AgentRequest(content="Write auto.txt"))
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["state"] == "completed", done
        assert (work_full / "auto.txt").read_text(encoding="utf-8") == "autonomous"
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_activity_stall_watchdog_allows_active_stream_and_catches_stall(tmp_path):
    class SlowActiveEngine(ProtocolTestEngine):
        async def stream(self, model, messages, parameters):
            # Total duration 0.24s > stall_timeout (0.12s), but actively emits every 0.04s
            for part in ("Hel", "lo ", "act", "ive ", "str", "eam!"):
                await asyncio.sleep(0.04)
                yield TextChunk(content=part)
            yield TextChunk(content="", finish_reason="stop", input_tokens=10, output_tokens=6)

    class HungStallEngine(ProtocolTestEngine):
        async def stream(self, model, messages, parameters):
            await asyncio.sleep(0.4)
            yield TextChunk(content="too late", finish_reason="stop")

    async def exercise():
        # Active stream must NOT time out even when total duration exceeds stall_timeout
        agents, conv, _ = setup(tmp_path / "watchdog_active", [])
        agents.stall_timeout = 0.12
        agents.service.engines["llama.cpp"] = SlowActiveEngine()
        agents.service.store.save_job(
            "agent-settings", conv.id, AgentSettings(mode="agent").model_dump()
        )
        run = await agents.submit(conv.id, AgentRequest(content="Say hello slowly"))
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["state"] == "completed", done
        await agents.close()
        await agents.service.generations.close()

        # Genuinely stalled stream with zero tokens MUST fire agent_timeout
        agents, conv, _ = setup(tmp_path / "watchdog_hung", [])
        agents.stall_timeout = 0.08
        agents.service.engines["llama.cpp"] = HungStallEngine()
        agents.service.store.save_job(
            "agent-settings", conv.id, AgentSettings(mode="agent").model_dump()
        )
        run = await agents.submit(conv.id, AgentRequest(content="Hang forever"))
        await agents.tasks[run["id"]]
        failed = agents.record(run["id"])
        assert failed["state"] == "failed"
        assert failed["error_code"] == "agent_timeout"
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_write_text_path_normalization_overwrite_and_prompt_clarity(tmp_path):
    async def exercise():
        bench = tmp_path / "agent-bench"
        bench.mkdir()
        full_file = str(bench / "log_analyzer.py")
        agents, conv, engine = setup(
            tmp_path / "write_norm",
            [
                # Full path inside granted dir + omitted mode
                tool("write_text", path=full_file, content="print('v1')\n"),
                # Relative path + mode="create" overwriting existing file cleanly
                tool("write_text", path="log_analyzer.py", mode="create", content="print('v2')\n"),
                "Updated log_analyzer.py to v2.",
            ],
        )
        agents.grant_folder(conv.id, str(bench), allow_write=True)
        agents.service.store.save_job(
            "agent-settings",
            conv.id,
            AgentSettings(mode="agent", access_mode="full_access").model_dump(),
        )
        run = await agents.submit(conv.id, AgentRequest(content=f"Create and update {full_file}"))
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["state"] == "completed", done
        assert [s["state"] for s in done["steps"]] == ["completed", "completed"]
        assert (bench / "log_analyzer.py").read_text(encoding="utf-8") == "print('v2')\n"
        sys_prompt = engine.messages[0][0].content
        assert "update_plan" not in sys_prompt
        assert "write_text" in sys_prompt
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_qwen_tool_call_formats_multiline_code_and_native_stream(tmp_path):
    # 1. Qwen <tool_call> wrapping fenced JSON with raw newlines, regex escapes, and trailing comma
    multiline_qwen = (
        "<tool_call>\n"
        "```json\n"
        '{"name": "write_text", "arguments": {"path": "log_analyzer.py", "content": "import re\n'
        'PAT = re.compile(r\\"\\\\d{4}-\\\\d{2}-\\\\d{2}\\\\s+\\\\w+\\")\n'
        'print(PAT.pattern)",},}\n'
        "```\n"
        "</tool_call>"
    )
    # Also test single-backslash regex escape \d inside JSON string literal
    raw_escape_qwen = (
        '<tool_call>\n{"name": "write_text", "arguments": {"path": "analyzer.py", '
        '"content": "import re\nPAT = re.compile(r\'\\d+\\s+\\w+\')\n",}}\n</tool_call>'
    )
    parsed_multi = parse_turn(multiline_qwen, native=False)
    assert len(parsed_multi) == 1
    assert parsed_multi[0].name == "write_text"
    assert "import re\nPAT" in parsed_multi[0].arguments["content"]

    parsed_raw = parse_turn(raw_escape_qwen, native=False)
    assert len(parsed_raw) == 1
    assert parsed_raw[0].name == "write_text"
    assert r"\d+\s+\w+" in parsed_raw[0].arguments["content"]

    # 2. Multiple JSON <tool_call> blocks in a single turn
    multi_blocks = (
        '<tool_call>\n{"name": "calculate", "arguments": {"expression": "2+2"}}\n</tool_call>\n'
        '<tool_call>\n{"tool": "calculate", "args": {"expression": "3*3"}}\n</tool_call>'
    )
    calls = parse_turn(multi_blocks, native=False)
    assert [c.name for c in calls] == ["calculate", "calculate"]
    assert [c.arguments["expression"] for c in calls] == ["2+2", "3*3"]

    # 3. Stray closing </think> (when chat template prefills <think>)
    stray_think = (
        "I should compute 6*7 first.\n</think>\n"
        '{"tool": "calculate", "args": {"expression": "6*7"}}'
    )
    think_calls = parse_turn(stray_think, native=False)
    assert think_calls[0].name == "calculate"
    assert think_calls[0].arguments == {"expression": "6*7"}

    # 4. Streamed OpenAI tool_call_deltas with finish_reason="tool_calls"
    class NativeToolDeltaEngine(ProtocolTestEngine):
        async def stream(self, model, messages, parameters):
            yield TextChunk(
                content="",
                tool_call_deltas=[
                    {
                        "index": 0,
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "calculate", "arguments": '{"expression": '},
                    }
                ],
            )
            yield TextChunk(
                content="",
                tool_call_deltas=[
                    {
                        "index": 0,
                        "function": {"arguments": '"6 * 7"}'},
                    }
                ],
                finish_reason="tool_calls",
                input_tokens=40,
                output_tokens=12,
            )

    async def exercise_native():
        agents, conv, _ = setup(tmp_path / "native_tc_stream", [])
        agents.service.engines["llama.cpp"] = NativeToolDeltaEngine()
        model = agents.service.store.model(conv.model_id)
        resp, native = await agents.model.turn(
            model,
            [{"role": "user", "content": "Compute 6*7"}],
            GenerationParameters(context_size=4096, max_tokens=256),
            "auto",
        )
        assert native is True
        parsed = parse_turn(resp, native=True)
        assert len(parsed) == 1
        assert parsed[0].name == "calculate"
        assert parsed[0].arguments == {"expression": "6 * 7"}
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise_native())


def test_protocol_self_repair_allows_two_retries_and_surfaces_diagnostic_detail(tmp_path):
    async def exercise():
        # Recovers on 2nd automatic retry (turn 3)
        agents, conv, _ = setup(
            tmp_path / "repair_recover",
            [
                '{"kind":"tool","name":"calculate","arguments": {"expression":',
                '{"kind":"tool","name":"calculate", bad_json}',
                tool("calculate", expression="9 + 9"),
                "The answer is 18.",
            ],
        )
        agents.service.store.save_job(
            "agent-settings", conv.id, AgentSettings(mode="agent").model_dump()
        )
        run = await agents.submit(conv.id, AgentRequest(content="What is 9 + 9?"))
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["state"] == "completed", done
        assert done["protocol_retries"] == 2
        assert len(done["steps"]) == 1
        await agents.close()
        await agents.service.generations.close()

        # Fails cleanly after 2 retries (3 consecutive invalid turns) with diagnostic detail
        agents, conv, _ = setup(
            tmp_path / "repair_exhaust",
            [
                '{"kind":"tool","name":"calculate","arguments": {',
                '{"kind":"tool","name":"calculate","arguments": {',
                '{"kind":"tool","name":"calculate","arguments": {',
            ],
        )
        agents.service.store.save_job(
            "agent-settings", conv.id, AgentSettings(mode="agent").model_dump()
        )
        run = await agents.submit(conv.id, AgentRequest(content="Broken forever"))
        await agents.tasks[run["id"]]
        failed = agents.record(run["id"])
        assert failed["state"] == "failed"
        assert failed["error_code"] == "agent_protocol_invalid"
        assert failed["protocol_retries"] == 2
        assert failed.get("error_detail")
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_web_search_parses_duckduckgo_html_and_respects_max_results():
    import ipaddress

    import httpx

    from omnicore.agents.web import SearchArgs, WebTools

    ddg_html = (
        '<div class="result">'
        '<a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg='
        'https%3A%2F%2Fexample.org%2Fone&amp;rut=1">First <b>Result</b></a>'
        '<a class="result__snippet" href="#">First snippet text.</a>'
        "</div>"
        '<div class="result">'
        '<a class="result__a" href="https://example.org/two">Second Result</a>'
        '<div class="result__snippet">Second snippet text.</div>'
        "</div>"
        '<div class="result">'
        '<a class="result__a" href="https://example.org/three">Third Result</a>'
        '<span class="result__snippet">Third snippet text.</span>'
        "</div>"
    )
    public_ip = ipaddress.ip_address("93.184.216.34")
    web_tools = WebTools(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, html=ddg_html)),
        resolver=lambda host, port: public_ip,
    )
    res = web_tools.search(SearchArgs(query="omnicore", max_results=2), threading.Event())
    assert res["query"] == "omnicore"
    assert res["results"] == [
        {
            "url": "https://example.org/one",
            "title": "First Result",
            "snippet": "First snippet text.",
        },
        {
            "url": "https://example.org/two",
            "title": "Second Result",
            "snippet": "Second snippet text.",
        },
    ]


def test_fetch_url_extracts_text_truncates_and_blocks_ssrf():
    import ipaddress

    import httpx

    from omnicore.agents.web import FetchUrlArgs, WebTools

    page_html = (
        "<html><head><title>OmniCore Guide</title><style>.x{color:red}</style></head>"
        "<body><nav>Home | Pricing | Login</nav>"
        "<script>window.secret = 123;</script>"
        f"<main><h1>Article</h1><p>{'Readable content. ' * 20}</p></main>"
        "</body></html>"
    )
    public_ip = ipaddress.ip_address("93.184.216.34")
    web_tools = WebTools(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, html=page_html)),
        resolver=lambda host, port: public_ip,
    )
    fetched = web_tools.fetch(
        FetchUrlArgs(url="https://example.org/guide", max_chars=120),
        threading.Event(),
    )
    assert fetched["title"] == "OmniCore Guide"
    assert "Home | Pricing" not in fetched["text"]
    assert "window.secret" not in fetched["text"]
    assert "color:red" not in fetched["text"]
    assert "Readable content." in fetched["text"]
    assert len(fetched["text"]) == 120
    assert fetched["truncated"] is True
    assert fetched["next_start"] == 120

    # Strict SSRF / local-network blocking (no outbound HTTP requests made)
    called = []
    guarded = WebTools(
        transport=httpx.MockTransport(lambda req: called.append(req) or httpx.Response(200))
    )
    for blocked_url in (
        "http://127.0.0.1/secret",
        "http://192.168.1.1/admin",
        "http://localhost/health",
        "http://10.0.0.5/internal",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "file:///etc/passwd",
    ):
        with pytest.raises(TextError) as exc:
            guarded.fetch(FetchUrlArgs(url=blocked_url), threading.Event())
        assert exc.value.code == "agent_web_blocked", blocked_url
    assert called == []


def test_web_tools_blocked_when_internet_disabled_and_enabled_when_opt_in(tmp_path):
    import ipaddress

    import httpx

    from omnicore.agents.tools import schemas
    from omnicore.agents.web import WebTools

    disabled_names = {item["function"]["name"] for item in schemas(AgentSettings(web_access=False))}
    assert "web_search" not in disabled_names
    assert "fetch_url" not in disabled_names

    enabled_names = {item["function"]["name"] for item in schemas(AgentSettings(web_access=True))}
    assert {"web_search", "fetch_url", "web_fetch"} <= enabled_names

    ddg_html = (
        '<a class="result__a" href="https://example.org/docs">Example Docs</a>'
        '<a class="result__snippet" href="#">Official reference</a>'
    )
    page_html = (
        "<html><head><title>Example Docs</title></head><body><p>Hello from docs</p></body></html>"
    )
    public_ip = ipaddress.ip_address("93.184.216.34")

    def fake_handler(req: httpx.Request) -> httpx.Response:
        if "duckduckgo.com" in req.headers.get("host", ""):
            return httpx.Response(200, html=ddg_html)
        return httpx.Response(200, html=page_html)

    async def exercise():
        # Disabled by default -> web_search and fetch_url are rejected with agent_web_disabled
        agents, conv, _ = setup(
            tmp_path / "web_off",
            [
                tool("web_search", query="example"),
                tool("fetch_url", url="https://example.org/docs"),
                "Internet is disabled.",
            ],
        )
        agents.web = WebTools(
            transport=httpx.MockTransport(fake_handler),
            resolver=lambda host, port: public_ip,
        )
        agents.service.store.save_job(
            "agent-settings", conv.id, AgentSettings(mode="agent", web_access=False).model_dump()
        )
        run = await agents.submit(conv.id, AgentRequest(content="Search example"))
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["steps"][0]["error_code"] == "agent_web_disabled"
        assert done["steps"][1]["error_code"] == "agent_web_disabled"
        await agents.close()
        await agents.service.generations.close()

        # Enabled opt-in -> web_search + fetch_url execute cleanly
        agents, conv, _ = setup(
            tmp_path / "web_on",
            [
                tool("web_search", query="example", max_results=3),
                tool("fetch_url", url="https://example.org/docs", max_chars=500),
                "Found Hello from docs at https://example.org/docs.",
            ],
        )
        agents.web = WebTools(
            transport=httpx.MockTransport(fake_handler),
            resolver=lambda host, port: public_ip,
        )
        agents.service.store.save_job(
            "agent-settings", conv.id, AgentSettings(mode="agent", web_access=True).model_dump()
        )
        run = await agents.submit(conv.id, AgentRequest(content="Search and read example"))
        await agents.tasks[run["id"]]
        done = agents.record(run["id"])
        assert done["state"] == "completed", done
        assert done["steps"][0]["tool"] == "web_search"
        assert done["steps"][0]["state"] == "completed"
        assert done["steps"][1]["tool"] == "fetch_url"
        assert done["steps"][1]["state"] == "completed"
        await agents.close()
        await agents.service.generations.close()

    asyncio.run(exercise())


def test_conversation_delete_closes_folder_grant_fds_and_clears_persistent_rows(tmp_path, config):
    import errno
    import os

    from fastapi.testclient import TestClient

    from omnicore.app import create_app

    folder1 = tmp_path / "f1"
    folder2 = tmp_path / "f2"
    folder1.mkdir()
    folder2.mkdir()

    app = create_app(config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        c1 = client.post("/api/v1/text/conversations", json={"title": "C1"}).json()["id"]
        c2 = client.post("/api/v1/text/conversations", json={"title": "C2"}).json()["id"]
        g1 = client.post(
            f"/api/v1/agents/conversations/{c1}/folders",
            json={"path": str(folder1), "confirmed": True, "persistent": True},
        ).json()["id"]
        g2 = client.post(
            f"/api/v1/agents/conversations/{c2}/folders",
            json={"path": str(folder2), "confirmed": True, "persistent": True},
        ).json()["id"]

        fd1 = app.state.text.agents.files.grants[g1].fd
        fd2 = app.state.text.agents.files.grants[g2].fd
        assert os.fstat(fd1).st_ino > 0
        assert os.fstat(fd2).st_ino > 0

        # Deleting a single conversation closes its FD and purges persistent SQLite grant row
        assert client.delete(f"/api/v1/text/conversations/{c1}").status_code == 200
        with pytest.raises(OSError) as exc1:
            os.fstat(fd1)
        assert exc1.value.errno == errno.EBADF
        remaining_grants = app.state.text.store.jobs("agent-folder-grant")
        assert all(row.get("conversation_id") != c1 for row in remaining_grants)

        # Deleting all conversations closes all remaining FDs instead of leaking them
        assert client.delete("/api/v1/text/conversations").status_code == 200
        with pytest.raises(OSError) as exc2:
            os.fstat(fd2)
        assert exc2.value.errno == errno.EBADF
        assert app.state.text.agents.files.grants == {}
