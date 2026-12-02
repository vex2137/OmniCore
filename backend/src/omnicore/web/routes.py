"""FastAPI static shell routes for the built-in responsive Desktop & Mobile Web UI."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, Response

WEB_DIR = Path(__file__).resolve().parent

_ALLOWED_ASSETS = {
    "styles.css": "text/css; charset=utf-8",
    "api.js": "application/javascript; charset=utf-8",
    "i18n.js": "application/javascript; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
}


_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#3b82f6"/>'
    '<text x="50%" y="54%" dominant-baseline="middle" text-anchor="middle" '
    'fill="#ffffff" font-family="system-ui,sans-serif" font-weight="700" font-size="26">OC</text>'
    "</svg>"
)


_NO_CACHE_HEADERS = {"Cache-Control": "no-cache, must-revalidate"}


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
    def favicon():
        return Response(
            content=_FAVICON_SVG,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=3600"},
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
