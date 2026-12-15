"""ASGI boundary: authenticate before parsing, bound incoming bodies, check origins."""

import ipaddress
import re
import secrets
import socket
from contextlib import suppress
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from omnicore.config import RuntimeConfig, is_loopback
from omnicore.localization import message


def error_response(
    code: str,
    status: int,
    language: str | None = None,
    detail: str | None = None,
) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    payload: dict[str, str] = {"code": code, "message": message(code, language)}
    if detail:
        payload["detail"] = detail
    return JSONResponse(
        {"error": payload},
        status_code=status,
        headers=headers,
    )


_ARTIFACT_WRITE_PATH_RE = re.compile(r"^/api/v1/conversations/[^/]+/artifacts(?:/[^/]+)?$")
_ARTIFACT_MAX_BODY_BYTES = 2 * 1024 * 1024
_MULTIMODAL_MAX_BODY_BYTES = 16 * 1024 * 1024


def is_blocked_external_ip(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_private_network: bool,
) -> bool:
    """Return True if an IP target is forbidden for outbound external media HTTP requests."""
    if address.version == 6 and address.ipv4_mapped:
        address = address.ipv4_mapped
    if address.is_loopback:
        return False
    if address.is_link_local or address.is_multicast or address.is_unspecified:
        return True
    if address.is_reserved:
        return True
    if address.is_private and not allow_private_network:
        return True
    return False


def validate_external_http_url(
    raw_url: str,
    *,
    allow_private_network: bool = False,
    resolve_dns: bool = False,
) -> tuple[str | None, str | None, int]:
    """Validate an external HTTP(S) endpoint URL against SSRF targets.

    Returns ``(cleaned_url, None, 200)`` on success or ``(None, error_kind, status)``
    where ``error_kind`` is ``"invalid"`` (422), ``"blocked"`` (403), or ``"dns"`` (502).
    """
    cleaned = raw_url.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        return None, "invalid", 422

    host = parsed.hostname.strip().lower()
    if host in {"metadata.google.internal", "metadata.goog"}:
        return None, "blocked", 403

    ip_literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    with suppress(ValueError):
        ip_literal = ipaddress.ip_address(host)

    if ip_literal is not None:
        if is_blocked_external_ip(ip_literal, allow_private_network=allow_private_network):
            return None, "blocked", 403
    elif resolve_dns and host != "localhost":
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError):
            return None, "dns", 502
        if not infos:
            return None, "dns", 502
        for info in infos:
            addr = ipaddress.ip_address(info[4][0])
            if is_blocked_external_ip(addr, allow_private_network=allow_private_network):
                return None, "blocked", 403

    return cleaned, None, 200


class SecurityBoundary:
    def __init__(self, app: ASGIApp, config: RuntimeConfig):
        self.app = app
        self.config = config
        self.origins = set(config.allowed_origins)
        self.hosts = {host.lower() for host in config.allowed_hosts}
        if config.host not in {"0.0.0.0", "::"}:  # noqa: S104 — comparison, not a binding.
            self.hosts.add(config.host.lower())
        if is_loopback(config.host):
            loopback_hosts = {config.host.lower()} | {
                h for h in ("127.0.0.1", "localhost", "::1") if h in self.hosts
            }
            for lh in loopback_hosts:
                formatted = f"[{lh}]" if ":" in lh else lh
                self.origins.add(f"http://{formatted}:{config.port}")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        websocket = scope["type"] == "websocket"
        preflight = (
            not websocket
            and scope["method"] == "OPTIONS"
            and "access-control-request-method" in headers
        )
        path = scope.get("path", "")
        static_ui_shell = (
            not websocket
            and scope.get("method") in {"GET", "HEAD"}
            and (path in {"/", "/index.html", "/favicon.ico"} or path.startswith("/ui/"))
        )
        authorization = headers.get("authorization", "")
        scheme, _, credentials = authorization.partition(" ")
        token = credentials if scheme.lower() == "bearer" else ""
        if websocket and not token:
            protocols = scope.get("subprotocols", [])
            token = next((item[7:] for item in protocols if item.startswith("bearer.")), "")
        code, status = None, 0
        try:
            host = urlsplit("//" + headers.get("host", "")).hostname
        except ValueError:
            host = None
        if host not in self.hosts:
            code, status = "forbidden_host", 403
        if self.config.api_token and not preflight and not static_ui_shell:
            if not secrets.compare_digest(token.encode(), self.config.api_token.encode()):
                code, status = "unauthorized", 401
        if code is None and "origin" in headers and headers["origin"] not in self.origins:
            code, status = "forbidden_origin", 403
        if code:
            if websocket:
                await send({"type": "websocket.close", "code": 4401 if status == 401 else 4403})
            else:
                await error_response(code, status, headers.get("accept-language"))(
                    scope, receive, send
                )
            return
        if websocket:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        is_multimodal_upload = (
            path == "/api/v1/attachments/extract"
            or path == "/api/v1/text/conversations/import"
            or (path.startswith("/api/v1/text/conversations/") and path.endswith("/generations"))
            or (path.startswith("/api/v1/agents/conversations/") and path.endswith("/runs"))
        )
        is_artifact_write = bool(_ARTIFACT_WRITE_PATH_RE.match(path))
        if is_multimodal_upload:
            max_bytes = max(self.config.max_body_bytes, _MULTIMODAL_MAX_BODY_BYTES)
        elif is_artifact_write:
            max_bytes = max(self.config.max_body_bytes, _ARTIFACT_MAX_BODY_BYTES)
        else:
            max_bytes = self.config.max_body_bytes
        body = bytearray()
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return
            chunk = event.get("body", b"")
            if len(body) + len(chunk) > max_bytes:
                await error_response("request_too_large", 413, headers.get("accept-language"))(
                    scope, receive, send
                )
                return
            body.extend(chunk)
            if not event.get("more_body", False):
                break
        consumed = False

        async def bounded_receive():
            nonlocal consumed
            if not consumed:
                consumed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, bounded_receive, send)
