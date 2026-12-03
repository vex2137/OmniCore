"""Automated tests for the built-in responsive Desktop & Mobile Web UI routes and security."""

from __future__ import annotations

import re
from dataclasses import replace

from fastapi.testclient import TestClient

from omnicore.app import create_app


def test_web_ui_shell_and_assets_served_with_safe_allowlist(client):
    index = client.get("/")
    assert index.status_code == 200
    assert "text/html" in index.headers["content-type"]
    assert index.headers["cache-control"] == "no-cache, must-revalidate"
    assert "/ui/styles.css" in index.text
    assert "/ui/app.js" in index.text
    assert 'id="app-version" class="brand-version">v1.1.0-rc.1<' in index.text
    assert 'rel="icon" type="image/svg+xml" href="data:image/svg+xml,' in index.text
    assert 'rel="shortcut icon" type="image/svg+xml" href="data:image/svg+xml,' in index.text
    assert "#8b80f9" in index.text
    assert 'id="view-images"' in index.text
    assert 'id="img-progress-bar"' in index.text
    assert 'id="lightbox"' in index.text
    assert 'class="mobile-bottom-nav mobile-only"' in index.text
    assert 'id="btn-model-drawer"' in index.text
    assert 'id="chat-model-drawer"' in index.text
    assert 'id="btn-instructions-drawer"' in index.text
    assert 'id="chat-instructions-drawer"' in index.text
    assert 'id="rt-kv-k"' in index.text
    assert 'id="rt-kv-v"' in index.text
    assert 'id="rt-vram-estimate"' in index.text
    assert 'id="rt-ctx-presets"' in index.text
    assert 'id="rt-temp-presets"' in index.text
    assert 'id="rt-max-tokens-auto"' in index.text
    assert 'id="img-presets-label"' in index.text
    assert 'id="btn-browse-folder"' in index.text
    assert 'id="folder-picker-modal"' in index.text
    assert 'id="btn-img-manage-dirs"' in index.text
    assert 'id="img-scan-dirs-bar"' in index.text
    assert 'id="img-model-modal"' in index.text
    assert 'id="img-comp-llm"' in index.text
    assert 'id="img-comp-t5xxl"' in index.text
    assert 'id="img-comp-clip-l"' in index.text
    assert 'id="img-comp-vae"' in index.text
    assert 'id="btn-new-chat" class="btn btn-sm btn-primary btn-new-chat"' in index.text
    assert "RTX 4060" not in index.text
    assert "Maks. 8 GB" not in index.text

    index_html = client.get("/index.html")
    assert index_html.status_code == 200
    assert index_html.headers["cache-control"] == "no-cache, must-revalidate"

    for icon_path in ("/favicon.ico", "/ui/icon.svg"):
        favicon = client.get(icon_path)
        assert favicon.status_code == 200
        assert "image/svg+xml" in favicon.headers["content-type"]
        assert favicon.headers["cache-control"] == "public, max-age=3600"
        assert "#8b80f9" in favicon.text

    css = client.get("/ui/styles.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]
    assert css.headers["cache-control"] == "no-cache, must-revalidate"
    assert "100dvh" in css.text
    assert "min-height: 44px" in css.text
    assert "::-webkit-scrollbar" in css.text
    # Performance-first & Chromium scrollbar rules (checked on comment-stripped CSS)
    css_without_comments = re.sub(r"/\*.*?\*/", "", css.text, flags=re.S)
    assert "backdrop-filter" not in css_without_comments
    assert "scrollbar-width" not in css_without_comments
    assert "scrollbar-color" not in css_without_comments
    assert "repeat(4, minmax(0, 1fr))" in css_without_comments
    assert '<details id="img-advanced-details" class="accordion">' in index.text

    for asset in ("api.js", "i18n.js", "app.js"):
        resp = client.get(f"/ui/{asset}")
        assert resp.status_code == 200
        assert "javascript" in resp.headers["content-type"]
        assert resp.headers["cache-control"] == "no-cache, must-revalidate"
        assert "RTX 4060" not in resp.text
        assert "Maks. 8 GB" not in resp.text

    # Unlisted Python files and traversal attempts must be rejected
    assert client.get("/ui/routes.py").status_code == 404
    assert client.get("/ui/__init__.py").status_code == 404
    assert client.get("/ui/..%2Fapp.py").status_code == 404


def test_web_ui_shell_accessible_with_remote_token_while_api_remains_401(config):
    token = "RemoteAccessTokenForMobileClient123456"
    remote_cfg = replace(config, host="0.0.0.0", allow_remote=True, api_token=token)
    with TestClient(create_app(remote_cfg), base_url="http://localhost") as client:
        # Static shell loads so Android/desktop browser can prompt for Bearer token
        shell = client.get("/")
        assert shell.status_code == 200
        assert token not in shell.text
        assert client.get("/favicon.ico").status_code == 200
        assert client.get("/ui/styles.css").status_code == 200
        assert client.get("/ui/app.js").status_code == 200

        # Every API & OpenAPI endpoint stays strictly 401 without Bearer token
        for path in (
            "/api/v1/health",
            "/api/v1/vram/status",
            "/api/v1/images/gallery",
            "/api/v1/images/engines",
            "/api/v1/files/browse",
            "/openapi.json",
        ):
            assert client.get(path).status_code == 401


def test_files_browse_endpoint_lists_safe_subdirectories_and_blocks_outside_roots(client, config):
    # Create visible, hidden, and symlink subdirectories inside config.data_dir (an allowed root)
    root = config.data_dir / "browse_test_root"
    (root / "alpha").mkdir(parents=True)
    (root / "beta").mkdir(parents=True)
    (root / ".secret").mkdir(parents=True)
    (root / "plain.txt").write_text("hello", encoding="utf-8")
    symlink_dir = root / "link_outside"
    symlink_dir.symlink_to(config.data_dir.parent)

    default_resp = client.get("/api/v1/files/browse")
    assert default_resp.status_code == 200
    default_body = default_resp.json()
    assert default_body["current"]
    assert default_body["home"]
    assert isinstance(default_body["entries"], list)

    resp = client.get("/api/v1/files/browse", params={"path": str(root)})
    assert resp.status_code == 200
    body = resp.json()
    assert body["current"] == str(root.resolve())
    assert body["parent"] == str(config.data_dir.resolve())
    names = [entry["name"] for entry in body["entries"]]
    assert names == ["alpha", "beta"]

    # Paths outside allowed roots and traversal must be rejected with 403
    for blocked in ("/etc", "/", str(root / ".." / ".." / ".." / "etc")):
        err = client.get("/api/v1/files/browse", params={"path": blocked})
        assert err.status_code == 403
        assert err.json()["error"]["code"] == "invalid_path"


def test_generation_parameters_allow_model_max_unlimited_tokens(client):
    import pytest
    from pydantic import ValidationError

    from omnicore.text.types import GenerationParameters

    assert GenerationParameters(max_tokens=None, context_size=262144).context_size == 262144
    assert GenerationParameters(max_tokens=-1, context_size=1_048_576).max_tokens == -1
    assert GenerationParameters(max_tokens=262144, context_size=262144).max_tokens == 262144
    with pytest.raises(ValidationError):
        GenerationParameters(max_tokens=0)

    # Validation errors expose field-level detail without echoing sensitive input values
    bad = client.post(
        "/api/v1/text/models/nonexistent/load",
        json={"context_size": 2_000_000, "system_prompt": "secret-user-text"},
        headers={"Accept-Language": "pl-PL"},
    )
    assert bad.status_code == 422
    err = bad.json()["error"]
    assert err["code"] == "validation_error"
    assert "context_size" in err.get("detail", "")
    assert "secret-user-text" not in bad.text


def test_image_directories_and_multicomponent_models(client, config):
    from pathlib import Path

    from omnicore.image.engine import StableDiffusionEngine
    from omnicore.image.types import ImageModelRecord, ImageParameters

    # Create a custom scan directory under config.data_dir containing a FLUX.2-klein subfolder
    custom_root = config.data_dir / "extra_sd_models"
    flux_dir = custom_root / "flux2-klein"
    flux_dir.mkdir(parents=True)
    diff_file = flux_dir / "flux2-klein-Q4_K_M.gguf"
    llm_file = flux_dir / "qwen3-4b-Q4_K_M.gguf"
    vae_file = flux_dir / "flux2_ae.safetensors"
    diff_file.write_bytes(b"GGUF" + b"\x00" * 64)
    llm_file.write_bytes(b"GGUF" + b"\x00" * 64)
    vae_file.write_bytes(b"ST" + b"\x00" * 64)

    # Blocked directory outside $HOME / allowed roots must return 403
    denied = client.post("/api/v1/images/directories", json={"path": "/etc"})
    assert denied.status_code == 403

    # Register custom scan directory & auto-scan
    added = client.post("/api/v1/images/directories", json={"path": str(custom_root)})
    assert added.status_code == 201
    dirs_body = added.json()
    assert str(custom_root.resolve()) in dirs_body["directories"]
    assert str(custom_root.resolve()) in dirs_body["removable"]

    # Companion files must be auto-paired and NOT listed as standalone broken models
    models = client.get("/api/v1/images/models").json()
    assert len(models) == 1
    m = models[0]
    assert m["architecture"] == "flux2"
    assert m["use_diffusion_model"] is True
    assert m["llm_path"] == str(llm_file.resolve())
    assert m["vae_path"] == str(vae_file.resolve())

    # Update companion paths via PUT /api/v1/images/models/{id}
    t5_file = flux_dir / "t5xxl_fp8.safetensors"
    clip_file = flux_dir / "clip_l.safetensors"
    t5_file.write_bytes(b"T5" + b"\x00" * 32)
    clip_file.write_bytes(b"CL" + b"\x00" * 32)
    updated = client.put(
        f"/api/v1/images/models/{m['id']}",
        json={
            "t5xxl_path": str(t5_file.resolve()),
            "clip_l_path": str(clip_file.resolve()),
        },
    )
    assert updated.status_code == 200
    upd_rec = ImageModelRecord.model_validate(updated.json())
    engine = StableDiffusionEngine()
    cli_args = engine.build_cli_args(
        upd_rec,
        Path(upd_rec.location),
        ImageParameters(prompt="a mountain"),
        42,
        config.data_dir / "out.png",
    )
    assert "--diffusion-model" in cli_args
    assert "-m" not in cli_args
    assert "--llm" in cli_args and str(llm_file.resolve()) in cli_args
    assert "--vae" in cli_args and str(vae_file.resolve()) in cli_args
    assert "--t5xxl" in cli_args and str(t5_file.resolve()) in cli_args
    assert "--clip_l" in cli_args and str(clip_file.resolve()) in cli_args

    # Removing custom scan directory succeeds while default directory remains
    removed = client.delete("/api/v1/images/directories", params={"path": str(custom_root)})
    assert removed.status_code == 200
    assert str(custom_root.resolve()) not in removed.json()["directories"]


def test_startup_prints_isolated_clickable_url(config, capsys):
    local_cfg = replace(config, host="127.0.0.1", port=8765)
    with TestClient(create_app(local_cfg), base_url="http://localhost"):
        pass
    out = capsys.readouterr().out
    assert "http://127.0.0.1:8765" in out
