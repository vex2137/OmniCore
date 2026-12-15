"""Opt-in, read-only web tools: public HTTP(S) only, pinned DNS, bounded responses."""

import codecs
import ipaddress
import json
import logging
import re
import socket
import threading
import time
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

import httpx
from pydantic import Field

from omnicore.schemas import WireModel
from omnicore.text.types import TextError

logger = logging.getLogger(__name__)

MAX_BYTES = 2_000_000
CHUNK = 3500
MAX_FETCH_CHARS = 6000
SEARCH_MAX_CHARS = 2400
TRUNCATION_NOTICE = "\n[truncated — pass narrower focus_query]"
SEARCH_URL = "https://html.duckduckgo.com/html/"
TEXT_TYPES = ("text/html", "text/plain", "application/xhtml+xml", "application/json", "text/xml")
USER_AGENT = "OmniCore-agent/1.0 (+https://github.com/vex2137/OmniCore; user-initiated)"


class FetchArgs(WireModel):
    url: str = Field(min_length=8, max_length=2048)
    start: int = Field(default=0, ge=0, le=MAX_BYTES)
    max_chars: int | None = Field(default=None, ge=100, le=20000)
    focus_query: str | None = Field(default=None, max_length=512)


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
    SKIP = {
        "script",
        "style",
        "noscript",
        "svg",
        "template",
        "iframe",
        "head",
        "nav",
        "footer",
        "aside",
    }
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


def _trim_snippet(text: str, max_chars: int = 240) -> str:
    cleaned = _clean(text)
    if not cleaned:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    compact = " ".join(sentences[:2]).strip()
    if len(compact) <= max_chars:
        return compact
    return compact[: max(0, max_chars - 1)].rstrip() + "…"


def _budget_search_results(
    entries: list[dict[str, str]],
    *,
    max_results: int = 5,
    max_chars: int = SEARCH_MAX_CHARS,
) -> list[dict[str, str]]:
    kept: list[dict[str, str]] = []
    for entry in entries[:max_results]:
        candidate = [*kept, entry]
        if len(json.dumps(candidate, ensure_ascii=False)) <= max_chars:
            kept.append(entry)
            continue
        if not kept:
            trimmed = {
                "url": entry["url"],
                "title": entry["title"][:120],
                "snippet": entry["snippet"][:120],
            }
            kept.append(trimmed)
        break
    return kept


def budget_fetch_text(
    text: str,
    *,
    focus_query: str | None = None,
    max_chars: int = MAX_FETCH_CHARS,
    start: int = 0,
) -> tuple[str, bool, int | None]:
    """Slice or relevance-rank fetched text within ``max_chars``, appending a truncation notice."""
    notice = TRUNCATION_NOTICE
    query = (focus_query or "").strip()
    if query:
        if len(text) <= max_chars:
            return text, False, None
        tokens = [t for t in re.findall(r"[a-z0-9_]+", query.casefold()) if len(t) >= 2]
        if not tokens:
            tokens = re.findall(r"[a-z0-9_]+", query.casefold())
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        if len(paragraphs) <= 1 and "\n" in text:
            paragraphs = [p.strip() for p in text.splitlines() if p.strip()]
        scored: list[tuple[int, int, int, str]] = []
        for idx, para in enumerate(paragraphs):
            lower = para.casefold()
            unique_hits = sum(1 for tok in set(tokens) if tok in lower)
            total_hits = sum(lower.count(tok) for tok in tokens)
            scored.append((unique_hits, total_hits, -idx, para))
        scored.sort(reverse=True)

        available = max(0, max_chars - len(notice))
        selected: list[str] = []
        used = 0
        for _, _, _, para in scored:
            sep = 2 if selected else 0
            if used + sep + len(para) <= available:
                selected.append(para)
                used += sep + len(para)
            elif not selected and available > 0:
                selected.append(para[:available].rstrip())
                used = len(selected[0])
                break
        body = "\n\n".join(selected).rstrip()
        if len(body) > available:
            body = body[:available].rstrip()
        return body + notice, True, None

    window = text[start:]
    if len(window) <= max_chars:
        return window, False, None
    available = max(0, max_chars - len(notice))
    chunk = window[:available].rstrip() + notice
    return chunk, True, start + available


class WebTools:
    def __init__(
        self,
        transport=None,
        resolver=public_address,
        *,
        searxng_url: str | None = None,
        searxng_transport=None,
        ddgs_search=None,
    ):
        self.transport, self.resolver = transport, resolver
        self.searxng_url = searxng_url
        self.searxng_transport = searxng_transport
        self.ddgs_search = ddgs_search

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
        focus_query = getattr(args, "focus_query", None)
        start = getattr(args, "start", 0) or 0
        if focus_query and str(focus_query).strip():
            limit = (
                args.max_chars if getattr(args, "max_chars", None) is not None else MAX_FETCH_CHARS
            )
            chunk, truncated, next_start = budget_fetch_text(
                text, focus_query=str(focus_query), max_chars=limit, start=start
            )
            return {
                "url": url,
                "title": title,
                "text": chunk,
                "start": start,
                "next_start": next_start,
                "total_chars": len(text),
                "truncated": truncated,
            }
        limit = args.max_chars if getattr(args, "max_chars", None) is not None else CHUNK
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

    def _search_searxng(self, query: str, max_results: int) -> list[dict[str, str]]:
        assert self.searxng_url is not None
        with httpx.Client(
            timeout=10,
            follow_redirects=False,
            trust_env=False,
            transport=self.searxng_transport,
        ) as client:
            response = client.get(
                self.searxng_url,
                params={"q": query, "format": "json"},
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
            response.raise_for_status()
            payload = response.json()
        raw_results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(raw_results, list):
            return []
        entries: list[dict[str, str]] = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            href = str(item.get("url") or "").strip()
            if urlsplit(href).scheme not in {"http", "https"}:
                continue
            entries.append(
                {
                    "url": href,
                    "title": _clean(str(item.get("title") or ""))[:200],
                    "snippet": _trim_snippet(str(item.get("content") or item.get("snippet") or "")),
                }
            )
        return _budget_search_results(entries, max_results=max_results)

    def _search_ddgs(self, query: str, max_results: int) -> list[dict[str, str]]:
        assert self.ddgs_search is not None
        raw_results = self.ddgs_search(query, max_results) or []
        entries: list[dict[str, str]] = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            href = str(item.get("href") or item.get("url") or "").strip()
            if urlsplit(href).scheme not in {"http", "https"}:
                continue
            entries.append(
                {
                    "url": href,
                    "title": _clean(str(item.get("title") or ""))[:200],
                    "snippet": _trim_snippet(str(item.get("body") or item.get("snippet") or "")),
                }
            )
        return _budget_search_results(entries, max_results=max_results)

    def _search_public_json_fallback(
        self, query: str, max_results: int, cancelled
    ) -> tuple[str, list[dict[str, str]]]:
        """Fallback to documented public JSON search APIs (Wikipedia + DDG IA + HN Algolia).

        Never attempts to solve or bypass anti-bot interstitials; uses open read-only JSON APIs
        through ``self._get`` (preserving SSRF/DNS pinning and bounded responses).
        """
        entries: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        sources_used: list[str] = []

        def _add(url: str, title: str, snippet: str) -> None:
            href = (url or "").strip()
            if not href or href in seen_urls or urlsplit(href).scheme not in {"http", "https"}:
                return
            seen_urls.add(href)
            entries.append(
                {
                    "url": href,
                    "title": _clean(title)[:200] or href,
                    "snippet": _trim_snippet(_clean(snippet)),
                }
            )

        # 1. DuckDuckGo Instant Answer JSON API
        try:
            _, _, body = self._get(
                "https://api.duckduckgo.com/",
                cancelled,
                params={"q": query, "format": "json", "no_html": "1", "skip_disambig": "1"},
            )
            payload = json.loads(body)
            if isinstance(payload, dict):
                abstract = str(payload.get("AbstractText") or payload.get("Abstract") or "").strip()
                abs_url = str(payload.get("AbstractURL") or "").strip()
                heading = str(payload.get("Heading") or query).strip()
                if abstract and abs_url:
                    _add(abs_url, heading, abstract)
                    sources_used.append("ddg-instant")
                for topic in payload.get("RelatedTopics") or []:
                    if len(entries) >= max_results:
                        break
                    if isinstance(topic, dict) and topic.get("FirstURL") and topic.get("Text"):
                        _add(str(topic["FirstURL"]), str(topic["Text"])[:120], str(topic["Text"]))
        except (httpx.HTTPError, TextError, ValueError):
            pass

        # 2. Wikipedia MediaWiki Search API (Polish + English when Polish text detected)
        has_pl = bool(re.search(r"[ąćęłńóśźżĄĆĘŁŃÓŚŹŻ]", query))
        wiki_langs = ("pl", "en") if has_pl else ("en",)
        for lang in wiki_langs:
            if len(entries) >= max_results:
                break
            try:
                _, _, body = self._get(
                    f"https://{lang}.wikipedia.org/w/api.php",
                    cancelled,
                    params={
                        "action": "query",
                        "list": "search",
                        "srsearch": query,
                        "srlimit": str(max_results),
                        "format": "json",
                        "utf8": "1",
                    },
                )
                payload = json.loads(body)
                hits = (
                    payload.get("query", {}).get("search", []) if isinstance(payload, dict) else []
                )
                added_wiki = False
                for hit in hits:
                    if not isinstance(hit, dict) or not hit.get("title"):
                        continue
                    title = str(hit["title"])
                    url = f"https://{lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"
                    _add(url, title, str(hit.get("snippet") or ""))
                    added_wiki = True
                if added_wiki:
                    sources_used.append(f"wikipedia-{lang}")
            except (httpx.HTTPError, TextError, ValueError):
                pass

        # 3. Hacker News Algolia Search API (useful for recent software/AI/hardware queries)
        if len(entries) < max_results:
            try:
                _, _, body = self._get(
                    "https://hn.algolia.com/api/v1/search",
                    cancelled,
                    params={"query": query, "hitsPerPage": str(max_results)},
                )
                payload = json.loads(body)
                hits = payload.get("hits", []) if isinstance(payload, dict) else []
                added_hn = False
                for hit in hits:
                    if not isinstance(hit, dict):
                        continue
                    title = str(hit.get("title") or hit.get("story_title") or "").strip()
                    url = str(
                        hit.get("url")
                        or hit.get("story_url")
                        or (
                            f"https://news.ycombinator.com/item?id={hit['objectID']}"
                            if hit.get("objectID")
                            else ""
                        )
                    ).strip()
                    snippet = str(
                        hit.get("story_text")
                        or hit.get("comment_text")
                        or f"Hacker News ({hit.get('points', 0)} pts)"
                    )
                    if title and url:
                        _add(url, title, snippet)
                        added_hn = True
                if added_hn:
                    sources_used.append("hn-algolia")
            except (httpx.HTTPError, TextError, ValueError):
                pass

        budgeted = _budget_search_results(entries, max_results=max_results)
        return "+".join(dict.fromkeys(sources_used)) or "public-api", budgeted

    def search(self, args, cancelled):
        max_results = max(1, min(getattr(args, "max_results", 5) or 5, 10))
        if self.searxng_url:
            try:
                results = self._search_searxng(args.query, max_results)
                if results:
                    return {"query": args.query, "source": "searxng", "results": results}
            except (httpx.HTTPError, ValueError) as exc:
                logger.debug("SearXNG search failed; trying fallback: %s", exc)
        if self.ddgs_search is not None:
            results = self._search_ddgs(args.query, max_results)
            return {"query": args.query, "source": "ddgs", "results": results}
        ddg_error: TextError | None = None
        body = ""
        try:
            _, _, body = self._get(SEARCH_URL + "?q=" + quote(args.query), cancelled)
        except httpx.HTTPError:
            ddg_error = TextError("agent_web_unreachable", 502)
        except TextError as exc:
            ddg_error = exc
        results = []
        if body:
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
        if results:
            return {"query": args.query, "results": results}
        # In production (unmocked transport), fall back to open public JSON search APIs.
        if self.transport is None:
            source, fallback_results = self._search_public_json_fallback(
                args.query, max_results, cancelled
            )
            if fallback_results:
                return {"query": args.query, "source": source, "results": fallback_results}
        if ddg_error is not None:
            raise ddg_error
        if not results and "result__a" not in body:
            # Includes anti-bot interstitials: report, never attempt to bypass them.
            raise TextError("agent_web_search_unavailable", 502)
        return {"query": args.query, "results": results}


def web_fetch(
    url: str,
    *,
    start: int = 0,
    max_chars: int = MAX_FETCH_CHARS,
    focus_query: str | None = None,
    tools: WebTools | None = None,
    cancelled: threading.Event | None = None,
) -> dict:
    """Fetch a public web page and enforce the token-budgeted character cap."""
    active_tools = tools or WebTools()
    cancel = cancelled or threading.Event()
    try:
        resolved_url, kind, body = active_tools._get(url, cancel)
    except httpx.HTTPError:
        raise TextError("agent_web_unreachable", 502) from None
    title, text = html_text(body) if "html" in kind or not kind else ("", body.strip())
    chunk, truncated, next_start = budget_fetch_text(
        text, focus_query=focus_query, max_chars=max_chars, start=start
    )
    return {
        "url": resolved_url,
        "title": title,
        "text": chunk,
        "start": start,
        "next_start": next_start,
        "total_chars": len(text),
        "truncated": truncated,
    }


def web_search(
    query: str,
    *,
    max_results: int = 5,
    tools: WebTools | None = None,
    cancelled: threading.Event | None = None,
) -> dict:
    """Search the web via configured SearXNG/DDG tools within the token budget."""
    active_tools = tools or WebTools()
    cancel = cancelled or threading.Event()
    return active_tools.search(SearchArgs(query=query, max_results=max_results), cancel)
