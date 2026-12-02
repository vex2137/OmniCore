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
    assert 'id="app-version" class="brand-version">v1.1.0<' in index.text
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


def test_startup_prints_isolated_clickable_url(config, capsys):
    local_cfg = replace(config, host="127.0.0.1", port=8765)
    with TestClient(create_app(local_cfg), base_url="http://localhost"):
        pass
    out = capsys.readouterr().out
    assert "http://127.0.0.1:8765" in out

