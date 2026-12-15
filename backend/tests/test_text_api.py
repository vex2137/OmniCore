import hashlib
import socket
import threading
import time
from dataclasses import replace

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from test_text_generation import ProtocolTestEngine
from test_text_models import synthetic_gguf

from omnicore.app import create_app
from omnicore.text.downloads import RemoteFile


@pytest.fixture
def text_app(config, tmp_path):
    root = tmp_path / "models"
    root.mkdir()
    path = root / "test.gguf"
    path.write_bytes(synthetic_gguf())
    config = replace(config, model_roots=(root,), ollama_enabled=False)
    app = create_app(config)
    app.state.text.engines["llama.cpp"] = ProtocolTestEngine()
    return app, path


def wait_job(client, job_id, state=None, prefix="generations"):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        record = client.get(f"/api/v1/text/{prefix}/{job_id}").json()
        if (
            record["state"] == state
            or state is None
            and record["state"] in {"completed", "failed", "cancelled", "interrupted"}
        ):
            return record
        time.sleep(0.01)
    raise AssertionError(f"Job did not reach expected state: {record}")


def create_chat(client, path):
    model = client.post("/api/v1/text/models/import", json={"path": str(path)})
    assert model.status_code == 201, model.text
    conversation = client.post(
        "/api/v1/text/conversations", json={"title": "Test", "model_id": model.json()["id"]}
    )
    assert conversation.status_code == 201, conversation.text
    return model.json(), conversation.json()


def test_complete_text_api_without_real_inference(text_app):
    app, path = text_app
    with TestClient(app, base_url="http://localhost") as client:
        model, conversation = create_chat(client, path)
        assert (
            client.get("/api/v1/text/models", params={"query": "fixture"}).json()[0]["id"]
            == model["id"]
        )
        response = client.post(
            f"/api/v1/text/conversations/{conversation['id']}/generations",
            json={"content": "Hi", "request_key": "api-once"},
        )
        assert response.status_code == 202
        job_id = response.json()["id"]
        record = wait_job(client, job_id)
        assert record["state"] == "completed" and record["content"] == "Hello world"
        response = client.get(f"/api/v1/text/generations/{job_id}/stream")
        assert response.headers["content-type"].startswith("text/event-stream")
        assert '"state": "completed"' in response.text
        messages = client.get(f"/api/v1/text/conversations/{conversation['id']}/messages").json()
        assert [m["role"] for m in messages] == ["user", "assistant"]
        document = client.get(f"/api/v1/text/conversations/{conversation['id']}/export").json()
        copied = client.post("/api/v1/text/conversations/import", json=document)
        assert copied.status_code == 201 and copied.json()["id"] != conversation["id"]
        assert len(client.get("/api/v1/text/conversations", params={"query": "Hello"}).json()) == 2
        assert (
            client.patch(
                f"/api/v1/text/conversations/{conversation['id']}",
                json={"title": "Renamed", "model_id": None},
            ).status_code
            == 200
        )
        assert (
            client.request("DELETE", f"/api/v1/text/models/{model['id']}", json={}).status_code
            == 200
        )
        assert path.exists()


def test_path_security_and_confirmation_errors_are_localized(text_app):
    app, path = text_app
    with TestClient(app, base_url="http://localhost") as client:
        response = client.post(
            "/api/v1/text/models/import",
            json={"path": "/etc/passwd"},
            headers={"Accept-Language": "pl"},
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "invalid_path"
        assert "Ścieżka" in response.json()["error"]["message"]
        assert (
            client.post(
                "/api/v1/text/downloads",
                json={"repository": "test/model", "filename": "test.gguf", "expected_size": 10},
            ).status_code
            == 409
        )
        assert client.post("/api/v1/text/models/sync-ollama").status_code == 503
        _, conversation = create_chat(client, path)
        assert (
            client.patch(
                f"/api/v1/text/conversations/{conversation['id']}", json={"title": None}
            ).status_code
            == 422
        )


def test_new_endpoints_preserve_authentication_and_do_not_expose_hf_token(config):
    secret = "privateTestValueNotAProductionCredential1234"
    config = replace(config, allow_remote=True, api_token=secret, hf_token=secret)
    assert secret not in repr(config)
    with TestClient(create_app(config), base_url="http://localhost") as client:
        for path in ["models", "engines", "conversations", "downloads", "generations/missing"]:
            response = client.get("/api/v1/text/" + path)
            assert response.status_code == 401 and secret not in response.text
        response = client.get("/api/v1/text/status", headers={"Authorization": f"Bearer {secret}"})
        assert response.status_code == 200 and secret not in response.text
        assert response.json()["generation_concurrency"] == 1


def test_model_defaults_and_generation_parameter_validation(text_app):
    app, path = text_app
    with TestClient(app, base_url="http://localhost") as client:
        model, _ = create_chat(client, path)
        assert (
            client.put(
                f"/api/v1/text/models/{model['id']}/parameters", json={"seed": 123}
            ).status_code
            == 200
        )
        conversation = client.post(
            "/api/v1/text/conversations", json={"model_id": model["id"]}
        ).json()
        assert conversation["parameters"]["seed"] == 123
        for parameters in [
            {"top_p": 2},
            {"gpu_layers": -1},
            {"context_size": 0},
            {"max_tokens": 0},
        ]:
            response = client.post(
                f"/api/v1/text/conversations/{conversation['id']}/generations",
                json={"content": "hi", "request_key": "invalid", "parameters": parameters},
            )
            assert response.status_code == 422
        assert client.get(f"/api/v1/text/conversations/{conversation['id']}/messages").json() == []


def test_websocket_disconnect_cancels_explicitly_watched_generation(text_app):
    app, path = text_app
    app.state.text.engines["llama.cpp"] = ProtocolTestEngine(wait=True)
    with TestClient(app, base_url="http://localhost") as client:
        _, conversation = create_chat(client, path)
        job = client.post(
            f"/api/v1/text/conversations/{conversation['id']}/generations",
            json={"content": "hi", "request_key": "ws-cancel"},
        ).json()
        wait_job(client, job["id"], "running")
        with client.websocket_connect("ws://localhost/api/v1/events") as websocket:
            assert websocket.receive_json()["type"] == "hello"
            websocket.send_json(
                {"type": "generation.watch", "job_id": job["id"], "cancel_on_disconnect": True}
            )
            assert websocket.receive_json()["type"] == "generation.updated"
        assert wait_job(client, job["id"])["state"] == "cancelled"
        assert client.get("/api/v1/health").status_code == 200


def test_hf_download_endpoints_with_controlled_transport(text_app, monkeypatch):
    app, _ = text_app
    app.state.text.engines["llama.cpp"] = ProtocolTestEngine()
    hub = app.state.text.downloads.hub
    payload = synthetic_gguf()
    source = RemoteFile(
        repository="test/model",
        filename="test.gguf",
        revision="a" * 40,
        size_bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
    )

    async def files(*args):
        return [source]

    monkeypatch.setattr(hub, "files", files)
    hub.client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=payload))
    )
    with TestClient(app, base_url="http://localhost") as client:
        response = client.post(
            "/api/v1/text/downloads",
            json={
                "repository": "test/model",
                "filename": "test.gguf",
                "expected_size": len(payload),
                "confirmed": True,
            },
        )
        assert response.status_code == 202
        record = wait_job(client, response.json()["id"], prefix="downloads")
        assert record["state"] == "completed" and record["integrity_verified"]
        assert (
            client.post("/api/v1/text/models/import", json={"path": record["path"]}).status_code
            == 201
        )


def test_sse_disconnect_cancels_with_real_http_connection(text_app):
    app, path = text_app
    app.state.text.engines["llama.cpp"] = ProtocolTestEngine(wait=True)
    # A real socket is required: an in-process ASGI client buffers streaming responses.
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, log_level="error", lifespan="on", timeout_graceful_shutdown=1)
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=3
        ) as client:
            deadline = time.monotonic() + 4
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started
            _, conversation = create_chat(client, path)
            job = client.post(
                f"/api/v1/text/conversations/{conversation['id']}/generations",
                json={"content": "hi", "request_key": "sse-cancel"},
            ).json()
            with client.stream("GET", f"/api/v1/text/generations/{job['id']}/stream") as response:
                assert response.status_code == 200
                assert next(response.iter_lines()).startswith("data:")
            result = wait_job(client, job["id"])
            assert result["state"] == "cancelled"
    finally:
        server.should_exit = True
        thread.join(timeout=3)
        if thread.is_alive():
            server.force_exit = True
            thread.join(timeout=10)
        sock.close()
    assert not thread.is_alive()


def test_independent_clients_share_history_detach_and_cancel(text_app):
    """Two real HTTP transports with a protocol engine, not real inference."""
    import json

    app, path = text_app
    app.state.text.engines["llama.cpp"] = ProtocolTestEngine(wait=True)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(
        uvicorn.Config(app, log_level="error", lifespan="on", timeout_graceful_shutdown=1)
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        with (
            httpx.Client(base_url=base, trust_env=False, timeout=5) as linux,
            httpx.Client(base_url=base, trust_env=False, timeout=5) as android,
        ):
            deadline = time.monotonic() + 5
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started
            model, conversation = create_chat(linux, path)
            cid = conversation["id"]
            assert any(c["id"] == cid for c in android.get("/api/v1/text/conversations").json())
            job = android.post(
                f"/api/v1/text/conversations/{cid}/generations",
                json={"content": "shared request", "request_key": "shared-clients"},
            ).json()
            route = f"/api/v1/text/generations/{job['id']}"
            wait_job(linux, job["id"], "running")
            with linux.stream("GET", route + "/stream?cancel_on_disconnect=false") as stream:
                assert stream.status_code == 200
                assert next(stream.iter_lines()).startswith("data:")
            assert android.get(route).json()["state"] == "running"
            # The busy conversation/model cannot be changed under the other client.
            assert linux.delete(f"/api/v1/text/conversations/{cid}").status_code == 409
            assert (
                linux.patch(f"/api/v1/text/conversations/{cid}", json={"title": "race"}).status_code
                == 409
            )
            assert (
                linux.put(f"/api/v1/text/models/{model['id']}/parameters", json={}).status_code
                == 409
            )
            with linux.stream("GET", route + "/stream?cancel_on_disconnect=false") as stream:
                iterator = stream.iter_lines()
                assert next(iterator).startswith("data:")
                assert android.post(route + "/cancel").json()["state"] == "cancelled"
                records = [json.loads(line[6:]) for line in iterator if line.startswith("data:")]
                assert records[-1]["state"] == "cancelled"
                assert all(
                    a["sequence"] <= b["sequence"]
                    for a, b in zip(records, records[1:], strict=False)
                )
            history = linux.get(f"/api/v1/text/conversations/{cid}/messages").json()
            assert history == android.get(f"/api/v1/text/conversations/{cid}/messages").json()
            assert history[-1]["status"] == "cancelled" and history[-1]["content"] == "Hello"
            assert len([m for m in history if m["role"] == "user"]) == 1
    finally:
        server.should_exit = True
        thread.join(timeout=3)
        if thread.is_alive():
            server.force_exit = True
            thread.join(timeout=10)
        sock.close()
    assert not thread.is_alive()


def test_hf_details_readme_and_sort_endpoints(client, app, monkeypatch):
    hub = app.state.text.downloads.hub

    async def search(query, sort):
        assert (query, sort) == ("model", "likes")
        return [{"repository": "author/model", "license": "mit"}]

    async def details(repository):
        return {"repository": repository, "revision": "a" * 40, "downloads": 17}

    async def readme(repository, revision):
        assert revision == "a" * 40
        return "# Model"

    monkeypatch.setattr(hub, "search", search)
    monkeypatch.setattr(hub, "details", details)
    monkeypatch.setattr(hub, "readme", readme)
    assert (
        client.get(
            "/api/v1/text/huggingface/search", params={"query": "model", "sort": "likes"}
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/v1/text/huggingface/details", params={"repository": "author/model"}
        ).json()["downloads"]
        == 17
    )
    assert (
        client.get(
            "/api/v1/text/huggingface/readme",
            params={"repository": "author/model", "revision": "a" * 40},
        ).json()["markdown"]
        == "# Model"
    )
    assert client.get("/api/v1/text/huggingface/search", params={"sort": "bad"}).status_code == 422


def test_context_settings_are_per_model_and_survive_restart(config):
    app = create_app(config)
    with TestClient(app, base_url="http://localhost") as client:
        store = app.state.text.store
        first = store.add_model(
            backend="ollama", location="one", name="One", size_bytes=0, format="Ollama"
        )
        second = store.add_model(
            backend="ollama", location="two", name="Two", size_bytes=0, format="Ollama"
        )
        first_url = f"/api/v1/text/models/{first.id}/context"
        second_url = f"/api/v1/text/models/{second.id}/context"
        assert client.get(first_url).json()["effective_tokens"] == 2048
        assert (
            client.put(first_url, json={"mode": "manual", "manual_tokens": 8192}).status_code == 200
        )
        assert (
            client.put(second_url, json={"mode": "manual", "manual_tokens": 4096}).status_code
            == 200
        )
        assert (
            client.put(second_url, json={"mode": "manual", "manual_tokens": 1_000_001}).status_code
            == 422
        )
    with TestClient(create_app(config), base_url="http://localhost") as client:
        assert client.get(first_url).json()["effective_tokens"] == 8192
        assert client.get(second_url).json()["effective_tokens"] == 4096
        assert client.put(second_url, json={"mode": "auto"}).status_code == 200
        assert client.get(second_url).json()["mode"] == "auto"
        assert client.get(first_url).json()["effective_tokens"] == 8192
        assert (
            client.put(second_url, json={"mode": "manual", "manual_tokens": 1_000_000}).status_code
            == 200
        )
        assert client.get(second_url).json()["effective_tokens"] == 1_000_000


def test_context_is_capped_to_known_model_limit(client, app):
    model = app.state.text.store.add_model(
        backend="llama.cpp",
        location="fixture",
        name="small",
        size_bytes=1,
        format="GGUF",
        metadata={"architecture": "llama", "metadata": {"llama.context_length": 1024}},
    )
    url = f"/api/v1/text/models/{model.id}/context"
    assert client.get(url).json()["effective_tokens"] == 1024
    assert client.put(url, json={"mode": "manual", "manual_tokens": 2048}).status_code == 422
    assert client.put(url, json={"mode": "manual", "manual_tokens": 512}).status_code == 200
    assert client.get(url).json()["effective_tokens"] == 512


def test_model_context_reaches_engine_when_generation_has_no_override(text_app):
    from omnicore.text.types import GenerationParameters

    class ContextEngine(ProtocolTestEngine):
        contexts = []

        async def load(self, path, parameters, file_descriptor=None):
            await super().load(path, parameters, file_descriptor)
            self.contexts.append(parameters.context_size)

    app, path = text_app
    engine = ContextEngine()
    app.state.text.engines["llama.cpp"] = engine
    with TestClient(app, base_url="http://localhost") as client:
        model, conversation = create_chat(client, path)
        url = f"/api/v1/text/models/{model['id']}/context"
        for index, size in enumerate((4096, 8192)):
            assert (
                client.put(url, json={"mode": "manual", "manual_tokens": size}).status_code == 200
            )
            response = client.post(
                f"/api/v1/text/conversations/{conversation['id']}/generations",
                json={"content": "hello", "request_key": f"context-{index}"},
            )
            assert response.status_code == 202
            assert wait_job(client, response.json()["id"])["state"] == "completed"
        assert engine.contexts == [4096, 8192]
        assert (
            GenerationParameters.model_validate(
                client.get(f"/api/v1/text/conversations/{conversation['id']}").json()["parameters"]
            ).context_size
            == 8192
        )


def test_pin_survives_restart_and_rename(config):
    with TestClient(create_app(config), base_url="http://localhost") as client:
        record = client.post("/api/v1/text/conversations", json={"title": "Keep"}).json()
        url = f"/api/v1/text/conversations/{record['id']}"
        assert client.patch(url, json={"pinned": True}).json()["pinned"]
        assert client.patch(url, json={"title": "Renamed"}).json()["pinned"]
    with TestClient(create_app(config), base_url="http://localhost") as client:
        assert client.get(url).json()["pinned"]
        assert not client.patch(url, json={"pinned": False}).json()["pinned"]


def test_refresh_model_entry_is_blocked_during_generation(text_app):
    app, path = text_app
    app.state.text.engines["llama.cpp"] = ProtocolTestEngine(wait=True)
    with TestClient(app, base_url="http://localhost") as client:
        model = client.post("/api/v1/text/models/import", json={"path": str(path)}).json()
        conversation = client.post(
            "/api/v1/text/conversations", json={"model_id": model["id"]}
        ).json()
        job = client.post(
            f"/api/v1/text/conversations/{conversation['id']}/generations",
            json={"content": "Wait", "request_key": "refresh-busy"},
        ).json()
        wait_job(client, job["id"], "running")
        response = client.post(
            "/api/v1/text/models/import", json={"path": str(path), "refresh_existing": True}
        )
        assert response.status_code == 409
        client.post(f"/api/v1/text/generations/{job['id']}/cancel")
        assert (
            client.post(
                "/api/v1/text/models/import", json={"path": str(path), "refresh_existing": True}
            ).status_code
            == 201
        )


def test_auto_context_estimates_from_gguf_limit_and_memory_budget():
    from omnicore.text.context import context_settings

    # 1. Unknown limit or zero size falls back safely to 2048
    fallback_model = {"size_bytes": 0, "metadata": {}}
    s_fallback = context_settings(fallback_model)
    assert s_fallback["effective_tokens"] == 2048
    assert s_fallback["auto_reason"] == "safe_fallback"

    # 2. 1.8 GB GGUF model with 32K declared limit and 8 GB available memory -> selects 32768
    small_gguf = {
        "size_bytes": int(1.8 * 1024**3),
        "metadata": {
            "architecture": "lfm2",
            "metadata": {"lfm2.context_length": 32768},
        },
    }
    s_ample = context_settings(small_gguf, available_memory_bytes=8 * 1024**3)
    assert s_ample["mode"] == "auto"
    assert s_ample["auto_reason"] == "memory_estimated"
    assert s_ample["effective_tokens"] == 32768
    assert not s_ample["memory_warning"]

    # 3. Tight memory budget (2.8 GB available for 1.8 GB model) -> caps auto context to 2048
    s_tight = context_settings(small_gguf, available_memory_bytes=int(2.8 * 1024**3))
    assert s_tight["effective_tokens"] == 2048
    assert s_tight["auto_reason"] == "memory_estimated"

    # 4. Manual 32768 under tight memory triggers memory_warning
    manual_tight = {
        **small_gguf,
        "metadata": {
            **small_gguf["metadata"],
            "desktop_context": {"mode": "manual", "manual_tokens": 32768},
        },
    }
    s_warn = context_settings(manual_tight, available_memory_bytes=int(2.8 * 1024**3))
    assert s_warn["effective_tokens"] == 32768
    assert s_warn["memory_warning"] is True


def test_delete_all_conversations_endpoint_checks_idle_and_preserves_models(text_app):
    app, path = text_app
    app.state.text.engines["llama.cpp"] = ProtocolTestEngine(wait=True)
    with TestClient(app, base_url="http://localhost") as client:
        model, c1 = create_chat(client, path)
        c2 = client.post(
            "/api/v1/text/conversations", json={"model_id": model["id"], "title": "Second"}
        ).json()
        app.state.text.agents.grant_folder(c2["id"], str(path.parent))
        assert len(app.state.text.agents.files.grants) == 1

        job = client.post(
            f"/api/v1/text/conversations/{c1['id']}/generations",
            json={"content": "active", "request_key": "busy-delete-all"},
        ).json()
        wait_job(client, job["id"], "running")

        busy = client.delete("/api/v1/text/conversations")
        assert busy.status_code == 409
        assert busy.json()["error"]["code"] == "conversation_busy"

        client.post(f"/api/v1/text/generations/{job['id']}/cancel")
        wait_job(client, job["id"], "cancelled")

        removed = client.delete("/api/v1/text/conversations")
        assert removed.status_code == 200
        assert removed.json()["status"] == "removed"
        assert removed.json()["deleted"] == 2
        assert client.get("/api/v1/text/conversations").json() == []
        assert len(app.state.text.agents.files.grants) == 0
        models = client.get("/api/v1/text/models").json()
        assert any(m["id"] == model["id"] for m in models)
        assert path.exists()


def test_context_settings_uses_vram_for_gpu_and_preserves_manual_and_cpu(monkeypatch):
    import omnicore.text.context as ctx_mod

    monkeypatch.setattr(ctx_mod, "_system_vram_total_bytes", lambda: 8188 * 1024**2)
    monkeypatch.setattr(ctx_mod, "_system_available_memory_bytes", lambda: 26 * 1024**3)

    deepseek_9b = {
        "backend": "llama.cpp",
        "size_bytes": 5_629_111_584,
        "metadata": {
            "architecture": "qwen35",
            "metadata": {
                "qwen35.context_length": 262144,
                "qwen35.block_count": 33,
                "qwen35.full_attention_interval": 4,
                "qwen35.attention.head_count_kv": 4,
                "qwen35.attention.key_length": 256,
                "qwen35.attention.value_length": 256,
            },
        },
    }
    gpu_auto = ctx_mod.context_settings(deepseek_9b, device="auto", gpu_offload_mode="auto")
    assert gpu_auto["memory_kind"] == "vram"
    assert gpu_auto["effective_tokens"] == 16384

    cpu_auto = ctx_mod.context_settings(deepseek_9b, device="cpu", gpu_offload_mode="cpu")
    assert cpu_auto["memory_kind"] == "ram"
    assert cpu_auto["effective_tokens"] == 131072

    manual = {
        **deepseek_9b,
        "metadata": {
            **deepseek_9b["metadata"],
            "desktop_context": {"mode": "manual", "manual_tokens": 8192},
        },
    }
    manual_res = ctx_mod.context_settings(manual, device="auto", gpu_offload_mode="auto")
    assert manual_res["effective_tokens"] == 8192


def test_per_model_gpu_offload_endpoint_persists_resists_rescan_and_drives_llama_args(text_app):
    class RecordingEngine(ProtocolTestEngine):
        def __init__(self):
            super().__init__()
            self.loaded_parameters = []

        async def load(self, path, parameters, file_descriptor=None):
            await super().load(path, parameters, file_descriptor=file_descriptor)
            self.loaded_parameters.append(parameters)

    app, path = text_app
    engine = RecordingEngine()
    app.state.text.engines["llama.cpp"] = engine
    with TestClient(app, base_url="http://localhost") as client:
        model, conversation = create_chat(client, path)

        initial_ctx = client.get(f"/api/v1/text/models/{model['id']}/context")
        assert initial_ctx.status_code == 200
        assert initial_ctx.json()["gpu"]["configured"] is False
        assert initial_ctx.json()["gpu"]["gpu_offload_mode"] == "auto"

        saved_manual = client.put(
            f"/api/v1/text/models/{model['id']}/gpu",
            json={"gpu_offload_mode": "manual", "gpu_layers": 21, "device": "auto"},
        )
        assert saved_manual.status_code == 200
        assert saved_manual.json()["metadata"]["desktop_gpu"] == {
            "gpu_offload_mode": "manual",
            "gpu_layers": 21,
            "device": "auto",
        }
        manual_gpu = client.get(f"/api/v1/text/models/{model['id']}/context").json()["gpu"]
        assert manual_gpu["configured"] is True
        assert manual_gpu["gpu_offload_mode"] == "manual"
        assert manual_gpu["gpu_layers"] == 21
        assert manual_gpu["device"] == "auto"

        # Rescan / re-import must preserve desktop_gpu metadata.
        reimported = client.post("/api/v1/text/models/import", json={"path": str(path)})
        assert reimported.status_code == 201
        assert app.state.text.store.model(model["id"]).metadata["desktop_gpu"] == {
            "gpu_offload_mode": "manual",
            "gpu_layers": 21,
            "device": "auto",
        }

        gen_manual = client.post(
            f"/api/v1/text/conversations/{conversation['id']}/generations",
            json={"content": "Test GPU manual", "request_key": "gpu-manual-key"},
        )
        assert gen_manual.status_code == 202
        assert wait_job(client, gen_manual.json()["id"])["state"] == "completed"
        assert engine.loaded_parameters[-1].gpu_offload_mode == "manual"
        assert engine.loaded_parameters[-1].gpu_layers == 21
        assert engine.loaded_parameters[-1].device == "auto"

        saved_cpu = client.put(
            f"/api/v1/text/models/{model['id']}/gpu",
            json={"gpu_offload_mode": "cpu", "gpu_layers": 0, "device": "cpu"},
        )
        assert saved_cpu.status_code == 200
        assert saved_cpu.json()["metadata"]["desktop_gpu"] == {
            "gpu_offload_mode": "cpu",
            "gpu_layers": 0,
            "device": "cpu",
        }
        cpu_gpu = client.get(f"/api/v1/text/models/{model['id']}/context").json()["gpu"]
        assert cpu_gpu["gpu_offload_mode"] == "cpu"
        assert cpu_gpu["gpu_layers"] == 0
        assert cpu_gpu["device"] == "cpu"

        gen_cpu = client.post(
            f"/api/v1/text/conversations/{conversation['id']}/generations",
            json={"content": "Test GPU cpu", "request_key": "gpu-cpu-key"},
        )
        assert gen_cpu.status_code == 202
        assert wait_job(client, gen_cpu.json()["id"])["state"] == "completed"
        assert engine.loaded_parameters[-1].gpu_offload_mode == "cpu"
        assert engine.loaded_parameters[-1].gpu_layers == 0
        assert engine.loaded_parameters[-1].device == "cpu"


def test_gpu_max_normalization_applied_reason_and_per_model_isolation(text_app):
    class LiveRecordingEngine(ProtocolTestEngine):
        def __init__(self):
            super().__init__()
            self.loaded_parameters = []

        async def capabilities(self, _path):
            return ["text"]

        async def load(self, path, parameters, file_descriptor=None):
            await super().load(path, parameters, file_descriptor=file_descriptor)
            self.loaded_parameters.append(parameters)
            self.model = str(path)
            self.parameters = (
                str(path),
                parameters.context_size,
                parameters.gpu_layers,
                "CUDA0" if parameters.device != "cpu" else "cpu",
                "mock",
            )
            self.offload_mode = parameters.gpu_offload_mode
            self.execution_device = "CUDA0" if parameters.device != "cpu" else "cpu"
            self.offloaded_layers = 0 if parameters.device == "cpu" else 30
            self.total_layers = 34
            self.offload_reason = (
                "cpu_mode" if parameters.device == "cpu" else "vram_partial_offload"
            )
            self.fallback_reason = None

            class _Proc:
                returncode = None

            self.process = _Proc()

    app, path_a = text_app
    path_b = path_a.parent / "qwen-4b.gguf"
    path_b.write_bytes(path_a.read_bytes())
    engine = LiveRecordingEngine()
    app.state.text.llama = engine
    app.state.text.engines["llama.cpp"] = engine

    with TestClient(app, base_url="http://localhost") as client:
        model_a, _ = create_chat(client, path_a)
        imp_b = client.post("/api/v1/text/models/import", json={"path": str(path_b)})
        assert imp_b.status_code == 201
        model_b = imp_b.json()

        # Max mode with stale gpu_layers=0/device=cpu normalizes to 99/auto.
        res_max = client.put(
            f"/api/v1/text/models/{model_b['id']}/gpu",
            json={"gpu_offload_mode": "max", "gpu_layers": 0, "device": "cpu"},
        )
        assert res_max.status_code == 200
        assert res_max.json()["metadata"]["desktop_gpu"] == {
            "gpu_offload_mode": "max",
            "gpu_layers": 99,
            "device": "auto",
        }
        # Persist explicit manual context for Model A and load it.
        ctx_put_a = client.put(
            f"/api/v1/text/models/{model_a['id']}/context",
            json={"mode": "manual", "manual_tokens": 4096},
        )
        assert ctx_put_a.status_code == 200
        load_a = client.post(
            f"/api/v1/text/models/{model_a['id']}/load",
            json={
                "context_size": 4096,
                "gpu_offload_mode": "auto",
                "gpu_layers": 99,
                "device": "auto",
            },
        )
        assert load_a.status_code == 200, load_a.text

        ctx_a = client.get(f"/api/v1/text/models/{model_a['id']}/context").json()
        assert ctx_a["active"] is True
        assert ctx_a["applied_tokens"] == 4096
        assert ctx_a["gpu"]["applied_reason"] == "vram_partial_offload"
        assert ctx_a["gpu"]["applied_offloaded_layers"] == 30
        assert ctx_a["gpu"]["applied_total_layers"] == 34

        # Querying Model B must NOT report Model A's running state as Model B's own applied state.
        ctx_b = client.get(f"/api/v1/text/models/{model_b['id']}/context").json()
        assert ctx_b["active"] is False
        assert ctx_b["applied_tokens"] is None
        assert ctx_b["loaded_model_name"] == model_a["name"]
        assert ctx_b["gpu"]["gpu_offload_mode"] == "max"
        assert ctx_b["gpu"]["gpu_layers"] == 99
        assert ctx_b["gpu"]["applied_offloaded_layers"] is None
        assert ctx_b["gpu"]["active_other_model"] == model_a["name"]


def test_model_context_reports_vram_breakdown(text_app, monkeypatch):
    from omnicore.schemas import ResourceUsage
    from omnicore.text import nvidia

    class VramReportingEngine(ProtocolTestEngine):
        async def capabilities(self, _path):
            return ["text"]

        async def load(self, path, parameters, file_descriptor=None):
            await super().load(path, parameters, file_descriptor=file_descriptor)
            self.model = str(path)
            self.parameters = (
                str(path),
                parameters.context_size,
                parameters.gpu_layers,
                "CUDA0",
                "mock",
            )
            self.execution_device = "CUDA0"
            self.offloaded_layers = 24
            self.total_layers = 24
            self.offload_mode = "auto"
            self.offload_reason = "fits_in_vram"
            self.fallback_reason = None

            class _Proc:
                returncode = None
                pid = 42

            self.process = _Proc()

        async def resources(self):
            return ResourceUsage(ram_bytes=256 * 1024**2, vram_bytes=1500 * 1024**2)

    async def fake_query(arguments):
        if "--query-compute-apps=pid,used_memory" in arguments:
            return [["42", "1500"], ["99", "4500"]]
        return [["0", "NVIDIA GeForce RTX 4060", "8188", "2188", "570.0"]]

    monkeypatch.setattr(nvidia, "query", fake_query)

    app, path = text_app
    engine = VramReportingEngine()
    app.state.text.llama = engine
    app.state.text.engines["llama.cpp"] = engine
    with TestClient(app, base_url="http://localhost") as client:
        model, conversation = create_chat(client, path)
        job = client.post(
            f"/api/v1/text/conversations/{conversation['id']}/generations",
            json={"content": "Warmup", "request_key": "vram-breakdown"},
        )
        assert job.status_code == 202
        assert wait_job(client, job.json()["id"])["state"] == "completed"
        assert engine.process is not None, f"process=None model={engine.model!r}"
        assert engine.model is not None

        ctx = client.get(f"/api/v1/text/models/{model['id']}/context")
        assert ctx.status_code == 200
        payload = ctx.json()
        gpu = payload["gpu"]
        assert gpu["vram_total_bytes"] == 8188 * 1024**2
        assert gpu["vram_free_bytes"] == 2188 * 1024**2
        assert gpu["vram_used_bytes"] == 6000 * 1024**2
        assert gpu["engine_vram_bytes"] == 1500 * 1024**2, (
            f"active={payload.get('active')} gpu={gpu}"
        )
        assert gpu["external_vram_bytes"] == 4500 * 1024**2, payload
        assert "model_estimated_vram_bytes" in gpu
        assert gpu["model_estimated_vram_bytes"] is None or gpu["model_estimated_vram_bytes"] >= 0


def test_clear_conversation_messages_preserves_conversation_and_settings(text_app):
    app, path = text_app
    with TestClient(app, base_url="http://localhost") as client:
        _, conversation = create_chat(client, path)
        cid = conversation["id"]
        client.patch(
            f"/api/v1/text/conversations/{cid}",
            json={"title": "Keep Settings", "parameters": {"temperature": 0.42}},
        )
        job = client.post(
            f"/api/v1/text/conversations/{cid}/generations",
            json={"content": "Hello clear test", "request_key": "clear-msg-1"},
        )
        assert job.status_code == 202
        assert wait_job(client, job.json()["id"])["state"] == "completed"
        assert len(client.get(f"/api/v1/text/conversations/{cid}/messages").json()) >= 2

        cleared = client.delete(f"/api/v1/text/conversations/{cid}/messages")
        assert cleared.status_code == 200
        body = cleared.json()
        assert body["status"] == "cleared"
        assert body["deleted"] >= 2

        assert client.get(f"/api/v1/text/conversations/{cid}/messages").json() == []
        conv_after = client.get(f"/api/v1/text/conversations/{cid}")
        assert conv_after.status_code == 200
        assert conv_after.json()["title"] == "Keep Settings"
        assert conv_after.json()["parameters"]["temperature"] == 0.42


def test_context_api_allows_extended_256k_with_rope_scaling_and_accounts_for_kv_ram(
    client, app, monkeypatch
):
    import omnicore.text.context as ctx_mod

    monkeypatch.setattr(ctx_mod, "_system_vram_total_bytes", lambda: 8188 * 1024**2)
    monkeypatch.setattr(ctx_mod, "_system_available_memory_bytes", lambda: 26 * 1024**3)

    model = app.state.text.store.add_model(
        backend="llama.cpp",
        location="fixture-yarn",
        name="Dense-8B-32K",
        size_bytes=int(4.5 * 1024**3),
        format="GGUF",
        metadata={
            "architecture": "llama",
            "metadata": {
                "llama.context_length": 32768,
                "llama.block_count": 32,
                "llama.attention.head_count_kv": 8,
                "llama.attention.key_length": 128,
                "llama.attention.value_length": 128,
            },
        },
    )
    model.parameters = {"cache_type_k": "q4_0", "cache_type_v": "q4_0"}
    app.state.text.store.update_model(model)
    url = f"/api/v1/text/models/{model.id}/context"

    # Without RoPE scaling, exceeding native 32768 still returns 422.
    assert client.put(url, json={"mode": "manual", "manual_tokens": 131072}).status_code == 422

    # With rope_scaling="yarn", up to 262144 is accepted cleanly.
    ok = client.put(url, json={"mode": "manual", "manual_tokens": 262144, "rope_scaling": "yarn"})
    assert ok.status_code == 200
    info_gpu = client.get(url).json()
    assert info_gpu["effective_tokens"] == 262144
    assert info_gpu["extended_maximum"] == 262144
    est_gpu_vram = info_gpu["gpu"]["model_estimated_vram_bytes"]
    assert est_gpu_vram is not None

    # Switching KV cache to RAM (kv_offload=False) drops GPU VRAM estimate to weights only.
    stored = app.state.text.store.model(model.id)
    stored.parameters = {**stored.parameters, "kv_offload": False}
    app.state.text.store.update_model(stored)
    info_ram = client.get(url).json()
    assert info_ram["memory_kind"] == "ram"
    assert info_ram["gpu"]["model_estimated_vram_bytes"] < est_gpu_vram
