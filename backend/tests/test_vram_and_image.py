"""Tests for VRAM Orchestrator, stable-diffusion.cpp engine, async image API, and cancellation."""

from __future__ import annotations

import asyncio
import json
import stat
import sys
import textwrap
import time
from pathlib import Path

from fastapi.testclient import TestClient

from omnicore.app import create_app
from omnicore.config import RuntimeConfig
from omnicore.events import EventHub
from omnicore.image.engine import (
    is_stable_diffusion_help,
    parse_progress_line,
)
from omnicore.vram import VRAMConfigUpdate, VRAMOrchestrator

# Minimal valid 1x1 PNG binary
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _write_fake_sd_cli(path: Path, *, step_delay: float = 0.03, oom: bool = False) -> Path:
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import os, signal, sys, time
        args = sys.argv[1:]
        if "--help" in args or "-h" in args:
            print("stable-diffusion.cpp version: test-cuda-1.1")
            print("  --diffusion-model PATH")
            print("  --cfg-scale SCALE")
            print("  --sampling-method METHOD")
            print("  --steps N")
            print("  --vae-tiling")
            sys.exit(0)

        out = None
        steps = 4
        for idx, arg in enumerate(args):
            if arg == "-o" and idx + 1 < len(args):
                out = args[idx + 1]
            elif arg == "--steps" and idx + 1 < len(args):
                steps = int(args[idx + 1])

        print("loading model tensors...", flush=True)
        time.sleep({step_delay})
        if {oom!r}:
            print("ggml_backend_cuda_buffer_type_alloc_buffer: out of memory", flush=True)
            sys.exit(1)

        print("sampling started", flush=True)
        for s in range(1, steps + 1):
            time.sleep({step_delay})
            print(f"|====>      | {{s}}/{{steps}} - 0.10s/it", flush=True)
        print("decoding latent with vae...", flush=True)
        time.sleep({step_delay})
        if out:
            with open(out, "wb") as f:
                f.write({TINY_PNG!r})
        sys.exit(0)
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def _make_fake_model(directory: Path, name: str = "sdxl-turbo-q8.gguf") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    model_file = directory / name
    model_file.write_bytes(b"GGUF" + b"\x00" * 128)
    return model_file


def test_help_detection_rejects_rust_sd_and_accepts_sd_cpp():
    rust_sd_help = "sd v1.0.0\n\nUsage: sd [OPTIONS] <FIND> <REPLACE_WITH> [FILES]...\n"
    assert not is_stable_diffusion_help(rust_sd_help)
    sd_cpp_help = (
        "usage: sd-cli [arguments]\n"
        "  -m, --model PATH\n"
        "  --diffusion-model PATH\n"
        "  --cfg-scale FLOAT\n"
        "  --steps INT\n"
        "  --sampling-method METHOD\n"
        "  --vae-tiling\n"
    )
    assert is_stable_diffusion_help(sd_cpp_help)


def test_progress_line_parser_extracts_phases_and_steps():
    assert parse_progress_line("INFO loading model weights from file.safetensors", 20) == (
        "loading_model",
        None,
        None,
    )
    assert parse_progress_line("|======>   | 7/20 - 0.85s/it", 20) == ("running", 7, 20)
    assert parse_progress_line("sampling step 15/20", 20) == ("running", 15, 20)
    assert parse_progress_line("decoding latent with VAE", 20) == ("decoding", None, None)


def test_vram_orchestrator_exclusive_switching_and_idle_auto_unload():
    async def exercise():
        hub = EventHub()
        events = []
        state = {
            "llm_loaded": True,
            "llm_pid": 4242,
            "img_loaded": False,
            "gpu_free": 2_000_000_000,  # ~6 GB used out of 8 GB
            "gpu_total": 8_000_000_000,
        }

        async def fake_devices():
            return [
                {
                    "index": 0,
                    "name": "NVIDIA GeForce RTX 4060",
                    "total_bytes": state["gpu_total"],
                    "free_bytes": state["gpu_free"],
                    "driver_version": "565.57",
                }
            ]

        async def fake_proc_mem(pid: int):
            if pid == state["llm_pid"] and state["llm_loaded"]:
                return 5_000_000_000
            return None

        unloaded_text = 0
        unloaded_image = 0

        async def unload_text():
            nonlocal unloaded_text
            unloaded_text += 1
            pid = state["llm_pid"]
            state["llm_loaded"] = False
            state["gpu_free"] = 7_500_000_000  # 5.5 GB freed
            return [pid]

        async def unload_image():
            nonlocal unloaded_image
            unloaded_image += 1
            state["img_loaded"] = False
            state["gpu_free"] = 7_600_000_000
            return []

        orch = VRAMOrchestrator(
            hub,
            idle_unload_seconds=0.15,
            verify_timeout=1.0,
            verify_poll_interval=0.01,
            vram_devices_fn=fake_devices,
            vram_process_fn=fake_proc_mem,
        )
        orch.register_text(unload_text, lambda: "qwen3-8b.gguf" if state["llm_loaded"] else None)
        orch.register_image(
            unload_image, lambda: "sdxl.safetensors" if state["img_loaded"] else None
        )

        with hub.subscribe() as queue:
            # 1. Switch Text -> Image: LLM must be unloaded and VRAM release verified
            async with orch.use("image", model_name="sdxl.safetensors", keep_warm=True):
                state["img_loaded"] = True
                assert unloaded_text == 1
                assert not state["llm_loaded"]
                assert orch.owner == "image"
                assert orch.vram_verified_released is True
                assert orch.vram_freed_bytes == 5_500_000_000
                orch.record_peak_vram(6_200_000_000, workload="image")

            # Model remains warm immediately after job finishes
            assert orch.owner == "image"
            assert unloaded_image == 0
            assert orch.peak_vram_bytes == 6_200_000_000

            # 2. Wait for idle auto-unload timer
            await asyncio.sleep(0.28)
            assert unloaded_image == 1
            assert orch.owner == "none"

            # 3. Acquire image again, then switch directly back to text -> image unloads immediately
            async with orch.use("image", model_name="sdxl.safetensors", keep_warm=True):
                state["img_loaded"] = True
            assert orch.owner == "image"

            async with orch.use("text", model_name="qwen3-8b.gguf"):
                state["llm_loaded"] = True
                assert unloaded_image == 2
                assert orch.owner == "text"

            # 4. Update config to immediate unload (0s)
            await orch.update_config(
                VRAMConfigUpdate(idle_unload_seconds=0.0, unload_image_on_text=True)
            )
            async with orch.use("image", model_name="sdxl.safetensors", keep_warm=True):
                state["img_loaded"] = True
            assert unloaded_image == 3
            assert orch.owner == "none"

            while not queue.empty():
                events.append(queue.get_nowait())
        await orch.close()
        assert any(ev.type == "vram.updated" for ev in events)

    asyncio.run(exercise())


def test_vram_orchestrator_serializes_concurrent_gpu_access():
    async def exercise():
        hub = EventHub()
        orch = VRAMOrchestrator(
            hub, idle_unload_seconds=0.0, vram_devices_fn=lambda: _empty_async()
        )
        order: list[str] = []

        async def worker(name: str, workload: str):
            async with orch.use(workload, model_name=name, keep_warm=False):
                order.append(f"enter:{name}")
                await asyncio.sleep(0.05)
                order.append(f"exit:{name}")

        await asyncio.gather(worker("llm", "text"), worker("sd", "image"))
        await orch.close()
        # Must strictly alternate without interleaving
        assert order in (
            ["enter:llm", "exit:llm", "enter:sd", "exit:sd"],
            ["enter:sd", "exit:sd", "enter:llm", "exit:llm"],
        )

    async def _empty_async():
        return []

    asyncio.run(exercise())


def test_image_generation_end_to_end_streaming_gallery_stats_and_vram_switch(tmp_path):
    sd_cli = _write_fake_sd_cli(tmp_path / "sd-cli", step_delay=0.02)
    _make_fake_model(tmp_path / "image_models", "sdxl-turbo-q8.gguf")
    config = RuntimeConfig(
        data_dir=tmp_path,
        ollama_enabled=False,
        sd_cli=sd_cli,
        image_idle_unload_seconds=60.0,
    )
    app = create_app(config)

    # Simulate an active LLM on GPU before image generation starts
    llm_unload_called = {"count": 0}
    gpu_state = {"free": 2_500_000_000, "total": 8_000_000_000, "llm_active": True}

    async def mock_devices():
        return [
            {
                "index": 0,
                "name": "NVIDIA GeForce RTX 4060",
                "total_bytes": gpu_state["total"],
                "free_bytes": gpu_state["free"],
                "driver_version": "565.57",
            }
        ]

    async def mock_proc_mem(pid: int):
        return 4_800_000_000 if (pid == 99999 and gpu_state["llm_active"]) else 3_900_000_000

    async def fake_llm_unload():
        llm_unload_called["count"] += 1
        gpu_state["llm_active"] = False
        gpu_state["free"] = 7_400_000_000
        return [99999]

    app.state.vram._vram_devices_fn = mock_devices
    app.state.vram._vram_process_fn = mock_proc_mem
    app.state.vram.register_text(
        fake_llm_unload, lambda: "llama3-8b.gguf" if gpu_state["llm_active"] else None
    )
    app.state.image.engine._vram_devices_fn = mock_devices
    app.state.image.engine._vram_process_fn = mock_proc_mem

    with TestClient(app, base_url="http://localhost") as client:
        # 1. Probe engine
        eng = client.get("/api/v1/images/engines")
        assert eng.status_code == 200
        eng_json = eng.json()
        assert eng_json["info"]["available"] is True
        assert eng_json["cuda_supported"] is True
        assert len(eng_json["presets"]) >= 5

        # 2. Scan models
        models = client.get("/api/v1/images/models").json()
        assert len(models) == 1
        model_id = models[0]["id"]
        assert models[0]["format"] == "gguf"
        assert models[0]["architecture"] == "sdxl"

        # 3. Validation rejects non-multiple-of-8 dimensions
        bad = client.post(
            "/api/v1/images/generations",
            json={"model_id": model_id, "prompt": "a cat", "width": 513, "height": 512},
        )
        assert bad.status_code == 422

        # 4. Submit real async image generation job
        resp = client.post(
            "/api/v1/images/generations",
            json={
                "model_id": model_id,
                "prompt": "cyberpunk cat on neon rooftop",
                "negative_prompt": "blurry",
                "width": 512,
                "height": 512,
                "steps": 4,
                "cfg_scale": 7.5,
                "seed": 12345,
                "sampler": "euler_a",
            },
        )
        assert resp.status_code == 202
        job = resp.json()
        job_id = job["id"]
        assert job["resolved_seed"] == 12345

        # 5. Stream SSE progress until completion
        stream_states = []
        with client.stream("GET", f"/api/v1/images/generations/{job_id}/stream") as sse:
            assert sse.status_code == 200
            for line in sse.iter_lines():
                if line.startswith("data: "):
                    payload = json.loads(line[6:])
                    stream_states.append(payload)
                    if payload["state"] in {"completed", "failed", "cancelled"}:
                        break

        assert stream_states
        final = stream_states[-1]
        assert final["state"] == "completed"
        assert final["current_step"] == 4
        assert final["total_steps"] == 4
        assert final["progress"] == 1.0
        assert final["image_id"] is not None
        assert final["generation_seconds"] is not None
        assert final["vram_freed_before_bytes"] == 4_900_000_000
        assert llm_unload_called["count"] == 1

        # 6. Verify gallery metadata, PNG bytes, and sidecar JSON
        gallery = client.get("/api/v1/images/gallery").json()
        assert len(gallery) == 1
        img = gallery[0]
        assert img["id"] == final["image_id"]
        assert img["prompt"] == "cyberpunk cat on neon rooftop"
        assert img["seed"] == 12345
        assert img["model_name"] == "sdxl-turbo-q8"

        png_resp = client.get(f"/api/v1/images/gallery/{img['id']}/file?download=true")
        assert png_resp.status_code == 200
        assert png_resp.headers["content-type"] == "image/png"
        assert "attachment" in png_resp.headers["content-disposition"]
        assert png_resp.content == TINY_PNG

        sidecar = tmp_path / "images" / f"{img['id']}.json"
        assert sidecar.is_file()
        assert json.loads(sidecar.read_text())["seed"] == 12345

        # 7. Verify stats and diagnostics integration (without path leaks!)
        stats = client.get("/api/v1/images/stats").json()
        assert stats["total_images"] == 1
        assert stats["completed_jobs"] == 1
        assert stats["last_generation_seconds"] is not None

        diag = client.get("/api/v1/text/diagnostics")
        assert diag.status_code == 200
        assert str(tmp_path) not in diag.text
        diag_json = diag.json()
        assert diag_json["vram"]["owner"] == "image"
        assert diag_json["image_stats"]["completed_jobs"] == 1

        # 8. Manual VRAM unload clears warm image model
        unload_resp = client.post("/api/v1/vram/unload")
        assert unload_resp.status_code == 200
        assert unload_resp.json()["owner"] == "none"

        # 9. Delete image cleans up DB, PNG, and sidecar
        del_resp = client.delete(f"/api/v1/images/gallery/{img['id']}")
        assert del_resp.status_code == 200
        assert client.get("/api/v1/images/gallery").json() == []
        assert not sidecar.exists()


def test_image_generation_cancellation_terminates_subprocess_and_cleans_up(tmp_path):
    # Slow fake sd-cli so we can deterministically cancel mid-run
    sd_cli = _write_fake_sd_cli(tmp_path / "sd-cli", step_delay=0.5)
    _make_fake_model(tmp_path / "image_models", "slow-model.safetensors")
    config = RuntimeConfig(
        data_dir=tmp_path,
        ollama_enabled=False,
        sd_cli=sd_cli,
        image_idle_unload_seconds=0.0,
    )
    app = create_app(config)

    with TestClient(app, base_url="http://localhost") as client:
        models = client.get("/api/v1/images/models").json()
        model_id = models[0]["id"]

        resp = client.post(
            "/api/v1/images/generations",
            json={
                "model_id": model_id,
                "prompt": "slow forest landscape",
                "width": 512,
                "height": 512,
                "steps": 20,
            },
        )
        assert resp.status_code == 202
        job_id = resp.json()["id"]

        # Wait briefly until the job enters running/loading_model
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            status = client.get(f"/api/v1/images/generations/{job_id}").json()
            if status["state"] in {"loading_model", "running"}:
                break
            time.sleep(0.05)

        cancel_resp = client.post(f"/api/v1/images/generations/{job_id}/cancel")
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["state"] == "cancelled"

        # Verify subprocess cleared, no stray images created, VRAM owner released
        assert app.state.image.engine.process is None
        assert client.get("/api/v1/images/gallery").json() == []
        assert client.get("/api/v1/vram/status").json()["owner"] == "none"
        assert client.get("/api/v1/images/stats").json()["cancelled_jobs"] == 1


def test_image_generation_cuda_oom_maps_to_out_of_memory(tmp_path):
    sd_cli = _write_fake_sd_cli(tmp_path / "sd-cli", step_delay=0.01, oom=True)
    _make_fake_model(tmp_path / "image_models", "huge-flux.gguf")
    config = RuntimeConfig(data_dir=tmp_path, ollama_enabled=False, sd_cli=sd_cli)
    app = create_app(config)

    with TestClient(app, base_url="http://localhost") as client:
        model_id = client.get("/api/v1/images/models").json()[0]["id"]
        job_id = client.post(
            "/api/v1/images/generations",
            json={"model_id": model_id, "prompt": "huge render", "steps": 2},
        ).json()["id"]

        deadline = time.monotonic() + 5.0
        final = None
        while time.monotonic() < deadline:
            final = client.get(f"/api/v1/images/generations/{job_id}").json()
            if final["state"] in {"failed", "completed", "cancelled"}:
                break
            time.sleep(0.05)

        assert final is not None
        assert final["state"] == "failed"
        assert final["error_code"] == "out_of_memory"


def test_image_to_text_switch_inherits_desktop_model_roots_and_preserves_file_policy(
    tmp_path, monkeypatch
):
    """Regression: headless launch after Image Generation must authorize desktop.json model_roots
    while still rejecting unauthorized directories via FilePolicy."""
    import struct

    from omnicore.schemas import BackendInfo, Capability
    from omnicore.text.types import TextChunk, TextError

    def _synthetic_gguf() -> bytes:
        def _s(v: str) -> bytes:
            b = v.encode()
            return struct.pack("<Q", len(b)) + b

        data = b"GGUF" + struct.pack("<IQQ", 3, 1, 3)
        for key, value in [
            ("general.architecture", "llama"),
            ("general.name", "External Test GGUF"),
            ("general.license", "mit"),
        ]:
            data += _s(key) + struct.pack("<I", 8) + _s(value)
        data += _s("test.weight") + struct.pack("<IQIQ", 1, 4, 0, 0)
        data += b"\0" * (-len(data) % 32) + struct.pack("<ffff", 0, 0, 0, 0)
        return data

    xdg_data = tmp_path / "xdg_data"
    xdg_config = tmp_path / "xdg_config"
    external_dir = tmp_path / "external_models"
    unauth_dir = tmp_path / "unauthorized_models"
    symlink_dir = tmp_path / "symlink_models"
    external_dir.mkdir()
    unauth_dir.mkdir()
    symlink_dir.symlink_to(unauth_dir, target_is_directory=True)

    gguf_path = external_dir / "bielik-test.gguf"
    gguf_path.write_bytes(_synthetic_gguf())
    unauth_gguf = unauth_dir / "secret.gguf"
    unauth_gguf.write_bytes(_synthetic_gguf())

    desktop_cfg_dir = xdg_config / "omnicore"
    desktop_cfg_dir.mkdir(parents=True)
    (desktop_cfg_dir / "desktop.json").write_text(
        json.dumps(
            {
                "model_roots": [
                    str(external_dir),
                    str(symlink_dir),  # symlink must be ignored
                    "relative/bad/path",  # relative path must be ignored
                ]
            }
        ),
        encoding="utf-8",
    )

    sd_cli = _write_fake_sd_cli(tmp_path / "sd-cli", step_delay=0.01)
    _make_fake_model(xdg_data / "omnicore" / "image_models", "sdxl-turbo.safetensors")

    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_config))
    monkeypatch.delenv("OMNICORE_DATA_DIR", raising=False)
    monkeypatch.delenv("OMNICORE_MODEL_ROOTS", raising=False)
    monkeypatch.setenv("OMNICORE_OLLAMA_ENABLED", "0")
    monkeypatch.setenv("OMNICORE_SD_CLI", str(sd_cli))
    monkeypatch.setenv("OMNICORE_IMAGE_IDLE_UNLOAD_SECONDS", "60")

    config = RuntimeConfig.from_env()
    assert external_dir.absolute() in config.model_roots
    assert symlink_dir.absolute() not in config.model_roots

    app = create_app(config)

    # Fake LlamaEngine verifying FilePolicy descriptor passed cleanly and streaming a reply
    class FakeLlamaEngine:
        id = "llama.cpp"
        model = None
        process = None
        execution_device = "CUDA0"
        offloaded_layers = 24
        total_layers = 24
        offload_mode = "auto"
        offload_reason = "fits_in_vram"
        fallback_reason = None

        async def probe(self):
            return BackendInfo(
                id=self.id, version="test", available=True, capabilities=[Capability.TEXT]
            )

        async def load(self, path, parameters, file_descriptor=None):
            assert file_descriptor is not None
            self.model = str(path)

        async def stream(self, model, messages, parameters):
            yield TextChunk(
                content="Cześć z lokalnego modelu!", finish_reason="stop", output_tokens=5
            )

        async def capabilities(self, model):
            return ["text-generation"]

        async def unload(self, model=None):
            self.model = None

        async def stop(self):
            await self.unload()

        async def resources(self):
            from omnicore.schemas import ResourceUsage

            return ResourceUsage()

    fake_llama = FakeLlamaEngine()
    app.state.text.llama = fake_llama
    app.state.text.engines["llama.cpp"] = fake_llama

    with TestClient(app, base_url="http://localhost") as client:
        # FilePolicy must still reject unauthorized directories
        try:
            app.state.text.models.policy.validate(unauth_gguf, registered=True)
            raise AssertionError("Expected unauthorized directory to be rejected")
        except TextError as exc:
            assert exc.code == "model_directory_unauthorized"
            assert exc.status == 403

        # Import authorized external GGUF
        imp = client.post("/api/v1/text/models/import", json={"path": str(gguf_path)})
        assert imp.status_code == 201
        text_model_id = imp.json()["id"]

        # Step 1: Run Image Generation first (image model becomes warm GPU owner)
        img_model_id = client.get("/api/v1/images/models").json()[0]["id"]
        img_job = client.post(
            "/api/v1/images/generations",
            json={"model_id": img_model_id, "prompt": "red fox", "steps": 2},
        )
        assert img_job.status_code == 202
        img_job_id = img_job.json()["id"]

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            rec = client.get(f"/api/v1/images/generations/{img_job_id}").json()
            if rec["state"] == "completed":
                break
            time.sleep(0.03)
        assert rec["state"] == "completed"
        assert client.get("/api/v1/vram/status").json()["owner"] == "image"

        # Step 2: Switch directly from Image Generation back to Chat / Text Generation
        conv_id = client.post(
            "/api/v1/text/conversations", json={"title": "Test", "model_id": text_model_id}
        ).json()["id"]
        gen = client.post(
            f"/api/v1/text/conversations/{conv_id}/generations",
            json={"content": "Hej!", "request_key": "img-to-text-1", "model_id": text_model_id},
        )
        assert gen.status_code == 202
        gen_id = gen.json()["id"]

        deadline = time.monotonic() + 5.0
        final_text = None
        while time.monotonic() < deadline:
            final_text = client.get(f"/api/v1/text/generations/{gen_id}").json()
            if final_text["state"] in {"completed", "failed", "cancelled"}:
                break
            time.sleep(0.03)

        assert final_text is not None
        assert final_text["state"] == "completed", final_text
        assert final_text["error_code"] is None
        assert "Cześć" in final_text["content"]
        assert app.state.image.engine.loaded_model is None

