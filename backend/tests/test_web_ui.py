"""Automated tests for the built-in responsive Desktop & Mobile Web UI routes and security."""

from __future__ import annotations

import re
from dataclasses import replace

from fastapi.testclient import TestClient

from omnicore import __version__
from omnicore.app import create_app


def test_web_ui_shell_and_assets_served_with_safe_allowlist(client):
    index = client.get("/")
    assert index.status_code == 200
    assert "text/html" in index.headers["content-type"]
    assert index.headers["cache-control"] == "no-cache, must-revalidate"
    assert "/ui/styles.css" in index.text
    assert "/ui/app.js" in index.text
    assert f'id="app-version" class="brand-version">v{__version__}<' in index.text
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
    assert 'id="rt-vision-row"' in index.text
    assert 'id="rt-enable-mmproj"' in index.text
    assert 'id="btn-topbar-vision"' in index.text
    assert 'id="btn-topbar-strata"' in index.text
    assert 'id="btn-artifacts-drawer"' in index.text
    assert 'id="artifacts-drawer"' in index.text
    assert 'data-ctx-preset="131072"' in index.text
    assert 'id="rt-spec-type"' in index.text
    assert 'value="auto" selected' in index.text
    assert 'value="ngram-mod"' in index.text
    assert 'value="draft-dflash2"' in index.text
    assert 'value="draft-mtp"' in index.text
    assert 'value="draft-simple-0.8b"' in index.text
    assert 'id="btn-thinking-toggle"' in index.text
    assert 'id="btn-attach-file"' in index.text
    assert 'id="btn-attach-image"' not in index.text
    assert 'id="chat-image-input"' not in index.text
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
        'id="audio-device-runner-note"',
        'id="audio-style"',
        'id="btn-minimal-mode"',
        'id="audio-featured-player"',
        'id="audio-waveform-canvas"',
        'id="audio-history-list"',
    ):
        assert marker in index.text
    for removed in ('id="audio-voice"', 'id="audio-language"', 'id="audio-presets"'):
        assert removed not in index.text
    assert "Diagnostyka i błędy" not in index.text

    styles = client.get("/ui/styles.css")
    assert styles.status_code == 200
    assert ".progress-fill.indeterminate" in styles.text
    assert "omnicore-indeterminate" in styles.text
    assert ".app-shell.minimal-mode" in styles.text
    assert ".textarea-audio-style" in styles.text

    api_js = client.get("/ui/api.js")
    assert api_js.status_code == 200
    assert "/api/v1/audio/capabilities" in api_js.text
    assert "/api/v1/audio/config" in api_js.text
    assert "/api/v1/audio/jobs" in api_js.text

    app_js = client.get("/ui/app.js")
    assert app_js.status_code == 200
    assert "/api/v1/audio/events?job_id=" in app_js.text
    assert "loadAudioInFeaturedPlayer" in app_js.text
    assert "audioDurationUserEdited" in app_js.text
    assert "startAudioElapsedTicker" in app_js.text
    assert "applyMinimalMode" in app_js.text
    assert "autoResizeAudioTextarea" in app_js.text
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
    assert "audio.style_label" in en_keys
    assert "audio.state_running" in en_keys
    assert "audio.ext_url_label" in en_keys
    assert "audio.metrics_initializing" in en_keys
    assert "audio.phase_loading_model" in en_keys
    assert "audio.device_managed_by_runner" in en_keys
    assert "audio.runner_runtime_hint" in en_keys
    assert "sidebar.minimal_mode_on" in en_keys
    assert "sidebar.minimal_mode_off" in en_keys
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


def test_minimalist_topbar_mobile_css_and_settings_bulk_conversations(client):
    index = client.get("/")
    assert index.status_code == 200
    html = index.text

    # Top bar is decluttered: standalone .topbar-chat-actions removed; actions live in overflow menu
    header_block = html.split('<header class="topbar">', 1)[1].split("</header>", 1)[0]
    assert 'class="topbar-chat-actions"' not in header_block
    assert 'id="btn-topbar-vision"' not in header_block
    assert 'id="btn-topbar-strata"' not in header_block
    assert 'id="model-pill-meta"' not in header_block
    assert 'id="btn-chat-overflow"' in header_block
    assert 'id="chat-overflow-menu"' in header_block
    assert 'id="btn-chat-export"' in header_block
    assert 'id="btn-chat-clear"' in header_block
    assert 'id="btn-chat-delete"' in header_block
    assert 'id="btn-artifacts-drawer"' in header_block
    assert 'id="btn-notify-toggle"' in header_block
    assert 'id="vram-pill"' in header_block
    assert 'id="btn-quick-unload"' in header_block

    # Verbose metadata & Vision/Strata toggles now live cleanly inside the model/runtime drawer
    drawer_block = html.split('id="chat-model-drawer"', 1)[1].split('id="chat-messages"', 1)[0]
    assert 'id="model-pill-meta"' in drawer_block
    assert 'id="btn-topbar-vision"' in drawer_block
    assert 'id="btn-topbar-strata"' in drawer_block

    # Settings global Data Management section & confirmation modal
    assert 'id="settings-data-card"' in html
    assert 'id="btn-settings-export-all-chats"' in html
    assert 'id="btn-settings-delete-all-chats"' in html
    assert 'id="confirm-delete-chats-modal"' in html
    assert 'id="btn-confirm-delete-all-chats"' in html

    # Mobile-first CSS guarantees zero horizontal overflow, compact 46px header, and 16px input
    css = client.get("/ui/styles.css").text
    assert "@media (max-width: 768px)" in css
    assert "height: 46px;" in css
    assert "font-size: 16px;" in css
    assert ".topbar-overflow-menu" in css
    assert ".list-row-loaded" in css
    assert ".btn-unload-active" in css

    # Global export-all & bulk delete conversations API round-trip
    c1 = client.post("/api/v1/text/conversations", json={"title": "First Chat"}).json()
    c2 = client.post("/api/v1/text/conversations", json={"title": "Second Chat"}).json()
    client.post(
        f"/api/v1/text/conversations/{c1['id']}/messages",
        json={"role": "user", "content": "Hello backup 1"},
    )
    client.post(
        f"/api/v1/text/conversations/{c2['id']}/messages",
        json={"role": "user", "content": "Hello backup 2"},
    )
    exported = client.get("/api/v1/text/conversations/export-all")
    assert exported.status_code == 200
    payload = exported.json()
    assert payload["schema_version"] == 1
    assert payload["count"] == 2
    titles = {item["title"] for item in payload["conversations"]}
    assert titles == {"First Chat", "Second Chat"}
    assert all(len(item["messages"]) == 1 for item in payload["conversations"])

    deleted = client.delete("/api/v1/text/conversations")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] == 2
    assert client.get("/api/v1/text/conversations").json() == []
    assert client.get("/api/v1/text/conversations/export-all").json()["count"] == 0


def test_unload_terminates_stubborn_strata_process_and_broadcasts_idle_vram(tmp_path):
    import asyncio
    import sys

    from omnicore.config import RuntimeConfig
    from omnicore.text.strata import StrataEngine

    # Spawn a real stubborn child process that ignores SIGTERM to prove 2s SIGTERM -> SIGKILL + reap
    async def exercise_process_kill():
        engine = StrataEngine("http://127.0.0.1:18082/v1", kill_orphans=False)
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)",
            start_new_session=True,
        )
        engine.process = proc
        engine.model = "Qwen4-35B-A3B"
        engine.active_model_id = "strata-model-1"
        engine.context_size = 32768
        engine.execution_device = "CUDA0"

        terminated = await engine.stop_process()
        assert proc.pid in terminated
        assert proc.returncode is not None  # Reaped cleanly, not a zombie
        assert engine.process is None
        assert engine.model is None
        assert engine.active_model_id is None
        assert engine.context_size is None
        assert engine.execution_device is None
        await engine.client.aclose()

    asyncio.run(exercise_process_kill())

    # Verify unload endpoints broadcast fresh idle nvidia_devices over WebSocket/EventHub
    cfg = RuntimeConfig(data_dir=tmp_path / "unload-data", ollama_enabled=False)
    app = create_app(cfg)
    vram_used_bytes = [7_600_000_000]

    async def fake_devices():
        total = 8_000_000_000
        used = vram_used_bytes[0]
        return [
            {
                "index": 0,
                "name": "Mock GPU",
                "total_bytes": total,
                "free_bytes": max(0, total - used),
                "driver_version": "560.0",
            }
        ]

    async def fake_proc_mem(_pid):
        return 0

    with TestClient(app, base_url="http://127.0.0.1") as local_client:
        orchestrator = app.state.vram
        orchestrator._vram_devices_fn = fake_devices
        orchestrator._vram_process_fn = fake_proc_mem

        # Register a mock Strata model and simulate active running Strata engine
        strata_model = app.state.text.store.add_model(
            backend="strata",
            location="Qwen4-35B-A3B",
            name="Qwen4 Strata",
            size_bytes=20_000_000_000,
            format="Strata",
        )
        stop_calls = []

        class MockStrata:
            id = "strata"
            is_running = True
            process = type("P", (), {"pid": 999999, "returncode": None})()
            model = "Qwen4-35B-A3B"
            active_model_id = strata_model.id
            context_size = 32768

            async def stop_process(self):
                stop_calls.append("stopped")
                self.is_running = False
                self.model = None
                self.active_model_id = None
                self.process = None
                vram_used_bytes[0] = 0
                return [999999]

            async def stop(self):
                await self.stop_process()

        mock_strata = MockStrata()
        app.state.text.strata = mock_strata
        app.state.text.engines["strata"] = mock_strata
        orchestrator.owner = "text"
        orchestrator.active_model = "Qwen4-35B-A3B"

        # Before unload, GET /api/v1/text/models reports metadata.loaded == True
        models_before = local_client.get("/api/v1/text/models").json()
        target_before = next(m for m in models_before if m["id"] == strata_model.id)
        assert target_before["metadata"]["loaded"] is True

        # Direct model unload from Modele tab releases process & broadcasts vram.updated with 0.0G
        with app.state.hub.subscribe() as queue:
            resp = local_client.post(f"/api/v1/text/models/{strata_model.id}/unload")
            assert resp.status_code == 200
            assert stop_calls == ["stopped"]
            events = []
            while not queue.empty():
                events.append(queue.get_nowait())
            vram_events = [ev for ev in events if ev.type == "vram.updated"]
            assert vram_events
            last_vram = vram_events[-1].task
            assert last_vram["owner"] == "none"
            assert last_vram["state"] == "idle"
            assert last_vram["active_model"] is None
            assert last_vram["nvidia_devices"][0]["used_bytes"] == 0

        models_after = local_client.get("/api/v1/text/models").json()
        target_after = next(m for m in models_after if m["id"] == strata_model.id)
        assert target_after["metadata"]["loaded"] is False

        # Re-activate and test POST /api/v1/vram/unload ("Zwolnij VRAM") even when is_running=False
        # (orphan process case)
        mock_strata.is_running = False
        vram_used_bytes[0] = 7_600_000_000
        orchestrator.owner = "text"
        orchestrator.active_model = "Qwen4-35B-A3B"
        with app.state.hub.subscribe() as queue:
            res_all = local_client.post("/api/v1/vram/unload")
            assert res_all.status_code == 200
            assert len(stop_calls) == 2
            body = res_all.json()
            assert body["owner"] == "none"
            assert body["state"] == "idle"
            assert body["nvidia_devices"][0]["used_bytes"] == 0
            events = []
            while not queue.empty():
                events.append(queue.get_nowait())
            vram_events = [ev for ev in events if ev.type == "vram.updated"]
            assert vram_events[-1].task["nvidia_devices"][0]["used_bytes"] == 0


def test_web_ui_exposes_extended_context_presets_kv_quants_ram_offload_and_rope(client):
    html = client.get("/").text
    assert 'data-ctx-preset="65536"' in html
    assert 'data-ctx-preset="131072"' in html
    assert 'data-ctx-preset="262144"' in html
    for kv_opt in ('value="q5_0"', 'value="q5_1"', 'value="q4_1"', 'value="iq4_nl"'):
        assert kv_opt in html
    assert 'id="rt-kv-ram-offload"' in html
    assert 'id="rt-rope-scaling"' in html
    assert 'value="yarn"' in html
    assert 'value="linear"' in html


def test_web_ui_clipboard_fallback_error_copy_and_artifact_save_wiring(client):
    app_js = client.get("/ui/app.js").text
    # Every clipboard copy must route through copyTextToClipboard() so HTTP/blocked-permission
    # fallback always runs (only copyTextToClipboard itself may invoke navigator.clipboard).
    assert app_js.count("navigator.clipboard.writeText(") == 1
    assert 'document.execCommand("copy")' in app_js
    assert "ta.setSelectionRange(0, value.length)" in app_js
    assert "function renderErrorDetailBox(" in app_js
    assert 'data-code-action": "save-artifact"' in app_js
    assert "refreshConversationArtifacts(convId);" in app_js


def test_web_ui_multistep_agent_context_occupancy_never_sums_prompt_tokens(client):
    import json
    import shutil
    import subprocess

    html = client.get("/").text
    assert 'id="ctx-pop-processed-row"' in html
    assert 'id="ctx-pop-peak-row"' in html

    app_js = client.get("/ui/app.js").text
    assert "function extractMessageContextOccupancy(" in app_js
    assert "function estimateAgentContextTokens(" in app_js

    node = shutil.which("node")
    if not node:
        return

    # Extract and execute the real JS functions in Node to verify exact math on 10x20K steps.
    script = r"""
const fs = require("fs");
const src = fs.readFileSync("backend/src/omnicore/web/app.js", "utf8");
function extractFn(name) {
  const start = src.indexOf(`function ${name}(`);
  if (start < 0) throw new Error("Missing " + name);
  let depth = 0, inBody = false;
  for (let i = start; i < src.length; i++) {
    if (src[i] === "{") { depth++; inBody = true; }
    else if (src[i] === "}") {
      depth--;
      if (inBody && depth === 0) return src.slice(start, i + 1);
    }
  }
  throw new Error("Unclosed " + name);
}
const state = { activeMessages: [] };
function getEffectiveSystemPrompt() { return ""; }
function estimateTokensApprox(t) { return Math.ceil(String(t || "").length / 4); }
eval(extractFn("extractMessageContextOccupancy"));
eval(extractFn("estimateAgentContextTokens"));

// Case 1: Completed 10-step run (10 x 20K cumulative input = 200K, single-turn KV = 20.4K)
const completed = estimateAgentContextTokens(
  { turns: 10, token_estimate: 12000 },
  {
    input_tokens: 200000,
    output_tokens: 4000,
    last_turn_input_tokens: 20000,
    last_turn_output_tokens: 400,
    context_used_tokens: 20400,
    peak_context_used_tokens: 21000,
    agent_steps: 10,
  }
);

// Case 2: Live streaming step 10 (total_input=180K, current turn approx=20.1K + 150 live)
const live = estimateAgentContextTokens({
  turns: 10,
  token_estimate: 15000,
  context: {
    approx_tokens: 20100,
    prompt_tokens: 19800,
    output_tokens: 350,
    used_tokens: 20150,
    peak_used_tokens: 20150,
    total_input_tokens: 180000,
    total_output_tokens: 3200,
  },
  live_turn: { output_tokens: 150, content_preview: "working..." },
});

// Case 3: Legacy persisted multi-step message (no last_turn_input_tokens, input=200K)
const legacy = extractMessageContextOccupancy({
  input_tokens: 200000,
  output_tokens: 4000,
  context_used_tokens: 20400,
  agent_steps: 10,
});

console.log(JSON.stringify({ completed, live, legacy }));
"""
    proc = subprocess.run(  # noqa: S603
        [node, "-e", script], capture_output=True, text=True, check=True
    )
    out = json.loads(proc.stdout)

    # Completed 10-step run: 20K prompt + 400 gen = 20.4K KV occupancy, 200K processed separately.
    assert out["completed"]["promptTokens"] == 20_000
    assert out["completed"]["generatedTokens"] == 400
    assert out["completed"]["totalInputTokens"] == 200_000
    assert out["completed"]["totalOutputTokens"] == 4_000
    assert out["completed"]["peakContextTokens"] == 21_000

    # Live step 10: 20.1K prompt + 150 current gen = 20.25K KV occupancy (NOT 180K + 15K).
    assert out["live"]["promptTokens"] == 20_100
    assert out["live"]["generatedTokens"] == 150
    assert out["live"]["totalInputTokens"] == 180_000
    assert out["live"]["totalOutputTokens"] == 3_350

    # Legacy persisted multi-step message caps occupancy to context_used_tokens (20.4K, NOT 200K).
    assert out["legacy"]["promptTokens"] + out["legacy"]["generatedTokens"] == 20_400
    assert out["legacy"]["totalInputTokens"] == 200_000
