"""Opt-in, read-only web tools: public HTTP(S) only, pinned DNS, bounded responses."""

import codecs
import ipaddress
import re
import socket
import time
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

import httpx
from pydantic import Field

from omnicore.schemas import WireModel
from omnicore.text.types import TextError

MAX_BYTES = 2_000_000
CHUNK = 3500
SEARCH_URL = "https://html.duckduckgo.com/html/"
TEXT_TYPES = ("text/html", "text/plain", "application/xhtml+xml", "application/json", "text/xml")
USER_AGENT = "OmniCore-agent/1.0 (+https://github.com/vex2137/OmniCore; user-initiated)"


class FetchArgs(WireModel):
    url: str = Field(min_length=8, max_length=2048)
    start: int = Field(default=0, ge=0, le=MAX_BYTES)
    max_chars: int | None = Field(default=None, ge=100, le=20000)


class FetchUrlArgs(WireModel):
    url: str = Field(min_length=8, max_length=2048)
    max_chars: int = Field(default=12000, ge=100, le=20000)
    start: int = Field(default=0, ge=0, le=MAX_BYTES)


class SearchArgs(WireModel):
    query: str = Field(min_length=1, max_length=256)
    max_results: int = Field(default=5, ge=1, le=10)


def public_address(host, port):
    """Resolve once and refuse loopback, private, link-local and reserved targets."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise TextError("agent_web_unreachable", 502) from None
    addresses = []
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if address.version == 6 and address.ipv4_mapped:
            address = address.ipv4_mapped
        if not address.is_global or address.is_multicast:
            raise TextError("agent_web_blocked", 403)
        addresses.append(address)
    if not addresses:
        raise TextError("agent_web_unreachable", 502)
    return addresses[0]


def validate_url(url):
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise TextError("agent_web_blocked", 403)
    if parts.username or parts.password:
        raise TextError("agent_web_blocked", 403)
    if parts.port not in {None, 80, 443, 8080, 8443}:
        raise TextError("agent_web_blocked", 403)
    return parts


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "head", "nav"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "pre"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.title, self.depth, self.in_title = [], "", 0, False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        elif tag in self.SKIP:
            self.depth += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag in self.SKIP and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.depth:
            self.parts.append(data)


def html_text(body):
    parser = _Text()
    parser.feed(body)
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(parser.parts))
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return " ".join(parser.title.split())[:300], text


def _clean(value):
    return " ".join(unescape(re.sub(r"<[^>]+>", "", value)).split())


class WebTools:
    def __init__(self, transport=None, resolver=public_address):
        self.transport, self.resolver = transport, resolver

    def _get(self, url, cancelled, params=None):
        """GET with each redirect hop re-validated and connected to the checked address."""
        started = time.monotonic()
        for _ in range(4):
            parts = validate_url(url)
            port = parts.port or (443 if parts.scheme == "https" else 80)
            address = self.resolver(parts.hostname, port)
            host = f"[{address}]" if address.version == 6 else str(address)
            netloc = host if parts.port is None else f"{host}:{parts.port}"
            target = parts._replace(netloc=netloc).geturl()
            # trust_env=False: no proxy could re-resolve the host behind the pinned address.
            with httpx.Client(
                timeout=10, follow_redirects=False, trust_env=False, transport=self.transport
            ) as client:
                request = client.build_request(
                    "GET",
                    target,
                    params=params,
                    headers={"Host": parts.netloc.rsplit("@", 1)[-1], "User-Agent": USER_AGENT},
                    extensions={"sni_hostname": parts.hostname},
                )
                response = client.send(request, stream=True)
                try:
                    if response.is_redirect:
                        location = response.headers.get("location", "")
                        url, params = urljoin(url, location), None
                        continue
                    if response.status_code in {403, 429}:
                        raise TextError("agent_web_refused", 502)
                    if response.status_code >= 400:
                        raise TextError("agent_web_http_error", 502)
                    kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if kind and kind not in TEXT_TYPES:
                        raise TextError("agent_web_unsupported_content", 415)
                    body = bytearray()
                    for block in response.iter_bytes():
                        if cancelled.is_set():
                            raise TextError("agent_cancelled", 409)
                        body.extend(block)
                        if len(body) > MAX_BYTES or time.monotonic() - started > 15:
                            raise TextError("agent_result_limit", 422)
                    encoding = response.charset_encoding or "utf-8"
                    try:
                        codecs.lookup(encoding)
                    except LookupError:
                        encoding = "utf-8"
                    return url, kind, bytes(body).decode(encoding, errors="replace")
                finally:
                    response.close()
        raise TextError("agent_web_redirect_limit", 502)

    def fetch(self, args, cancelled):
        try:
            url, kind, body = self._get(args.url, cancelled)
        except httpx.HTTPError:
            raise TextError("agent_web_unreachable", 502) from None
        title, text = html_text(body) if "html" in kind or not kind else ("", body.strip())
        limit = args.max_chars if getattr(args, "max_chars", None) is not None else CHUNK
        start = getattr(args, "start", 0) or 0
        chunk = text[start : start + limit]
        following = start + limit
        return {
            "url": url,
            "title": title,
            "text": chunk,
            "start": start,
            "next_start": following if following < len(text) else None,
            "total_chars": len(text),
            "truncated": following < len(text),
        }

    def search(self, args, cancelled):
        try:
            _, _, body = self._get(SEARCH_URL + "?q=" + quote(args.query), cancelled)
        except httpx.HTTPError:
            raise TextError("agent_web_unreachable", 502) from None
        results = []
        max_results = max(1, min(getattr(args, "max_results", 5) or 5, 10))
        anchor_re = re.compile(r"<a\b([^>]*\bresult__a\b[^>]*)>(.*?)</a>", re.S | re.I)
        href_re = re.compile(r'href=["\']([^"\']+)["\']', re.I)
        snippet_re = re.compile(
            r'<(?:a|div|span)\b[^>]*class=["\'][^"\']*\bresult__snippet\b[^"\']*["\'][^>]*>(.*?)</(?:a|div|span)>',
            re.S | re.I,
        )
        matches = list(anchor_re.finditer(body))
        for idx, match in enumerate(matches):
            attrs, title = match.group(1), match.group(2)
            href_match = href_re.search(attrs)
            if not href_match:
                continue
            href = unescape(href_match.group(1))
            if "duckduckgo.com/l/" in href:
                href = unquote(parse_qs(urlsplit(href).query).get("uddg", [""])[0])
            if urlsplit(href).scheme not in {"http", "https"}:
                continue
            segment_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
            snippet_match = snippet_re.search(body[match.end() : segment_end])
            snippet = snippet_match.group(1) if snippet_match else ""
            results.append(
                {"url": href, "title": _clean(title)[:200], "snippet": _clean(snippet)[:300]}
            )
            if len(results) >= max_results:
                break
        if not results and "result__a" not in body:
            # Includes anti-bot interstitials: report, never attempt to bypass them.
            raise TextError("agent_web_search_unavailable", 502)
        return {"query": args.query, "results": results}
