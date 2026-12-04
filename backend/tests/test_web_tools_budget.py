"""Unit tests for token-budgeted web_search and web_fetch agent tools."""

import ipaddress
import json
import threading

import httpx

from omnicore.agents.web import (
    MAX_FETCH_CHARS,
    SEARCH_MAX_CHARS,
    TRUNCATION_NOTICE,
    FetchArgs,
    SearchArgs,
    WebTools,
    budget_fetch_text,
    web_fetch,
    web_search,
)

PUBLIC = ipaddress.ip_address("93.184.216.34")


def test_web_fetch_enforces_6000_char_cap_and_strips_boilerplate():
    nav = "<nav>Home About Contact Login Privacy Terms Cookie Banner</nav>"
    footer = "<footer>Copyright 2026 Example Corp All Rights Reserved</footer>"
    script = "<script>window.__tracking = 'evil_payload_12345';</script>"
    paragraphs = "".join(
        f"<p>Paragraph {i}: " + ("filler content for testing extraction length " * 14) + "</p>"
        for i in range(40)
    )
    html = (
        f"<html><head><title>Long Docs</title>{script}</head>"
        f"<body>{nav}<main><article>{paragraphs}</article></main>{footer}</body></html>"
    )

    tools = WebTools(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, html=html)),
        resolver=lambda host, port: PUBLIC,
    )
    result = web_fetch("https://example.com/docs", tools=tools)
    assert len(result["text"]) <= MAX_FETCH_CHARS
    assert result["truncated"] is True
    assert result["text"].endswith(TRUNCATION_NOTICE)
    assert "evil_payload_12345" not in result["text"]
    assert result["total_chars"] > MAX_FETCH_CHARS


def test_web_fetch_focus_query_ranks_relevant_paragraphs_within_cap():
    filler = [
        f"Section {i}: Generic background narrative discussing unrelated topics "
        "such as gardening, weather, and travel itineraries. "
        + ("padding sentence for length testing. " * 12)
        for i in range(25)
    ]
    target_para = (
        "Strata KV Cache Quantization Guide: On an 8GB VRAM discrete GPU, enable q4_0 "
        "4-bit KV cache quantization with a strict 512MB vram_reserve_mb floor and "
        "D-Flash DF2 speculative decoding for fast 32768-token context iteration."
    )
    full_text = "\n\n".join([*filler[:20], target_para, *filler[20:]])
    assert len(full_text) > 12_000

    chunk, truncated, next_start = budget_fetch_text(
        full_text,
        focus_query="strata q4_0 vram_reserve_mb speculative decoding",
        max_chars=MAX_FETCH_CHARS,
    )
    assert truncated is True
    assert next_start is None
    assert len(chunk) <= MAX_FETCH_CHARS
    assert chunk.endswith(TRUNCATION_NOTICE)
    assert "Strata KV Cache Quantization Guide" in chunk
    assert "512MB vram_reserve_mb floor" in chunk


def test_web_fetch_via_tool_uses_focus_query_end_to_end():
    filler_html = "".join(
        f"<p>Unrelated archive note {i}: " + ("ordinary prose words here " * 25) + "</p>"
        for i in range(20)
    )
    needle_html = (
        "<p>Target specification: OmniCore AFK circuit breaker resets after 5 attempts "
        "or 15000 generated tokens using git reset --hard HEAD.</p>"
    )
    html = (
        "<html><head><title>Spec</title></head>"
        f"<body><article>{filler_html}{needle_html}</article></body></html>"
    )

    tools = WebTools(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, html=html)),
        resolver=lambda host, port: PUBLIC,
    )
    res = tools.fetch(
        FetchArgs(
            url="https://example.com/spec",
            focus_query="AFK circuit breaker 15000 tokens git reset",
        ),
        threading.Event(),
    )
    assert len(res["text"]) <= MAX_FETCH_CHARS
    assert res["truncated"] is True
    assert "15000 generated tokens" in res["text"]
    assert "[truncated — pass narrower focus_query]" in res["text"]


def test_web_search_prefers_searxng_and_falls_back_to_ddgs_with_token_budget():
    searx_payload = {
        "results": [
            {
                "title": f"Result {i} about Python async streaming",
                "url": f"https://example.com/article-{i}",
                "content": (
                    f"Sentence one for result {i}. Sentence two explains details clearly. "
                    + "Extra verbose third sentence that should be trimmed out to save tokens. " * 5
                ),
            }
            for i in range(8)
        ]
    }
    searx_tools = WebTools(
        searxng_url="http://localhost:8888/search",
        searxng_transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json=searx_payload)
        ),
        ddgs_search=lambda q, n: (_ for _ in ()).throw(AssertionError("ddgs should not run")),
    )
    searx_res = web_search("python async streaming", max_results=5, tools=searx_tools)
    assert searx_res["source"] == "searxng"
    assert 1 <= len(searx_res["results"]) <= 5
    serialized_searx = json.dumps(searx_res["results"], ensure_ascii=False)
    assert len(serialized_searx) <= SEARCH_MAX_CHARS + 120

    # Now simulate SearXNG unreachable -> clean fallback to ddgs.
    def fail_searx(req):
        raise httpx.ConnectError("connection refused", request=req)

    ddgs_items = [
        {
            "title": f"DDG Hit {i}",
            "href": f"https://docs.example.org/hit-{i}",
            "body": f"Concise answer {i}. Second sentence here. Third bloated sentence.",
        }
        for i in range(6)
    ]
    fallback_tools = WebTools(
        searxng_url="http://localhost:8888/search",
        searxng_transport=httpx.MockTransport(fail_searx),
        ddgs_search=lambda q, n: ddgs_items[:n],
    )
    ddgs_res = fallback_tools.search(SearchArgs(query="omnicore", max_results=5), threading.Event())
    assert ddgs_res["source"] == "ddgs"
    assert 1 <= len(ddgs_res["results"]) <= 5
    assert ddgs_res["results"][0]["url"] == "https://docs.example.org/hit-0"
    assert len(json.dumps(ddgs_res["results"], ensure_ascii=False)) <= SEARCH_MAX_CHARS + 120
