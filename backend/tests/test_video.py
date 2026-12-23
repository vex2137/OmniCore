"""Unit and integration tests for the isolated video generation module (CPU/CI-safe)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import stat
import sys
import textwrap
import time
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from omnicore.app import create_app
from omnicore.config import RuntimeConfig
from omnicore.database import Database
from omnicore.events import EventHub
from omnicore.text.files import FilePolicy
from omnicore.video.backends import (
    ExternalHttpVideoBackend,
    LocalSubprocessVideoBackend,
    VideoBackendRegistry,
    VideoGenerationContext,
    collect_work_dir_artifact,
    detect_runner_profile,
    is_video_runner_help,
    parse_video_progress_line,
)
from omnicore.video.postprocess import FfmpegPostProcessor, discover_ffmpeg
from omnicore.video.store import VideoStore
from omnicore.video.types import VideoError, VideoParameters, VideoRecord
from omnicore.vram import VRAMOrchestrator

# Valid 1x1 RGB PNG bytes (expanded/scaled cleanly by ffmpeg into target video resolution).
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _write_fake_video_cli(
    path: Path,
    *,
    step_delay: float = 0.02,
    oom: bool = False,
    fail: bool = False,
    frame_count_override: int | None = None,
) -> Path:
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import os, sys, time
        from pathlib import Path

        args = sys.argv[1:]
        if "--help" in args or "-h" in args:
            print("stable-diffusion.cpp version: test-video-1.0")
            print("  -M vid_gen")
            print("  --video-frames N")
            print("  --fps N")
            print("  --offload-to-cpu")
            print("  --clip-on-cpu")
            print("  --vae-tiling")
            sys.exit(0)

        out = None
        steps = 4
        frames = 4
        for idx, arg in enumerate(args):
            if arg == "-o" and idx + 1 < len(args):
                out = args[idx + 1]
            elif arg == "--steps" and idx + 1 < len(args):
                steps = int(args[idx + 1])
            elif arg == "--video-frames" and idx + 1 < len(args):
                frames = int(args[idx + 1])

        print("INFO loading video diffusion model tensors...", flush=True)
        time.sleep({step_delay})
        if {oom!r}:
            print("ggml_backend_cuda_buffer_type_alloc_buffer: out of memory", flush=True)
            sys.exit(1)
        if {fail!r}:
            print("fatal: synthetic runner error", flush=True)
            sys.exit(2)

        print("INFO sampling video latents", flush=True)
        for s in range(1, steps + 1):
            time.sleep({step_delay})
            print(f"|=====>   | {{s}}/{{steps}} - 0.05s/it", flush=True)

        emit_frames = {frame_count_override!r} or min(frames, 6)
        out_dir = Path(out).parent if out else Path.cwd()
        out_dir.mkdir(parents=True, exist_ok=True)
        for fidx in range(1, emit_frames + 1):
            time.sleep({step_delay} / 2)
            print(f"saving frame {{fidx}}/{{emit_frames}}", flush=True)
            (out_dir / f"frame_{{fidx:06d}}.png").write_bytes({TINY_PNG!r})
        sys.exit(0)
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def test_video_config_and_parameter_validation(tmp_path, monkeypatch):
    # RuntimeConfig bounds validation
    with pytest.raises(ValueError, match="Video runner"):
        RuntimeConfig(data_dir=tmp_path, video_runner="unknown-runner")
    with pytest.raises(ValueError, match="Video generation timeout"):
        RuntimeConfig(data_dir=tmp_path, video_generation_timeout=0)
    with pytest.raises(ValueError, match="Video post-processing timeout"):
        RuntimeConfig(data_dir=tmp_path, video_postprocess_timeout=9999)
    with pytest.raises(ValueError, match="Video idle unload"):
        RuntimeConfig(data_dir=tmp_path, video_idle_unload_seconds=-1)
    with pytest.raises(ValueError, match="Video max frames"):
        RuntimeConfig(data_dir=tmp_path, video_max_frames=0)
    with pytest.raises(ValueError, match="pixel-frames"):
        RuntimeConfig(data_dir=tmp_path, video_max_pixel_frames=1024)
    with pytest.raises(ValueError, match="Video external URL"):
        RuntimeConfig(data_dir=tmp_path, video_external_url="https://user:secret@api.example.com")
    with pytest.raises(ValueError, match="Video external URL"):
        RuntimeConfig(data_dir=tmp_path, video_external_url="ftp://api.example.com")

    # RuntimeConfig.from_env picks up OMNICORE_VIDEO_* settings cleanly
    monkeypatch.setenv("OMNICORE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OMNICORE_VIDEO_RUNNER", "wan")
    monkeypatch.setenv("OMNICORE_VIDEO_MEDIA_DIR", str(tmp_path / "custom_media"))
    monkeypatch.setenv("OMNICORE_VIDEO_MAX_FRAMES", "65")
    monkeypatch.setenv("OMNICORE_VIDEO_EXTERNAL_URL", "https://video.example.com/v1")
    monkeypatch.setenv("OMNICORE_VIDEO_EXTERNAL_API_KEY", "secret-token-value")
    env_cfg = RuntimeConfig.from_env()
    assert env_cfg.video_runner == "wan"
    assert env_cfg.video_media_dir == (tmp_path / "custom_media")
    assert env_cfg.video_max_frames == 65
    assert env_cfg.video_external_url == "https://video.example.com/v1"
    assert "secret-token-value" not in repr(env_cfg)

    # VideoParameters defaults tuned for 8 GB VRAM
    default_params = VideoParameters(prompt="ocean waves at sunset")
    assert default_params.width == 512
    assert default_params.height == 320
    assert default_params.fps == 12
    assert default_params.resolved_frames == 25
    assert default_params.offload_to_cpu is True
    assert default_params.clip_on_cpu is True
    assert default_params.vae_tiling is True
    assert default_params.low_vram is True

    # Duration -> frames and frames -> duration derivation
    by_dur = VideoParameters(prompt="a cat walking", fps=16, duration_seconds=2.0)
    assert by_dur.num_frames == 32
    by_frames = VideoParameters(prompt="a cat walking", fps=8, num_frames=17)
    assert by_frames.duration_seconds == 2.125

    # Reject invalid dimensions, blank prompt, conflicting duration/frames, excess frames, extras
    for bad in (
        {"prompt": "   "},
        {"prompt": "ok", "width": 500},  # not multiple of 16
        {"prompt": "ok", "height": 300},  # not multiple of 16
        {"prompt": "ok", "fps": 120},
        {"prompt": "ok", "steps": 0},
        {"prompt": "ok", "fps": 30, "duration_seconds": 10.0},  # 300 > 241 frames
        {"prompt": "ok", "fps": 16, "num_frames": 17, "duration_seconds": 8.0},
        {"prompt": "ok", "unexpected_field": True},
    ):
        with pytest.raises(ValidationError):
            VideoParameters.model_validate(bad)


def test_local_backend_cli_flag_mappings_for_sd_ltx_wan(tmp_path):
    assert is_video_runner_help("usage: sd-cli -M vid_gen --video-frames N")
    assert is_video_runner_help("ltx-video --num-frames N --offload-to-cpu")
    assert is_video_runner_help("wan2.1 --frame-num N --sample-steps N")
    assert not is_video_runner_help("sd-cli --cfg-scale --steps --vae-tiling")

    assert detect_runner_profile(Path("/bin/sd-cli"), "-M vid_gen --video-frames") == "sd-cli"
    assert detect_runner_profile(Path("/bin/ltx-video"), "--num-frames") == "ltx"
    assert detect_runner_profile(Path("/bin/wan-video"), "--frame-num") == "wan"
    assert detect_runner_profile(Path("/bin/custom"), "--frames") == "generic"

    assert parse_video_progress_line("INFO loading model weights", 20, 25)[0] == "loading_model"
    assert parse_video_progress_line("|====>| 7/20 - 1.1s/it", 20, 25)[:3] == ("rendering", 7, 20)
    assert parse_video_progress_line("saving frame 12/25", 20, 25)[3:5] == (12, 25)

    vae = tmp_path / "wan_vae.safetensors"
    t5 = tmp_path / "umt5_xxl.gguf"
    clip_l = tmp_path / "clip_l.safetensors"
    model = tmp_path / "wan2.1_t2v_1.3b_q4.gguf"
    for f in (vae, t5, clip_l, model):
        f.write_bytes(b"DATA")

    backend = LocalSubprocessVideoBackend(
        default_model=model,
        vae_path=vae,
        t5xxl_path=t5,
        clip_l_path=clip_l,
    )
    params = VideoParameters(
        prompt="neon rain over cyberpunk street",
        negative_prompt="blurry, static",
        width=640,
        height=368,
        fps=16,
        num_frames=33,
        steps=24,
        cfg_scale=6.5,
        seed=1337,
        offload_to_cpu=True,
        clip_on_cpu=True,
        vae_tiling=True,
        low_vram=True,
    )
    work_dir = tmp_path / "work"

    # 1. sd-cli profile
    sd_args = backend.build_cli_args(params, 1337, work_dir, runner="sd-cli", model_ref=str(model))
    assert sd_args[:2] == ["-M", "vid_gen"]
    assert "--diffusion-model" in sd_args and str(model) in sd_args
    assert "--vae" in sd_args and str(vae) in sd_args
    assert "--t5xxl" in sd_args and str(t5) in sd_args
    assert "--clip_l" in sd_args and str(clip_l) in sd_args
    assert "-W" in sd_args and "640" in sd_args
    assert "-H" in sd_args and "368" in sd_args
    assert "--video-frames" in sd_args and "33" in sd_args
    assert "--fps" in sd_args and "16" in sd_args
    assert "--steps" in sd_args and "24" in sd_args
    assert "-s" in sd_args and "1337" in sd_args
    assert "--offload-to-cpu" in sd_args
    assert "--clip-on-cpu" in sd_args
    assert "--vae-tiling" in sd_args

    # 2. LTX-Video profile
    ltx_args = backend.build_cli_args(params, 1337, work_dir, runner="ltx", model_ref=str(model))
    assert "--num-frames" in ltx_args and "33" in ltx_args
    assert "--width" in ltx_args and "640" in ltx_args
    assert "--height" in ltx_args and "368" in ltx_args
    assert "--steps" in ltx_args and "24" in ltx_args
    assert "--seed" in ltx_args and "1337" in ltx_args
    assert "--offload-to-cpu" in ltx_args
    assert "--clip-on-cpu" in ltx_args
    assert "--vae-tiling" in ltx_args

    # 3. Wan2.1 profile
    wan_args = backend.build_cli_args(params, 1337, work_dir, runner="wan", model_ref=str(model))
    assert "--size" in wan_args and "640*368" in wan_args
    assert "--frame-num" in wan_args and "33" in wan_args
    assert "--sample-steps" in wan_args and "24" in wan_args
    assert "--base-seed" in wan_args and "1337" in wan_args
    assert "--offload-to-cpu" in wan_args
    assert "--clip-on-cpu" in wan_args
    assert "--vae-tiling" in wan_args

    # 4. Offload flags omitted when explicitly disabled
    no_offload = params.model_copy(
        update={
            "offload_to_cpu": False,
            "low_vram": False,
            "clip_on_cpu": False,
            "vae_tiling": False,
        }
    )
    plain_args = backend.build_cli_args(no_offload, 1337, work_dir, runner="sd-cli")
    assert "--offload-to-cpu" not in plain_args
    assert "--clip-on-cpu" not in plain_args
    assert "--vae-tiling" not in plain_args


def test_ffmpeg_postprocess_frames_and_clip_to_mp4(tmp_path):
    ffmpeg = discover_ffmpeg()
    if ffmpeg is None:
        pytest.skip("ffmpeg not available in CI environment")

    work_dir = tmp_path / "work"
    frames_dir = work_dir / "frames"
    frames_dir.mkdir(parents=True)
    frames = []
    for idx in range(1, 7):
        frame = frames_dir / f"frame_{idx:06d}.png"
        frame.write_bytes(TINY_PNG)
        frames.append(frame)

    media_dir = tmp_path / "media" / "videos"
    processor = FfmpegPostProcessor(ffmpeg)

    # 1. Assemble PNG frames -> MP4 at 320x192 @ 12fps
    res_frames = asyncio.run(
        processor.assemble(
            frames=frames,
            work_dir=work_dir,
            media_dir=media_dir,
            video_id="clip_from_frames",
            width=320,
            height=192,
            fps=12,
            crf=24,
        )
    )
    assert res_frames.output_path == media_dir / "clip_from_frames.mp4"
    assert res_frames.output_path.is_file()
    assert res_frames.file_size_bytes > 0
    assert b"ftyp" in res_frames.output_path.read_bytes()[:32]
    assert res_frames.width == 320
    assert res_frames.height == 192
    assert res_frames.fps == pytest.approx(12.0, abs=0.5)

    # 2. Re-encode / normalize existing clip to 256x160 @ 8fps
    clip_input = work_dir / "source.mp4"
    clip_input.write_bytes(res_frames.output_path.read_bytes())
    res_clip = asyncio.run(
        processor.assemble(
            clip_path=clip_input,
            work_dir=work_dir,
            media_dir=media_dir,
            video_id="clip_normalized",
            width=256,
            height=160,
            fps=8,
            crf=25,
        )
    )
    assert res_clip.output_path == media_dir / "clip_normalized.mp4"
    assert res_clip.file_size_bytes > 0
    assert res_clip.width == 256
    assert res_clip.height == 160
    assert res_clip.fps == pytest.approx(8.0, abs=0.5)


def test_ffmpeg_missing_failure_and_path_confinement(tmp_path, monkeypatch):
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    media_dir = tmp_path / "media"
    outside = tmp_path / "outside.png"
    outside.write_bytes(TINY_PNG)
    symlink_frame = work_dir / "link.png"
    symlink_frame.symlink_to(outside)

    # Missing ffmpeg maps to 503 ffmpeg_unavailable
    monkeypatch.setattr("omnicore.video.postprocess.discover_ffmpeg", lambda *_: None)
    proc_missing = FfmpegPostProcessor()
    with pytest.raises(VideoError) as exc_missing:
        asyncio.run(
            proc_missing.assemble(
                frames=[outside],
                work_dir=work_dir,
                media_dir=media_dir,
                video_id="vid1",
                width=256,
                height=160,
                fps=8,
            )
        )
    assert exc_missing.value.code == "ffmpeg_unavailable"
    assert exc_missing.value.status == 503

    # Failing fake ffmpeg cleans up temp output and raises video_postprocess_failed
    fake_ffmpeg = tmp_path / "fake-ffmpeg"
    fake_ffmpeg.write_text(f"#!{sys.executable}\nimport sys; sys.exit(1)\n", encoding="utf-8")
    fake_ffmpeg.chmod(fake_ffmpeg.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr("omnicore.video.postprocess.discover_ffmpeg", lambda *_: fake_ffmpeg)

    proc = FfmpegPostProcessor(fake_ffmpeg)
    # Symlink frame outside work_dir rejected with 403 invalid_path
    with pytest.raises(VideoError) as exc_link:
        asyncio.run(
            proc.assemble(
                frames=[symlink_frame],
                work_dir=work_dir,
                media_dir=media_dir,
                video_id="vid2",
                width=256,
                height=160,
                fps=8,
            )
        )
    assert exc_link.value.code == "invalid_path"
    assert exc_link.value.status == 403

    # Traversal video_id rejected
    valid_frame = work_dir / "frame_000001.png"
    valid_frame.write_bytes(TINY_PNG)
    with pytest.raises(VideoError) as exc_trav:
        asyncio.run(
            proc.assemble(
                frames=[valid_frame],
                work_dir=work_dir,
                media_dir=media_dir,
                video_id="../escape",
                width=256,
                height=160,
                fps=8,
            )
        )
    assert exc_trav.value.code == "invalid_path"

    # Failing ffmpeg process leaves no stray .tmp files
    with pytest.raises(VideoError) as exc_fail:
        asyncio.run(
            proc.assemble(
                frames=[valid_frame],
                work_dir=work_dir,
                media_dir=media_dir,
                video_id="vid3",
                width=256,
                height=160,
                fps=8,
            )
        )
    assert exc_fail.value.code == "video_postprocess_failed"
    assert not list(media_dir.glob(".tmp-*"))


@pytest.mark.parametrize("seed", [77, 0])
def test_video_local_job_e2e_sse_gallery_vram_and_telemetry(tmp_path, caplog, seed):
    if discover_ffmpeg() is None:
        pytest.skip("ffmpeg not available in CI environment")

    fake_cli = _write_fake_video_cli(tmp_path / "sd-cli", step_delay=0.015)
    media_dir = tmp_path / "media" / "videos"
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        ollama_enabled=False,
        video_cli=fake_cli,
        video_media_dir=media_dir,
        video_idle_unload_seconds=0.0,
    )
    app = create_app(config)

    # Simulate an active local LLM occupying GPU VRAM before local video job runs
    llm_state = {"loaded": True, "unloads": 0, "free": 2_000_000_000, "total": 8_000_000_000}

    async def fake_devices():
        return [
            {
                "index": 0,
                "name": "Test 8GB GPU",
                "total_bytes": llm_state["total"],
                "free_bytes": llm_state["free"],
                "driver_version": "565.00",
            }
        ]

    async def fake_proc_mem(pid: int):
        return 4_800_000_000 if llm_state["loaded"] else 3_200_000_000

    async def unload_llm():
        llm_state["unloads"] += 1
        llm_state["loaded"] = False
        llm_state["free"] = 7_400_000_000
        return []

    app.state.vram._vram_devices_fn = fake_devices
    app.state.vram._vram_process_fn = fake_proc_mem
    app.state.vram.register_text(
        unload_llm, lambda: "qwen3-8b.gguf" if llm_state["loaded"] else None
    )
    app.state.video.local_backend._vram_devices_fn = fake_devices
    app.state.video.local_backend._vram_process_fn = fake_proc_mem

    caplog.set_level(logging.INFO, logger="omnicore.video.generation")

    with TestClient(app, base_url="http://localhost") as client:
        backends_resp = client.get("/api/v1/videos/backends")
        assert backends_resp.status_code == 200
        backends_body = backends_resp.json()
        assert backends_body["default_backend"] == "local-video"
        assert backends_body["ffmpeg_available"] is True
        assert len(backends_body["presets"]) == 4

        # Exceeding runtime budget fails fast with 422 video_budget_exceeded
        over_budget = client.post(
            "/api/v1/videos/generations",
            json={
                "prompt": "huge render",
                "width": 1280,
                "height": 1280,
                "fps": 30,
                "num_frames": 241,
            },
        )
        assert over_budget.status_code == 422
        assert over_budget.json()["error"]["code"] == "video_budget_exceeded"

        # Submit valid local video generation job -> immediate 202 queued
        submit = client.post(
            "/api/v1/videos/generations",
            json={
                "prompt": "mountain sunrise timelapse",
                "negative_prompt": "flicker",
                "width": 320,
                "height": 192,
                "fps": 8,
                "num_frames": 8,
                "steps": 4,
                "seed": seed,
                "offload_to_cpu": True,
                "clip_on_cpu": True,
                "vae_tiling": True,
            },
        )
        assert submit.status_code == 202
        job = submit.json()
        assert job["state"] == "queued"
        assert job["backend_id"] == "local-video"
        assert job["resolved_seed"] == seed

        # Stream SSE snapshots until terminal completed state
        snapshots = []
        with client.stream("GET", f"/api/v1/videos/generations/{job['id']}/stream") as stream:
            assert stream.status_code == 200
            for line in stream.iter_lines():
                if line.startswith("data: "):
                    snapshots.append(json.loads(line[6:]))
        assert snapshots
        states = [s["state"] for s in snapshots]
        assert "completed" in states
        final = snapshots[-1]
        assert final["state"] == "completed"
        assert final["phase"] == "completed"
        assert final["progress"] == 1.0
        assert final["video_id"] is not None
        assert final["video_url"] == f"/api/v1/videos/gallery/{final['video_id']}/file"
        assert final["render_seconds"] is not None
        assert final["postprocess_seconds"] is not None
        assert final["total_seconds"] is not None
        assert final["peak_ram_bytes"] is not None and final["peak_ram_bytes"] > 0

        # Local GPU video job unloaded the active LLM via VRAMOrchestrator
        assert llm_state["unloads"] == 1

        # Verify output file, JSON sidecar, and cleaned scratch dir
        mp4_path = media_dir / f"{final['video_id']}.mp4"
        sidecar_path = media_dir / f"{final['video_id']}.json"
        assert mp4_path.is_file()
        assert sidecar_path.is_file()
        assert b"ftyp" in mp4_path.read_bytes()[:32]
        assert not (media_dir / ".work" / job["id"]).exists()

        # Verify structured runtime & peak memory log line
        assert any(
            "video_job_finished" in rec.message and f"job_id={job['id']}" in rec.message
            for rec in caplog.records
        )

        # Verify gallery list, file download, stats, and delete cleanup
        gallery = client.get("/api/v1/videos/gallery").json()
        assert len(gallery) == 1
        assert gallery[0]["id"] == final["video_id"]
        assert gallery[0]["seed"] == seed

        mp4_resp = client.get(final["video_url"])
        assert mp4_resp.status_code == 200
        assert mp4_resp.headers["content-type"] == "video/mp4"
        assert b"ftyp" in mp4_resp.content[:32]

        stats = client.get("/api/v1/videos/stats").json()
        assert stats["total_videos"] == 1
        assert stats["completed_jobs"] == 1

        # Deleting removes both DB record and disk artifacts (.mp4 + .json),
        # and symlinked gallery targets are refused before serving
        outside_mp4 = tmp_path / "outside.mp4"
        outside_mp4.write_bytes(b"secret")
        mp4_path.unlink()
        mp4_path.symlink_to(outside_mp4)
        symlink_resp = client.get(final["video_url"])
        assert symlink_resp.status_code == 403
        assert symlink_resp.json()["error"]["code"] == "invalid_path"
        mp4_path.unlink()
        mp4_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")

        del_resp = client.delete(f"/api/v1/videos/gallery/{final['video_id']}")
        assert del_resp.status_code == 200
        assert not mp4_path.exists()
        assert not sidecar_path.exists()
        assert client.get(final["video_url"]).status_code == 404


def test_video_cancel_queued_and_running_jobs_and_cleanup(tmp_path):
    if discover_ffmpeg() is None:
        pytest.skip("ffmpeg not available in CI environment")

    slow_cli = _write_fake_video_cli(tmp_path / "sd-cli", step_delay=0.25)
    media_dir = tmp_path / "media" / "videos"
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        ollama_enabled=False,
        video_cli=slow_cli,
        video_media_dir=media_dir,
        video_idle_unload_seconds=0.0,
    )
    app = create_app(config)

    with TestClient(app, base_url="http://localhost") as client:
        req = {
            "prompt": "slow scene",
            "width": 256,
            "height": 160,
            "fps": 8,
            "num_frames": 8,
            "steps": 12,
            "device": "cpu",
        }
        job1 = client.post("/api/v1/videos/generations", json=req).json()
        job2 = client.post(
            "/api/v1/videos/generations", json={**req, "prompt": "queued scene"}
        ).json()
        assert job1["state"] == "queued"
        assert job2["state"] == "queued"

        # Wait briefly until job1 transitions into running
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            cur1 = client.get(f"/api/v1/videos/generations/{job1['id']}").json()
            if cur1["state"] == "running":
                break
            time.sleep(0.03)
        assert cur1["state"] == "running"

        # Cancel queued job2 first -> job2 becomes cancelled while job1 stays running
        cancel2 = client.post(f"/api/v1/videos/generations/{job2['id']}/cancel")
        assert cancel2.status_code == 200
        assert cancel2.json()["state"] == "cancelled"
        assert client.get(f"/api/v1/videos/generations/{job1['id']}").json()["state"] == "running"

        # Cancel running job1 -> process terminates, state cancelled, no leftover MP4 or work dir
        cancel1 = client.post(f"/api/v1/videos/generations/{job1['id']}/cancel")
        assert cancel1.status_code == 200
        assert cancel1.json()["state"] == "cancelled"
        assert not (media_dir / ".work" / job1["id"]).exists()
        assert list(media_dir.glob("*.mp4")) == []


def test_video_failure_oom_and_restart_recovery(tmp_path):
    oom_cli = _write_fake_video_cli(tmp_path / "sd-cli", step_delay=0.01, oom=True)
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        ollama_enabled=False,
        video_cli=oom_cli,
        video_idle_unload_seconds=0.0,
    )
    app = create_app(config)

    with TestClient(app, base_url="http://localhost") as client:
        submit = client.post(
            "/api/v1/videos/generations",
            json={"prompt": "oom test", "width": 256, "height": 160, "fps": 8, "num_frames": 8},
        )
        assert submit.status_code == 202
        job_id = submit.json()["id"]

        deadline = time.monotonic() + 5.0
        final = None
        while time.monotonic() < deadline:
            final = client.get(f"/api/v1/videos/generations/{job_id}").json()
            if final["state"] in {"failed", "completed", "cancelled"}:
                break
            time.sleep(0.03)
        assert final is not None
        assert final["state"] == "failed"
        assert final["error_code"] == "out_of_memory"

        # Simulate an interrupted non-terminal job persisted before a backend restart
        stale = app.state.video.store.job(job_id).model_copy(
            update={
                "id": "stale-job-id",
                "state": "running",
                "phase": "rendering",
                "error_code": None,
            }
        )
        app.state.video.store.save_job(stale)

    # Restarting app recovers stale non-terminal jobs as `interrupted`
    with TestClient(create_app(config), base_url="http://localhost") as restarted:
        recovered = restarted.get("/api/v1/videos/generations/stale-job-id").json()
        assert recovered["state"] == "interrupted"
        assert recovered["error_code"] == "backend_restarted"


def test_external_http_video_backend_never_evicts_local_vram(tmp_path):
    if discover_ffmpeg() is None:
        pytest.skip("ffmpeg not available in CI environment")

    png_b64 = base64.b64encode(TINY_PNG).decode("ascii")
    poll_calls = {"count": 0}
    seen_auth: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("authorization"))
        if request.url.path == "/v1/health":
            return httpx.Response(200, json={"status": "ok", "version": "remote-vid-2.0"})
        if request.url.path == "/v1/generations" and request.method == "POST":
            return httpx.Response(
                202,
                json={"id": "ext-job-1", "state": "queued", "progress": 0.1},
            )
        if request.url.path == "/v1/generations/ext-job-1" and request.method == "GET":
            poll_calls["count"] += 1
            if poll_calls["count"] == 1:
                return httpx.Response(
                    200,
                    json={
                        "id": "ext-job-1",
                        "state": "running",
                        "progress": 0.6,
                        "current_step": 3,
                        "total_steps": 5,
                        "current_frame": 3,
                        "total_frames": 5,
                    },
                )
            return httpx.Response(
                200,
                json={
                    "id": "ext-job-1",
                    "state": "completed",
                    "model_name": "cloud-video-v2",
                    "frames_base64": [png_b64, png_b64, png_b64, png_b64],
                },
            )
        return httpx.Response(404)

    media_dir = tmp_path / "media" / "videos"
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        ollama_enabled=False,
        video_media_dir=media_dir,
        video_external_url="https://video-api.example.test/v1",
        video_external_api_key="ExternalApiKey123",
        video_external_poll_interval=0.05,
    )
    app = create_app(config)
    app.state.video.external_backend._transport = httpx.MockTransport(handler)

    # Simulate an active local LLM AND warm image model loaded in VRAMOrchestrator
    evictions = {"text": 0, "image": 0}

    async def unload_text():
        evictions["text"] += 1
        return []

    async def unload_image():
        evictions["image"] += 1
        return []

    app.state.vram.owner = "text"
    app.state.vram.active_model = "qwen3-8b.gguf"
    app.state.vram.register_text(unload_text, lambda: "qwen3-8b.gguf")
    app.state.vram.register_image(unload_image, lambda: "sdxl.safetensors")

    with TestClient(app, base_url="http://localhost") as client:
        info = client.get("/api/v1/videos/backends").json()
        ext_entry = next(b for b in info["backends"] if b["id"] == "external-http")
        assert ext_entry["available"] is True
        assert ext_entry["uses_local_gpu"] is False

        submit = client.post(
            "/api/v1/videos/generations",
            json={
                "backend_id": "external-http",
                "prompt": "flying lantern festival",
                "width": 256,
                "height": 160,
                "fps": 8,
                "num_frames": 4,
                "steps": 5,
            },
        )
        assert submit.status_code == 202
        job_id = submit.json()["id"]

        deadline = time.monotonic() + 8.0
        final = None
        while time.monotonic() < deadline:
            final = client.get(f"/api/v1/videos/generations/{job_id}").json()
            if final["state"] in {"completed", "failed", "cancelled"}:
                break
            time.sleep(0.04)

        assert final is not None
        assert final["state"] == "completed"
        assert final["backend_id"] == "external-http"
        assert final["backend_kind"] == "external"
        assert final["execution_device"] == "external"
        assert final["model_name"] == "cloud-video-v2"
        assert (media_dir / f"{final['video_id']}.mp4").is_file()

        # CRITICAL: External API job must NEVER acquire VRAMOrchestrator or evict local models
        assert evictions == {"text": 0, "image": 0}
        assert app.state.vram.owner == "text"
        assert app.state.vram.active_model == "qwen3-8b.gguf"
        assert all(auth == "Bearer ExternalApiKey123" for auth in seen_auth)

        # Cross-origin clip_url must be blocked so bearer tokens cannot leak
        with pytest.raises(VideoError) as exc_redir:
            app.state.video.external_backend._validate_download_url(
                "https://evil.example.org/clip.mp4"
            )
        assert exc_redir.value.code == "download_redirect_denied"


def test_swappable_video_backend_registry_and_vram_video_switch():
    async def exercise():
        hub = EventHub()
        orch = VRAMOrchestrator(hub, idle_unload_seconds=0.0, vram_devices_fn=lambda: _empty_list())
        calls: list[str] = []

        async def unload_text():
            calls.append("unload_text")
            return []

        async def unload_video():
            calls.append("unload_video")
            return []

        state = {"text": True, "video": False}
        orch.register_text(unload_text, lambda: "llm" if state["text"] else None)
        orch.register_video(unload_video, lambda: "wan2.1" if state["video"] else None)

        async with orch.use("video", model_name="wan2.1", keep_warm=False):
            state["text"] = False
            state["video"] = True
            assert orch.owner == "video"
            orch.record_peak_vram(5_100_000_000, workload="video")
        state["video"] = False
        assert calls == ["unload_text", "unload_video"]
        assert orch.owner == "none"
        assert orch.last_video_peak_vram_bytes == 5_100_000_000
        await orch.close()

        reg = VideoBackendRegistry()
        local = LocalSubprocessVideoBackend()
        ext = ExternalHttpVideoBackend()
        reg.register(local)
        reg.register(ext)
        assert reg.get("local-video") is local
        assert reg.get("external-http") is ext
        with pytest.raises(ValueError, match="Duplicate"):
            reg.register(local)
        reg.register(local, replace=True)
        with pytest.raises(VideoError) as missing:
            reg.get("nonexistent")
        assert missing.value.code == "video_backend_not_found"

    async def _empty_list():
        return []

    asyncio.run(exercise())


def test_video_web_ui_tab_and_remote_auth(config):
    token = "RemoteVideoAccessToken123456789012"
    remote_cfg = replace(config, host="0.0.0.0", allow_remote=True, api_token=token)
    with TestClient(create_app(remote_cfg), base_url="http://localhost") as client:
        shell = client.get("/")
        assert shell.status_code == 200
        assert 'data-view="videos"' in shell.text
        assert 'id="view-videos"' in shell.text
        assert 'id="video-form"' in shell.text
        assert 'id="video-presets"' in shell.text
        assert 'id="video-progress-bar"' in shell.text
        assert 'id="btn-video-cancel"' in shell.text
        assert 'id="video-gallery-grid"' in shell.text
        assert "RTX 4060" not in shell.text
        assert "Maks. 8 GB" not in shell.text

        # All Video API endpoints require Bearer auth when api_token is set
        for path in (
            "/api/v1/videos/backends",
            "/api/v1/videos/presets",
            "/api/v1/videos/generations",
            "/api/v1/videos/gallery",
            "/api/v1/videos/stats",
        ):
            assert client.get(path).status_code == 401
        assert (
            client.get(
                "/api/v1/videos/presets",
                headers={"Authorization": f"Bearer {token}"},
            ).status_code
            == 200
        )


def _write_script(path: Path, body: str, *, executable: bool = True) -> Path:
    path.write_text(f"#!{sys.executable}\n{textwrap.dedent(body)}", encoding="utf-8")
    if executable:
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    else:
        path.chmod(0o644)
    return path


def _poll_until_terminal(client: TestClient, job_id: str, *, timeout: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout
    latest: dict | None = None
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/videos/generations/{job_id}")
        assert resp.status_code == 200
        latest = resp.json()
        if latest["state"] in {"completed", "failed", "cancelled", "interrupted"}:
            return latest
        time.sleep(0.03)
    raise AssertionError(f"Video job {job_id} did not terminate in time: {latest}")


def test_probe_help_acceptance_and_rejection_cases(tmp_path, monkeypatch):
    monkeypatch.setattr("omnicore.video.backends.video_engine_candidates", lambda *_: [])

    async def exercise():
        # 1. Valid video runners across profiles (sd-cli, ltx, wan)
        valid_sd = _write_script(
            tmp_path / "sd-cli",
            """
            import sys
            print("stable-diffusion.cpp version: sd-vid-2.1")
            print("  -M vid_gen --video-frames N --offload-to-cpu")
            sys.exit(0)
            """,
        )
        valid_ltx = _write_script(
            tmp_path / "ltx-video",
            """
            import sys
            print("ltx-video version: 0.9.5 --num-frames N --fps N")
            sys.exit(0)
            """,
        )
        valid_wan = _write_script(
            tmp_path / "wan-video",
            """
            import sys
            print("wan2.1 commit: abc1234 --frame-num N --sample-steps N")
            sys.exit(0)
            """,
        )

        for path, expected_runner, expected_ver in (
            (valid_sd, "sd-cli", "sd-vid-2.1"),
            (valid_ltx, "ltx", "0.9.5"),
            (valid_wan, "wan", "abc1234"),
        ):
            monkeypatch.setattr(
                "omnicore.video.backends.video_engine_candidates",
                lambda *_, p=path: [p],
            )
            backend = LocalSubprocessVideoBackend(
                path,
                vram_devices_fn=lambda: _empty_list(),
            )
            status = await backend.probe()
            assert status.available is True
            assert status.runner == expected_runner
            assert status.version == expected_ver
            assert status.error_code is None

        # 2. Missing video capability markers (image-only sd-cli) -> rejected
        img_only = _write_script(
            tmp_path / "img-only-sd-cli",
            """
            import sys
            print("sd-cli --cfg-scale F --steps N --vae-tiling")
            sys.exit(0)
            """,
        )
        monkeypatch.setattr(
            "omnicore.video.backends.video_engine_candidates", lambda *_: [img_only]
        )
        st_img = await LocalSubprocessVideoBackend(
            img_only, vram_devices_fn=lambda: _empty_list()
        ).probe()
        assert st_img.available is False
        assert st_img.error_code == "video_engine_unavailable"

        # 3. Non-zero exit code on --help even with video markers -> rejected
        nonzero_help = _write_script(
            tmp_path / "broken-vid-cli",
            """
            import sys
            print("error: --video-frames invalid configuration")
            sys.exit(2)
            """,
        )
        monkeypatch.setattr(
            "omnicore.video.backends.video_engine_candidates", lambda *_: [nonzero_help]
        )
        st_nz = await LocalSubprocessVideoBackend(
            nonzero_help, vram_devices_fn=lambda: _empty_list()
        ).probe()
        assert st_nz.available is False
        assert st_nz.error_code == "video_engine_unavailable"

        # 4. CUDA shared library failure -> cuda_runtime_unavailable
        cuda_missing = _write_script(
            tmp_path / "cuda-broken-cli",
            """
            import sys
            print("error while loading shared libraries: libcudart.so.12: cannot open")
            sys.exit(127)
            """,
        )
        monkeypatch.setattr(
            "omnicore.video.backends.video_engine_candidates", lambda *_: [cuda_missing]
        )
        st_cuda = await LocalSubprocessVideoBackend(
            cuda_missing, vram_devices_fn=lambda: _empty_list()
        ).probe()
        assert st_cuda.available is False
        assert st_cuda.error_code == "cuda_runtime_unavailable"

        # 5. Non-executable file and nonexistent path -> rejected cleanly
        non_exec = _write_script(
            tmp_path / "non-exec-cli",
            "print('--video-frames')\n",
            executable=False,
        )
        monkeypatch.setattr(
            "omnicore.video.backends.video_engine_candidates", lambda *_: [non_exec]
        )
        st_nonexec = await LocalSubprocessVideoBackend(
            non_exec, vram_devices_fn=lambda: _empty_list()
        ).probe()
        assert st_nonexec.available is False
        assert st_nonexec.error_code == "video_engine_unavailable"

        missing_path = tmp_path / "does-not-exist"
        monkeypatch.setattr(
            "omnicore.video.backends.video_engine_candidates", lambda *_: [missing_path]
        )
        st_missing = await LocalSubprocessVideoBackend(
            missing_path, vram_devices_fn=lambda: _empty_list()
        ).probe()
        assert st_missing.available is False
        assert st_missing.error_code == "video_engine_unavailable"

    async def _empty_list():
        return []

    asyncio.run(exercise())


def test_guarded_cli_invocation_exact_args_frames_steps_and_cpu_env(tmp_path):
    args_log = tmp_path / "invoked_args.json"
    runner_cli = _write_script(
        tmp_path / "sd-cli",
        f"""
        import json, os, sys, time
        from pathlib import Path

        args = sys.argv[1:]
        if "--help" in args:
            print("stable-diffusion.cpp version: guard-test-1.0 -M vid_gen --video-frames N")
            sys.exit(0)

        Path({str(args_log)!r}).write_text(
            json.dumps({{"argv": args, "cuda_vis": os.environ.get("CUDA_VISIBLE_DEVICES")}}),
            encoding="utf-8",
        )
        out_tpl = args[args.index("-o") + 1]
        steps = int(args[args.index("--steps") + 1])
        frames = int(args[args.index("--video-frames") + 1])

        print("\\x1b[32mINFO loading model weights\\x1b[0m", flush=True)
        for s in range(1, steps + 1):
            print(f"|=====>   | {{s}}/{{steps}} - 0.05s/it", flush=True)
            time.sleep(0.01)

        out_dir = Path(out_tpl).parent
        out_dir.mkdir(parents=True, exist_ok=True)
        for fidx in range(1, frames + 1):
            # Include `- 0.02s/it` after frame counter to ensure step count is NOT overwritten.
            print(f"saving frame {{fidx}}/{{frames}} - 0.02s/it", flush=True)
            target = Path(out_tpl % fidx)
            target.write_bytes({TINY_PNG!r})
        sys.exit(0)
        """,
    )

    async def exercise():
        models_dir = tmp_path / "allowed_models"
        models_dir.mkdir()
        local_model = models_dir / "wan2.1_q4.gguf"
        local_model.write_bytes(b"GGUF")

        backend = LocalSubprocessVideoBackend(
            runner_cli,
            model_policy=FilePolicy((models_dir,)),
            vram_devices_fn=lambda: _empty_list(),
        )

        # Reject CLI flag injection and unauthorized paths in model_id
        with pytest.raises(VideoError) as exc_flag:
            backend._resolve_model_ref("--help")
        assert exc_flag.value.code == "validation_error"
        assert exc_flag.value.status == 422

        with pytest.raises(VideoError) as exc_path:
            backend._resolve_model_ref("/etc/passwd")
        assert exc_path.value.code == "invalid_path"
        assert exc_path.value.status == 403

        # Parse line regression check: frame counter with bar suffix never collides with steps
        phase, st_c, st_t, fr_c, fr_t = parse_video_progress_line(
            "\x1b[36msaving frame 5/9 - 0.02s/it\x1b[0m", fallback_steps=3, fallback_frames=9
        )
        assert phase == "rendering"
        assert (st_c, st_t) == (None, None)
        assert (fr_c, fr_t) == (5, 9)

        # Invoke through real process_guard with distinct steps (3) vs frames (9)
        updates = []

        async def capture(upd):
            updates.append(upd)

        work_dir = tmp_path / "work"
        work_dir.mkdir()
        params = VideoParameters(
            prompt="guarded runner verification",
            width=320,
            height=192,
            fps=8,
            num_frames=9,
            steps=3,
            seed=4242,
            device="cpu",
            offload_to_cpu=True,
            clip_on_cpu=True,
            vae_tiling=True,
        )
        ctx = VideoGenerationContext(
            job_id="guard-job-1",
            parameters=params,
            resolved_seed=4242,
            model_id=str(local_model),
        )
        artifact = await backend.generate(ctx, work_dir, on_progress=capture)

        # Verify process_guard passed exact flags & CPU env mask to the subprocess
        recorded = json.loads(args_log.read_text(encoding="utf-8"))
        argv = recorded["argv"]
        assert recorded["cuda_vis"] == ""
        assert argv[:2] == ["-M", "vid_gen"]
        assert "--diffusion-model" in argv and str(local_model) in argv
        assert "--video-frames" in argv and argv[argv.index("--video-frames") + 1] == "9"
        assert "--steps" in argv and argv[argv.index("--steps") + 1] == "3"
        assert "-s" in argv and argv[argv.index("-s") + 1] == "4242"
        assert argv[argv.index("-o") + 1].endswith("frames/frame_%06d.png")
        assert "--offload-to-cpu" in argv
        assert "--clip-on-cpu" in argv
        assert "--vae-tiling" in argv

        # Verify exact frame count and that step totals stayed 3 (never overwritten by 9)
        assert len(artifact.frames) == 9
        assert [p.name for p in artifact.frames] == [f"frame_{i:06d}.png" for i in range(1, 10)]
        assert artifact.device == "cpu"
        assert artifact.model_load_seconds is not None
        assert backend.loaded_model is None  # one-shot CLI clears loaded_model on exit
        assert any(u.phase == "loading_model" for u in updates)
        assert any(u.current_step == 3 and u.total_steps == 3 for u in updates)
        assert any(u.current_frame == 9 and u.total_frames == 9 for u in updates)
        assert all(u.total_steps == 3 for u in updates)

    async def _empty_list():
        return []

    asyncio.run(exercise())


def test_full_pipeline_phases_websocket_events_and_work_dir_cleanup(tmp_path):
    if discover_ffmpeg() is None:
        pytest.skip("ffmpeg not available in CI environment")

    cli = _write_fake_video_cli(tmp_path / "sd-cli", step_delay=0.02, frame_count_override=8)
    media_dir = tmp_path / "media" / "videos"
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        ollama_enabled=False,
        video_cli=cli,
        video_media_dir=media_dir,
        video_idle_unload_seconds=120.0,  # One-shot CLI must still release VRAM owner on finish
    )
    app = create_app(config)

    with TestClient(app, base_url="http://localhost") as client:
        ws_events: list[dict] = []
        with client.websocket_connect("ws://localhost/api/v1/events") as ws:
            hello = ws.receive_json()
            assert hello["type"] == "hello"

            submit = client.post(
                "/api/v1/videos/generations",
                json={
                    "prompt": "aurora borealis over snowy fjord",
                    "width": 320,
                    "height": 192,
                    "fps": 8,
                    "num_frames": 8,
                    "steps": 4,
                    "seed": 99,
                },
            )
            assert submit.status_code == 202
            job_id = submit.json()["id"]

            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                ev = ws.receive_json()
                if ev.get("type") == "video.updated" and ev.get("task", {}).get("id") == job_id:
                    ws_events.append(ev["task"])
                    if ev["task"]["state"] in {"completed", "failed", "cancelled"}:
                        break

        assert ws_events
        phases = [e["phase"] for e in ws_events]
        assert "loading_model" in phases
        assert "rendering" in phases
        assert "post_processing" in phases
        assert phases[-1] == "completed"

        progress_values = [e["progress"] for e in ws_events]
        assert progress_values == sorted(progress_values)
        assert progress_values[-1] == 1.0

        # One-shot CLI releases VRAM ownership immediately after rendering (does not stick warm)
        assert app.state.vram.owner == "none"
        assert app.state.video.local_backend.loaded_model is None

        # Output MP4 + JSON sidecar exist and match; scratch work_dir is cleaned up
        final = ws_events[-1]
        mp4 = media_dir / f"{final['video_id']}.mp4"
        sidecar = media_dir / f"{final['video_id']}.json"
        assert mp4.is_file() and mp4.stat().st_size > 0
        assert sidecar.is_file()
        sidecar_data = json.loads(sidecar.read_text(encoding="utf-8"))
        assert sidecar_data["id"] == final["video_id"]
        assert sidecar_data["job_id"] == job_id
        assert sidecar_data["width"] == 320
        assert sidecar_data["height"] == 192
        assert sidecar_data["fps"] == 8
        assert sidecar_data["file_size_bytes"] == mp4.stat().st_size
        assert not (media_dir / ".work" / job_id).exists()
        assert not list(media_dir.glob(".tmp-*"))


def test_video_failure_modes_missing_empty_corrupt_unterminated_oom_and_timeout(tmp_path):
    media_dir = tmp_path / "media" / "videos"

    def run_case(cli_path: Path, *, timeout: float = 10.0) -> tuple[dict, Path]:
        case_media = media_dir / cli_path.stem
        cfg = RuntimeConfig(
            data_dir=tmp_path / f"data_{cli_path.stem}",
            ollama_enabled=False,
            video_cli=cli_path,
            video_media_dir=case_media,
            video_generation_timeout=timeout,
            video_idle_unload_seconds=0.0,
        )
        with TestClient(create_app(cfg), base_url="http://localhost") as client:
            submit = client.post(
                "/api/v1/videos/generations",
                json={
                    "prompt": "edge case test",
                    "width": 256,
                    "height": 160,
                    "fps": 8,
                    "num_frames": 4,
                    "steps": 2,
                    "device": "cpu",
                },
            )
            assert submit.status_code == 202
            job_id = submit.json()["id"]
            final = _poll_until_terminal(client, job_id)
            assert client.get("/api/v1/videos/gallery").json() == []
            assert not (case_media / ".work" / job_id).exists()
            assert not list(case_media.glob("*.mp4"))
            assert not list(case_media.glob(".tmp-*"))
            assert not list(case_media.glob("*.json"))
            return final, case_media

    # 1. Non-zero CLI exit code (non-OOM) -> video_generation_failed
    fail_cli = _write_fake_video_cli(tmp_path / "fail_exit", step_delay=0.01, fail=True)
    res_fail, _ = run_case(fail_cli)
    assert res_fail["state"] == "failed"
    assert res_fail["error_code"] == "video_generation_failed"

    # 2. Unterminated trailing OOM line (no trailing newline before exit) -> out_of_memory
    oom_no_nl = _write_script(
        tmp_path / "oom_no_newline",
        """
        import sys
        if "--help" in sys.argv:
            print("sd-cli -M vid_gen --video-frames N")
            sys.exit(0)
        sys.stdout.write("CUDA error: out of memory")
        sys.stdout.flush()
        sys.exit(1)
        """,
    )
    res_oom, _ = run_case(oom_no_nl)
    assert res_oom["state"] == "failed"
    assert res_oom["error_code"] == "out_of_memory"

    # 3. Runner exits 0 without writing any artifacts -> video_generation_failed
    no_art = _write_script(
        tmp_path / "no_artifacts",
        """
        import sys
        if "--help" in sys.argv:
            print("sd-cli -M vid_gen --video-frames N")
            sys.exit(0)
        print("sampling 2/2 - 0.1s/it", flush=True)
        sys.exit(0)
        """,
    )
    res_no_art, _ = run_case(no_art)
    assert res_no_art["state"] == "failed"
    assert res_no_art["error_code"] == "video_generation_failed"

    # 4. Runner exits 0 writing only 0-byte empty PNG frames -> video_generation_failed
    empty_frames = _write_script(
        tmp_path / "empty_frames",
        """
        import sys
        from pathlib import Path
        args = sys.argv[1:]
        if "--help" in args:
            print("sd-cli -M vid_gen --video-frames N")
            sys.exit(0)
        out_dir = Path(args[args.index("-o") + 1]).parent
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "frame_000001.png").write_bytes(b"")
        sys.exit(0)
        """,
    )
    res_empty, _ = run_case(empty_frames)
    assert res_empty["state"] == "failed"
    assert res_empty["error_code"] == "video_generation_failed"

    # 5. Runner writes corrupt non-PNG bytes -> ffmpeg fails -> video_postprocess_failed
    if discover_ffmpeg() is not None:
        corrupt_frames = _write_script(
            tmp_path / "corrupt_frames",
            """
            import sys
            from pathlib import Path
            args = sys.argv[1:]
            if "--help" in args:
                print("sd-cli -M vid_gen --video-frames N")
                sys.exit(0)
            out_dir = Path(args[args.index("-o") + 1]).parent
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "frame_000001.png").write_bytes(b"NOT_A_VALID_PNG_STREAM_1234567890")
            sys.exit(0)
            """,
        )
        res_corrupt, _ = run_case(corrupt_frames)
        assert res_corrupt["state"] == "failed"
        assert res_corrupt["error_code"] == "video_postprocess_failed"

    # 6. Runner hangs past video_generation_timeout -> engine_timeout + cleanup
    hung_cli = _write_script(
        tmp_path / "hung_runner",
        """
        import sys, time
        if "--help" in sys.argv:
            print("sd-cli -M vid_gen --video-frames N")
            sys.exit(0)
        print("loading model tensors...", flush=True)
        time.sleep(10)
        """,
    )
    res_timeout, _ = run_case(hung_cli, timeout=1.0)
    assert res_timeout["state"] == "failed"
    assert res_timeout["error_code"] == "engine_timeout"


def test_artifact_discovery_symlink_ancestors_store_search_and_external_edge_cases(tmp_path):
    # 1. collect_work_dir_artifact edge cases
    work_thumb_clip = tmp_path / "work_clip_with_thumb"
    work_thumb_clip.mkdir()
    (work_thumb_clip / "preview.png").write_bytes(TINY_PNG)
    (work_thumb_clip / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
    frames, clip = collect_work_dir_artifact(work_thumb_clip)
    assert frames == []
    assert clip == (work_thumb_clip / "clip.mp4").resolve()

    work_nested = tmp_path / "work_nested"
    (work_nested / "samples").mkdir(parents=True)
    (work_nested / "samples" / "f_2.png").write_bytes(TINY_PNG)
    (work_nested / "samples" / "f_10.png").write_bytes(TINY_PNG)
    (work_nested / "samples" / "f_1.png").write_bytes(TINY_PNG)
    (work_nested / "samples" / "zero.png").write_bytes(b"")
    n_frames, n_clip = collect_work_dir_artifact(work_nested)
    assert n_clip is None
    assert [p.name for p in n_frames] == ["f_1.png", "f_2.png", "f_10.png"]

    symlink_work = tmp_path / "symlink_work"
    symlink_work.symlink_to(work_nested)
    assert collect_work_dir_artifact(symlink_work) == ([], None)

    # 2. Explicit configured ffmpeg_bin does not silently fall back to system /usr/bin/ffmpeg
    assert discover_ffmpeg(tmp_path / "nonexistent-ffmpeg") is None

    # 3. Symlink ancestor directory inside work_dir & symlink media_dir rejected
    if discover_ffmpeg() is not None:
        proc = FfmpegPostProcessor()
        real_dir = tmp_path / "real_frames"
        real_dir.mkdir()
        real_frame = real_dir / "frame_000001.png"
        real_frame.write_bytes(TINY_PNG)

        work_sym = tmp_path / "work_sym"
        work_sym.mkdir()
        (work_sym / "sub_link").symlink_to(real_dir)
        with pytest.raises(VideoError) as exc_anc:
            asyncio.run(
                proc.assemble(
                    frames=[work_sym / "sub_link" / "frame_000001.png"],
                    work_dir=work_sym,
                    media_dir=tmp_path / "media_ok",
                    video_id="anc_test",
                    width=256,
                    height=160,
                    fps=8,
                )
            )
        assert exc_anc.value.code == "invalid_path"

        real_media = tmp_path / "real_media"
        real_media.mkdir()
        sym_media = tmp_path / "sym_media"
        sym_media.symlink_to(real_media)
        ok_frame = work_sym / "ok.png"
        ok_frame.write_bytes(TINY_PNG)
        with pytest.raises(VideoError) as exc_media:
            asyncio.run(
                proc.assemble(
                    frames=[ok_frame],
                    work_dir=work_sym,
                    media_dir=sym_media,
                    video_id="sym_media_test",
                    width=256,
                    height=160,
                    fps=8,
                )
            )
        assert exc_media.value.code == "invalid_path"

    # 4. VideoStore query search filters before applying limit/offset
    db = Database(tmp_path / "store_db")
    db.initialize()
    store = VideoStore(db)
    store.initialize()
    for idx in range(5):
        store.save_video(
            VideoRecord(
                id=f"vid-{idx}",
                job_id=f"job-{idx}",
                filename=f"vid-{idx}.mp4",
                url=f"/api/v1/videos/gallery/vid-{idx}/file",
                prompt="needle match" if idx == 0 else f"other prompt {idx}",
                backend_id="local-video",
                backend_kind="local",
                width=256,
                height=160,
                fps=8,
                num_frames=8,
                duration_seconds=1.0,
                steps=4,
                cfg_scale=6.0,
                seed=idx,
                created_at=f"2026-12-08T10:00:0{idx}Z",
            )
        )
    # vid-0 is oldest (outside top-2 unfiltered), so query with limit=1 must still find it
    matches = store.videos(query="needle", limit=1, offset=0)
    assert [m.id for m in matches] == ["vid-0"]

    # 5. ExternalHttpVideoBackend edge cases: empty base64, remote OOM, URL-encoded job ID, clip_url
    async def exercise_external():
        # Empty base64 frame rejected cleanly
        empty_b64_backend = ExternalHttpVideoBackend(
            "https://vid.example.test/v1",
            poll_interval=0.05,
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json={"state": "completed", "frames_base64": [""]},
                )
            ),
        )
        ctx = VideoGenerationContext(
            job_id="ext-empty",
            parameters=VideoParameters(prompt="test", width=256, height=160, fps=8, num_frames=4),
            resolved_seed=1,
        )
        wdir = tmp_path / "ext_work_1"
        wdir.mkdir()
        with pytest.raises(VideoError) as exc_empty:
            await empty_b64_backend.generate(ctx, wdir)
        assert exc_empty.value.code == "video_generation_failed"

        # Remote OOM + URL-encoded job ID with slash
        seen_paths: list[str] = []

        def oom_handler(req: httpx.Request) -> httpx.Response:
            seen_paths.append(req.url.raw_path.decode("ascii"))
            if req.method == "POST":
                return httpx.Response(202, json={"id": "team/job 99", "state": "running"})
            return httpx.Response(200, json={"state": "failed", "error_code": "out_of_memory"})

        oom_backend = ExternalHttpVideoBackend(
            "https://vid.example.test/v1",
            poll_interval=0.05,
            transport=httpx.MockTransport(oom_handler),
        )
        with pytest.raises(VideoError) as exc_oom:
            await oom_backend.generate(ctx, wdir)
        assert exc_oom.value.code == "out_of_memory"
        assert "/v1/generations/team%2Fjob%2099" in seen_paths

        # Same-origin clip_url download path
        def clip_handler(req: httpx.Request) -> httpx.Response:
            if req.method == "POST":
                return httpx.Response(
                    200, json={"state": "completed", "clip_url": "/v1/files/out.mp4"}
                )
            if req.url.path == "/v1/files/out.mp4":
                return httpx.Response(200, content=b"\x00\x00\x00\x18ftypmp42test")
            return httpx.Response(404)

        clip_backend = ExternalHttpVideoBackend(
            "https://vid.example.test/v1",
            transport=httpx.MockTransport(clip_handler),
        )
        wdir2 = tmp_path / "ext_work_2"
        wdir2.mkdir()
        art = await clip_backend.generate(ctx, wdir2)
        assert art.clip_path is not None and art.clip_path.is_file()
        assert art.clip_path.read_bytes().startswith(b"\x00\x00\x00\x18ftypmp42")

    asyncio.run(exercise_external())


def test_concurrent_queued_video_jobs_complete_serially_and_clean_up(tmp_path):
    if discover_ffmpeg() is None:
        pytest.skip("ffmpeg not available in CI environment")

    cli = _write_fake_video_cli(tmp_path / "sd-cli", step_delay=0.02, frame_count_override=4)
    media_dir = tmp_path / "media" / "videos"
    config = RuntimeConfig(
        data_dir=tmp_path / "data",
        ollama_enabled=False,
        video_cli=cli,
        video_media_dir=media_dir,
        video_idle_unload_seconds=0.0,
    )
    with TestClient(create_app(config), base_url="http://localhost") as client:
        req = {
            "width": 256,
            "height": 160,
            "fps": 8,
            "num_frames": 4,
            "steps": 3,
            "device": "cpu",
        }
        r1 = client.post(
            "/api/v1/videos/generations", json={**req, "prompt": "clip one", "seed": 1}
        )
        r2 = client.post(
            "/api/v1/videos/generations", json={**req, "prompt": "clip two", "seed": 2}
        )
        assert r1.status_code == 202 and r2.status_code == 202

        j1 = _poll_until_terminal(client, r1.json()["id"])
        j2 = _poll_until_terminal(client, r2.json()["id"])
        assert j1["state"] == "completed"
        assert j2["state"] == "completed"
        assert j1["video_id"] != j2["video_id"]
        assert (media_dir / f"{j1['video_id']}.mp4").is_file()
        assert (media_dir / f"{j2['video_id']}.mp4").is_file()
        assert not (media_dir / ".work" / j1["id"]).exists()
        assert not (media_dir / ".work" / j2["id"]).exists()

        stats = client.get("/api/v1/videos/stats").json()
        assert stats["total_videos"] == 2
        assert stats["completed_jobs"] == 2
        assert stats["queue_depth"] == 0
        assert stats["active_job_id"] is None


def test_parse_video_progress_line_ignores_diffusers_loading_bars():
    phase, sc, st, fc, ft = parse_video_progress_line(
        "Loading pipeline components...:  60%|██████| 3/5 [00:00<00:00, 13.89it/s]",
        fallback_steps=12,
        fallback_frames=16,
    )
    assert phase == "loading_model"
    assert (sc, st, fc, ft) == (None, None, None, None)

    phase2, sc2, st2, fc2, ft2 = parse_video_progress_line(
        "Loading weights: 100%|████████| 372/372 [00:01<00:00, 310.0it/s]",
        fallback_steps=12,
        fallback_frames=16,
    )
    assert phase2 == "loading_model"
    assert (sc2, st2, fc2, ft2) == (None, None, None, None)

    phase3, sc3, st3, fc3, ft3 = parse_video_progress_line(
        "Sampling step 7/12",
        fallback_steps=12,
        fallback_frames=16,
    )
    assert phase3 == "rendering"
    assert (sc3, st3) == (7, 12)
    assert (fc3, ft3) == (None, None)


def test_external_http_video_backend_ssrf_and_client_hardening():
    from omnicore.video.backends import ExternalHttpVideoBackend, validate_external_video_url

    for blocked in (
        "file:///etc/passwd",
        "http://169.254.169.254/latest/meta-data",
        "http://metadata.google.internal/computeMetadata/v1",
        "http://192.168.1.50:8090",
    ):
        with pytest.raises(VideoError) as exc:
            validate_external_video_url(blocked)
        assert exc.value.code == "video_invalid_endpoint"
        assert exc.value.status in {403, 422}

    assert validate_external_video_url("http://127.0.0.1:8090/v1/") == "http://127.0.0.1:8090/v1"
    backend = ExternalHttpVideoBackend("http://127.0.0.1:8090/v1", request_timeout=900.0)
    client = backend._client(timeout=backend.request_timeout)
    assert client._trust_env is False
    asyncio.run(client.aclose())
