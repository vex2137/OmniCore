"""Regressions with synthetic models, local transports and fresh databases."""

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_audio_generation import make_fake_audio_cli, wait_audio_job
from test_text_generation import ProtocolTestEngine, create_manager
from test_vram_and_image import _make_fake_model, _write_fake_sd_cli

from omnicore.app import create_app
from omnicore.config import RuntimeConfig
from omnicore.text.artifacts import ArtifactStore, format_artifact_marker
from omnicore.text.conversations import ConversationExport
from omnicore.text.generation import GenerationRequest, clamp_max_tokens_for_context
from omnicore.text.types import GenerationParameters, TextChunk, TextError, TextMessage


def test_image_cancel_waiter_preserves_owner_and_zero_seed(tmp_path):
    cli = _write_fake_sd_cli(tmp_path / "sd-cli", step_delay=0.07)
    server = _write_fake_sd_cli(tmp_path / "sd-server")
    _make_fake_model(tmp_path / "image_models", "fake.safetensors")
    app = create_app(RuntimeConfig(data_dir=tmp_path, ollama_enabled=False, sd_cli=cli))
    app.state.image.engine.server_executable = server
    with TestClient(app, base_url="http://localhost") as client:
        diag = client.get("/api/v1/images/engines").json()
        assert diag["execution_mode"] == "one_shot_cli" and not diag["persistent_server_ready"]
        assert diag["mode"] == "cli"
        assert diag["candidates"][0]["error_code"] == "image_cli_unsupported"
        model = client.get("/api/v1/images/models").json()[0]["id"]
        base = "/api/v1/images/generations"

        def start():
            response = client.post(
                base, json={"model_id": model, "prompt": "tree", "steps": 8, "seed": 0}
            )
            assert response.status_code == 202
            return response.json()["id"]

        first = start()
        deadline = time.monotonic() + 8
        while not app.state.image.engine.process and time.monotonic() < deadline:
            time.sleep(0.01)
        owner = app.state.image.engine.process
        assert owner is not None
        second = start()
        assert client.get(f"{base}/{second}").json()["state"] == "queued"
        assert client.post(f"{base}/{second}/cancel").json()["state"] == "cancelled"
        assert app.state.image.engine.process is owner
        while time.monotonic() < deadline:
            final = client.get(f"{base}/{first}").json()
            if final["state"] in {"completed", "failed", "cancelled", "interrupted"}:
                break
            time.sleep(0.02)
        assert final["state"] == "completed"
        assert app.state.image.engine.loaded_model is None
        assert client.get("/api/v1/images/gallery").json()[0]["seed"] == 0


def test_immediate_cancel_releases_capacity(tmp_path):
    async def exercise():
        manager, conv = create_manager(tmp_path, ProtocolTestEngine())
        for i in range(20):
            job = await manager.submit(
                conv.id, GenerationRequest(content="abc", request_key=str(i))
            )
            assert (await manager.cancel(job.id)).state == "cancelled"
            assert job.id not in manager.tasks
        last = await manager.submit(conv.id, GenerationRequest(content="next", request_key="next"))
        await manager.tasks[last.id]
        result = manager.record(last.id)
        assert result.state == "completed" and result.queue_seconds >= 0
        assert result.output_tokens == 2
        await manager.close()

    asyncio.run(exercise())


def test_edited_history_usage_and_purge(tmp_path):
    class Stream(ProtocolTestEngine):
        async def stream(self, model, messages, parameters):
            self.messages = messages
            yield TextChunk(content="several words in one chunk")
            yield TextChunk(content=" and more")

    async def exercise():
        engine = Stream()
        manager, conv = create_manager(tmp_path, engine)
        history = manager.history
        user = history.add_message(conv.id, "user", "oldmarker")
        answer = history.add_message(conv.id, "assistant", "ok")
        manager.store.save_conversation_summary(conv.id, "oldmarker", answer.id, message_count=2)
        history.update_message(conv.id, user.id, "newmarker Straße")
        assert manager.store.get_conversation_summary(conv.id) is None
        assert [c.id for c in history.list("STRASSE")] == [conv.id]
        job = await manager.submit(
            conv.id, GenerationRequest(content="next", request_key="updated")
        )
        await manager.tasks[job.id]
        result = manager.record(job.id)
        prompt = " ".join(m.content for m in engine.messages)
        assert "newmarker" in prompt and "oldmarker" not in prompt
        assert result.state == "completed"
        assert result.output_tokens is result.total_tokens is result.tokens_per_second is None
        other = history.create(model_id=conv.model_id)
        keep = await manager.submit(other.id, GenerationRequest(content="keep", request_key="keep"))
        await manager.tasks[keep.id]
        history.delete(conv.id)
        assert manager.record(keep.id).state == "completed"
        history.clear_messages(other.id)
        with manager.store.db.connect() as conn:
            assert not conn.execute("SELECT id FROM text_jobs WHERE kind='generation'").fetchall()
            assert not conn.execute("SELECT job_id FROM text_generation_keys").fetchall()
        await manager.close()

    asyncio.run(exercise())


def test_continuation_rejects_stale_parent_and_survives_branch(tmp_path):
    class Capture(ProtocolTestEngine):
        async def stream(self, model, messages, parameters):
            self.prompt = [m.content for m in messages]
            yield TextChunk(content="remainder")

    async def exercise():
        engine = Capture()
        manager, conv = create_manager(tmp_path, engine)
        history = manager.history
        history.add_message(conv.id, "user", "question")
        history.add_message(
            conv.id, "assistant", "beginning", status="cancelled", generation_id="original"
        )
        req = GenerationRequest(
            content="Continue", request_key="valid", continue_generation_id="original"
        )
        job = await manager.submit(conv.id, req)
        await manager.tasks[job.id]
        assert engine.prompt[-3:] == ["question", "beginning", "Continue"]
        assert (await manager.submit(conv.id, req)).id == job.id
        with pytest.raises(TextError, match="continuation_unavailable"):
            await manager.submit(conv.id, req.model_copy(update={"request_key": "stale"}))
        for item in [conv, history.branch(conv.id)]:
            messages = history.messages(item.id)
            assert len(messages) == 4 and messages[2].continuation_of == messages[1].id
        await manager.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("runner", ["piper", "bark"])
def test_audio_mode_checked_before_enqueue(tmp_path, runner):
    app = create_app(
        RuntimeConfig(
            data_dir=tmp_path / "data",
            audio_cli=make_fake_audio_cli(tmp_path, name=runner),
            ffmpeg_bin=tmp_path / "absent",
            ollama_enabled=False,
        )
    )
    with TestClient(app, base_url="http://localhost") as client:
        for extra in ({}, {"backend_id": "local-subprocess"}):
            result = client.post(
                "/api/v1/audio/jobs", json={"mode": "music", "prompt": "drums", **extra}
            )
            assert result.status_code == 422
            assert result.json()["error"]["code"] == "audio_mode_unsupported"
        assert not app.state.audio.generations.tasks
        tts = client.post(
            "/api/v1/audio/jobs",
            json={"mode": "tts", "text": "Hello", "seed": 0, "output_format": "wav"},
        )
        assert tts.status_code == 202
        job = wait_audio_job(client, tts.json()["id"])
        assert job["state"] == "completed" and job["resolved_seed"] == 0


def test_patch_preserves_nested_settings_and_explicit_clear(client):
    base = "/api/v1/text/conversations"
    initial = client.post(
        base, json={"title": "test", "parameters": {"threads": 7, "min_p": 0.12, "max_tokens": -1}}
    ).json()
    path = base + "/" + initial["id"]
    saved = client.patch(path, json={"parameters": {"temperature": 0.2}}).json()
    assert saved["parameters"] == {**initial["parameters"], "temperature": 0.2}
    cleared = client.patch(path, json={"parameters": {"min_p": None}}).json()
    assert cleared["parameters"] == {**saved["parameters"], "min_p": None}


def test_artifact_history_remaps_and_branches(tmp_path):
    manager, conv = create_manager(tmp_path, ProtocolTestEngine())
    history = manager.history
    store = ArtifactStore(manager.store.db)
    store.initialize()
    first = store.create_or_update(conv.id, "info.txt", "one")
    msg = history.add_message(conv.id, "assistant", format_artifact_marker(first))
    second = store.create_or_update(conv.id, "info.txt", "two")
    history.add_message(conv.id, "assistant", format_artifact_marker(second))
    doc = history.export(conv.id)
    assert doc.schema_version == 2
    legacy = history.export(conv.id, include_artifacts=False)
    assert legacy.schema_version == 1 and not legacy.artifacts
    data = json.loads(doc.model_dump_json())
    for item in [
        history.branch(conv.id),
        history.import_json(ConversationExport.model_validate(data)),
    ]:
        copied = store.get(item.id, "info.txt")
        assert copied.id != first.id
        assert [v.content for v in copied.versions] == ["one", "two"]
        for message in history.messages(item.id):
            assert copied.id in message.content and first.id not in message.content
    cut = history.branch(conv.id, up_to_message_id=msg.id)
    assert store.get(cut.id, "info.txt").version == 1
    data["artifacts"][0]["versions"][0]["version"] = 3
    with pytest.raises(ValidationError):
        ConversationExport.model_validate(data)
    del data["artifacts"]
    assert not ConversationExport.model_validate(data).artifacts


def test_last_turn_over_context_is_never_silently_truncated():
    message = TextMessage(role="user", content="long " * 3000)
    with pytest.raises(TextError, match="context_limit_exceeded") as exc:
        clamp_max_tokens_for_context([message], GenerationParameters(), 2048)
    assert "limit=2048" in exc.value.detail and "last=" in exc.value.detail
    assert len(message.content) == 15000


def test_context_preview_uses_same_history_without_mutation(client):
    base = "/api/v1/text/conversations"
    conv = client.post(base, json={"title": "Test"}).json()
    path = base + "/" + conv["id"]
    before = client.get(path + "/export").json()
    response = client.post(
        path + "/context-preview",
        json={
            "content": "private draft " * 500,
            "context_size": 512,
            "system_prompt": "private instruction",
        },
    )
    assert response.status_code == 200
    preview = response.json()
    assert preview["estimated_tokens"] > 512
    assert preview["draft_tokens"] > preview["system_tokens"] > 0
    assert "private" not in response.text
    assert client.get(path + "/export").json() == before


def test_vram_waiting_order_and_cancel():
    from omnicore.events import EventHub
    from omnicore.vram import VRAMOrchestrator

    async def devices():
        return []

    async def exercise():
        orch = VRAMOrchestrator(EventHub(), idle_unload_seconds=0, vram_devices_fn=devices)

        async def use(workload):
            async with orch.use(workload):
                pass

        async with orch.use("text"):
            first = asyncio.create_task(use("video"))
            second = asyncio.create_task(use("audio"))
            await asyncio.sleep(0)
            assert orch.snapshot_sync().waiting_workloads == ["video", "audio"]
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert orch.snapshot_sync().waiting_workloads == ["audio"]
        await second
        assert not orch.snapshot_sync().waiting_workloads
        await orch.close()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("style", "advertised", "expected"),
    [
        ("generic", ["tts", "unknown"], ["tts"]),
        ("generic", [], []),
        ("openai", ["tts", "music"], ["tts"]),
    ],
)
def test_audio_health_modes_are_intersected_with_protocol(style, advertised, expected):
    import httpx

    from omnicore.audio.backends import ExternalHttpAudioBackend

    def handler(request):
        return httpx.Response(200, json={"status": "ok", "supported_modes": advertised})

    backend = ExternalHttpAudioBackend(
        endpoint_url="http://127.0.0.1:8091/v1/audio",
        api_style=style,
        transport=httpx.MockTransport(handler),
    )
    result = asyncio.run(backend.probe())
    assert result.available and result.supported_modes == expected


def test_web_shell_bindings_layout_and_locales():
    import re

    from scripts.web_dom_types import WEB, Shell, declarations

    shell = Shell()
    shell.feed((WEB / "index.html").read_text())
    assert (WEB / "dom.d.ts").read_text() == declarations()
    script = (WEB / "app.js").read_text()
    assert not set(re.findall(r'\$\("([\w-]+)"\)', script)).difference(shell.tags)
    css = (WEB / "styles.css").read_text()
    mobile = css.split("@media (max-width: 720px)")[-1]
    assert ".chat-composer-inner .composer-input" in mobile
    assert "flex: 1 0 100%" in mobile and "flex-wrap: wrap" in mobile
    strings = (WEB / "i18n.js").read_text()
    for key in ["thinking_label", "stop_continue", "continue_segment", "continuation_instruction"]:
        assert strings.count(f'"chat.{key}"') == 2


def test_paginated_search_matches_literal_text_and_title(client):
    base = "/api/v1/text/conversations"
    ids = [
        client.post(base, json={"title": title}).json()["id"] for title in ["a", "Straße_%", "b"]
    ]
    for key in ids[::2]:
        assert (
            client.post(f"{base}/{key}/messages", json={"content": "Straße_%"}).status_code == 201
        )
    result = client.get(base, params={"query": "STRASSE_%", "offset": 1, "limit": 1})
    assert [item["id"] for item in result.json()] == ids[1:2]
    assert client.get(base, params={"query": "STRAssE%"}).json() == []
    assert client.get(base, params={"offset": -1}).status_code == 422
