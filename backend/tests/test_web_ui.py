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
    assert 'id="app-version" class="brand-version">v1.3.0<' in index.text
    assert 'rel="icon" type="image/svg+xml" href="data:image/svg+xml,' in index.text
    assert 'rel="shortcut icon" type="image/svg+xml" href="data:image/svg+xml,' in index.text
    assert "#8b80f9" in index.text
    assert 'id="view-images"' in index.text
    assert 'id="img-progress-bar"' in index.text
    assert 'id="lightbox"' in index.text
    assert 'class="mobile-bottom-nav mobile-only"' in index.text
    assert 'id="btn-model-drawer"' in index.text
    assert 'id="chat-model-drawer"' in index.text
    assert 'id="btn-instructions-drawer"' not in index.text
    assert 'id="chat-instructions-drawer"' not in index.text
    assert 'id="drawer-instructions-section"' in index.text
    assert 'id="chat-system-prompt"' in index.text
    assert 'id="chat-mode-switcher" class="mode-segmented"' in index.text
    assert 'id="chat-mode-select"' in index.text
    assert 'id="agent-access-bar"' in index.text
    assert 'data-access-mode="locked"' in index.text
    assert 'data-access-mode="restricted"' in index.text
    assert 'data-access-mode="full_access"' in index.text
    assert 'id="agent-access-mode"' in index.text
    assert 'id="btn-chat-pause"' in index.text
    assert 'id="rt-kv-k"' in index.text
    assert 'id="rt-kv-v"' in index.text
    assert 'id="rt-vram-estimate"' in index.text
    assert 'id="rt-ctx-presets"' in index.text
    assert 'id="rt-ctx-val"' in index.text
    assert 'type="number"' in index.text
    assert 'id="rt-ctx" class="range" type="range" min="0" max="1000"' in index.text
    assert 'id="btn-engine-diag"' not in index.text
    assert 'id="engine-diag-popover"' not in index.text
    assert 'id="topbar-chat-controls"' in index.text
    assert 'id="btn-chat-clear"' in index.text
    assert index.text.count('id="settings-engine-diagnostics"') == 1
    assert 'id="btn-diag-refresh"' in index.text
    assert 'id="btn-diag-copy"' in index.text
    assert 'id="btn-diag-force-stop"' in index.text
    assert 'id="diag-stderr-tail"' in index.text
    assert 'id="rt-flash-attn"' in index.text
    assert 'id="btn-thinking-toggle"' in index.text
    assert 'id="btn-attach-file"' in index.text
    assert 'id="chat-file-input"' in index.text
    assert 'id="chat-attachments-strip"' in index.text
    assert 'id="btn-internet-toggle"' in index.text
    assert 'id="btn-notify-toggle"' in index.text
    assert 'id="btn-test-sound"' in index.text
    assert 'class="composer-pill composer-inline-pill"' in index.text
    assert 'id="ctx-ring-btn"' in index.text
    assert 'class="ctx-ring-btn ctx-ring-btn-compact"' in index.text
    assert 'id="ctx-ring-popover"' in index.text
    assert 'id="composer-sampling-presets"' not in index.text
    assert 'id="composer-sampling-panel"' not in index.text
    assert 'id="btn-scroll-bottom"' in index.text
    assert 'id="instructions-token-badge"' in index.text
    assert 'step="1"' in index.text
    assert 'step="256"' not in index.text
    assert (
        'id="set-llm-max-tokens" class="input" type="number" min="64" max="131072" step="1"'
        in index.text
    )
    assert 'id="rt-temp-presets"' in index.text
    assert 'id="rt-max-tokens-auto"' not in index.text
    assert 'id="rt-repeat-penalty"' in index.text
    assert 'id="rt-threads"' in index.text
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
    assert ".topbar-chat-controls" in css_without_comments
    assert ".mode-segmented" in css_without_comments
    assert ".composer-pause-btn" in css_without_comments
    assert ".settings-diag-card" in css_without_comments
    assert ".message-meta-actions-row" in css_without_comments
    assert ".drawer-instructions-section" in css_without_comments
    assert "min-height: 360px" in css_without_comments
    assert '<details id="img-advanced-details" class="accordion">' in index.text

    for asset in ("api.js", "i18n.js", "app.js"):
        resp = client.get(f"/ui/{asset}")
        assert resp.status_code == 200
        assert "javascript" in resp.headers["content-type"]
        assert resp.headers["cache-control"] == "no-cache, must-revalidate"
        assert "RTX 4060" not in resp.text
        assert "Maks. 8 GB" not in resp.text
        if asset == "app.js":
            assert "data-code-action" in resp.text
            assert "clearMessages" in resp.text
            assert "pauseActiveGeneration" in resp.text
            assert "resumePausedGeneration" in resp.text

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


def test_agents_web_search_endpoint_returns_parsed_results(client):
    import ipaddress

    import httpx

    from omnicore.agents.web import WebTools

    html = (
        '<a class="result__a" href="https://example.org/omnicore">OmniCore Docs</a>'
        '<a class="result__snippet" href="#">Local AI workspace.</a>'
    )
    public_ip = ipaddress.ip_address("93.184.216.34")
    client.app.state.text.agents.web = WebTools(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, html=html)),
        resolver=lambda host, port: public_ip,
    )
    resp = client.post(
        "/api/v1/agents/web-search",
        json={"query": "omnicore", "max_results": 3},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["query"] == "omnicore"
    assert body["results"] == [
        {
            "url": "https://example.org/omnicore",
            "title": "OmniCore Docs",
            "snippet": "Local AI workspace.",
        }
    ]


def test_attachment_pdf_extraction_endpoint(client):
    import base64

    minimal_pdf = (
        b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n"
        b"2 0 obj << /Length 33 >> stream\nBT (Hello OmniCore PDF) Tj ET\nendstream endobj\n%%EOF"
    )
    resp = client.post(
        "/api/v1/attachments/extract",
        json={
            "filename": "notes.pdf",
            "content_type": "application/pdf",
            "data_base64": "data:application/pdf;base64," + base64.b64encode(minimal_pdf).decode(),
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["filename"] == "notes.pdf"
    assert "Hello OmniCore PDF" in body["text"]
    assert body["truncated"] is False

    bad = client.post(
        "/api/v1/attachments/extract",
        json={
            "filename": "fake.pdf",
            "content_type": "application/pdf",
            "data_base64": base64.b64encode(b"not a pdf").decode(),
        },
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "invalid_pdf"


def test_web_ui_audio_studio_shell_assets_and_i18n_parity(client):
    index = client.get("/")
    assert index.status_code == 200
    for marker in (
        'data-view="audio"',
        'id="view-audio"',
        'id="audio-mode-switcher"',
        'data-audio-mode="tts"',
        'data-audio-mode="sfx"',
        'data-audio-mode="music"',
        'id="audio-backend-select"',
        'id="audio-external-config-box"',
        'id="audio-ext-url"',
        'id="audio-ext-style"',
        'id="btn-audio-ext-save"',
        'id="audio-config-form"',
        'id="set-audio-ext-url"',
        'id="set-audio-ext-style"',
        'id="set-audio-ext-allow-private"',
        'data-i18n="settings.diag_title"',
        'class="shortcuts-list shortcuts-grid-2"',
        'id="audio-format"',
        'id="audio-progress-bar"',
        'id="audio-featured-player"',
        'id="audio-waveform-canvas"',
        'id="audio-history-list"',
    ):
        assert marker in index.text
    assert "Diagnostyka i błędy" not in index.text

    api_js = client.get("/ui/api.js")
    assert api_js.status_code == 200
    assert "/api/v1/audio/capabilities" in api_js.text
    assert "/api/v1/audio/config" in api_js.text
    assert "/api/v1/audio/jobs" in api_js.text

    app_js = client.get("/ui/app.js")
    assert app_js.status_code == 200
    assert "/api/v1/audio/events?job_id=" in app_js.text
    assert "loadAudioInFeaturedPlayer" in app_js.text
    assert "isEditableTarget" in app_js.text
    assert "isAltGrEvent" in app_js.text
    assert "syncShortcutTooltips" in app_js.text
    assert 'view_videos: "Alt+3"' in app_js.text
    assert 'view_audio: "Alt+4"' in app_js.text
    assert 'view_settings: "Alt+8"' in app_js.text

    i18n_js = client.get("/ui/i18n.js")
    assert i18n_js.status_code == 200
    en_block = i18n_js.text.split("const EN = {", 1)[1].split("};", 1)[0]
    pl_block = i18n_js.text.split("const PL = {", 1)[1].split("};", 1)[0]
    en_keys = set(re.findall(r'"([^"]+)"\s*:', en_block))
    pl_keys = set(re.findall(r'"([^"]+)"\s*:', pl_block))
    assert en_keys == pl_keys
    assert "nav.audio" in en_keys
    assert "audio.title" in en_keys
    assert "audio.mode_music" in en_keys
    assert "audio.ext_url_label" in en_keys
    assert "settings.audio_api_title" in en_keys
    assert "settings.shortcut_view_audio" in en_keys
    assert "settings.shortcut_view_videos" in en_keys
    assert "settings.diag_title" in en_keys

    caps = client.get("/api/v1/audio/capabilities")
    assert caps.status_code == 200
    body = caps.json()
    assert body["modes"] == ["tts", "sfx", "music"]
    assert body["formats"] == ["wav", "mp3", "ogg", "flac"]
    assert len(body["presets"]) >= 6

    cfg = client.get("/api/v1/audio/config")
    assert cfg.status_code == 200
    assert "external_url" in cfg.json()
