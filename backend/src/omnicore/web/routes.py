"""FastAPI static shell routes for the built-in responsive Desktop & Mobile Web UI."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, Response

WEB_DIR = Path(__file__).resolve().parent
ICON_SVG_PATH = WEB_DIR.parent / "desktop" / "icon.svg"

_ALLOWED_ASSETS = {
    "styles.css": "text/css; charset=utf-8",
    "api.js": "application/javascript; charset=utf-8",
    "i18n.js": "application/javascript; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
}

_NO_CACHE_HEADERS = {"Cache-Control": "no-cache, must-revalidate"}
_ICON_CACHE_HEADERS = {"Cache-Control": "public, max-age=3600"}


def web_routes() -> APIRouter:
    router = APIRouter(include_in_schema=False)

    @router.get("/")
    @router.get("/index.html")
    def index():
        return FileResponse(
            WEB_DIR / "index.html",
            media_type="text/html; charset=utf-8",
            headers=_NO_CACHE_HEADERS,
        )

    @router.get("/favicon.ico")
    @router.get("/ui/icon.svg")
    def favicon():
        return FileResponse(
            ICON_SVG_PATH,
            media_type="image/svg+xml",
            headers=_ICON_CACHE_HEADERS,
        )

    @router.get("/ui/{asset_name}")
    def asset(asset_name: str):
        media_type = _ALLOWED_ASSETS.get(asset_name)
        if not media_type:
            return Response(status_code=404)
        return FileResponse(
            WEB_DIR / asset_name,
            media_type=media_type,
            headers=_NO_CACHE_HEADERS,
        )

    return router
