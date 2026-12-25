"""Self-contained unit, integration, and live E2E test suite for X-Intel (zero hardcoded machine paths)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from fastapi.testclient import TestClient

from x_intel.api_server import create_app
from x_intel.client_installer import generate_client_snippet
from x_intel.graphql_client import (
    TxIdDaemon,
    XGraphQLClient,
    extract_cursors,
    parse_syndication_timeline_html,
)
from x_intel.models import SearchSpec, TweetMetrics, TweetRecord
from x_intel.query_builder import (
    build_web_search_query,
    build_x_api_v2_query,
    parse_list_id,
    parse_tweet_ref,
    parse_username,
)
from x_intel.service import IntelService
from x_intel.storage import IntelStorage


def test_query_builder_and_client_installer() -> None:
    assert parse_tweet_ref("https://x.com/OpenAI/status/20?s=46") == ("OpenAI", "20")
    assert parse_tweet_ref("123456789") == (None, "123456789")
    assert parse_username("https://x.com/karpathy/") == "karpathy"
    assert parse_list_id("https://x.com/i/lists/1234567890123") == "1234567890123"

    spec = SearchSpec(query="AI agent", from_users=["OpenAI", "karpathy"], min_likes=100, lang="en")
    assert "min_faves:100" in build_web_search_query(spec)
    assert "min_faves" not in build_x_api_v2_query(spec)

    all_cfgs = generate_client_snippet("all")
    assert "vscode_copilot (.vscode/mcp.json)" in all_cfgs
    vs_cfg = generate_client_snippet("vscode")
    assert "x-intel" in vs_cfg["servers"]
    print("[PASS] query_builder_and_client_installer")


def test_storage_fts5_and_cjk() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = IntelStorage(Path(tmp) / "test.db")
        t1 = TweetRecord(
            tweet_id="1001",
            url="https://x.com/alice/status/1001",
            text="Building autonomous AI agents with Model Context Protocol",
            author_username="alice",
            metrics=TweetMetrics(likes=120),
            source_provider="test",
        )
        t2 = TweetRecord(
            tweet_id="1002",
            url="https://x.com/bob/status/1002",
            text="深度拆解多智能体工作流与自包含原生 GraphQL 极速引擎",
            author_username="bob",
            metrics=TweetMetrics(likes=55),
            source_provider="test",
        )
        assert store.upsert_tweets([t1, t2], extra_tags=["research"]) == (2, 0)
        assert len(store.search_local(query="autonomous protocol", sort="relevance")) == 1
        assert len(store.search_local(query="自包含原生")) == 1
        print("[PASS] storage_fts5_and_cjk")


def test_cookie_pool_failover_logic() -> None:
    client = XGraphQLClient(
        cookie_pool=[
            {"label": "a1", "auth_token": "tok_1", "ct0": "c1"},
            {"label": "a2", "auth_token": "tok_2", "ct0": "c2"},
        ]
    )
    assert client.is_authenticated and client.pool_size == 2
    first = client._pick_account()
    second = client._pick_account()
    assert first and second and first["auth_token"] != second["auth_token"]
    # Simulate 429 cooldown on tok_1 -> subsequent picks must select tok_2
    client._cooldown_until["tok_1"] = time.time() + 600
    for _ in range(4):
        picked = client._pick_account()
        assert picked and picked["auth_token"] == "tok_2"
    print("[PASS] cookie_pool_failover_logic")


def test_guest_429_rotation_and_syndication_parser() -> None:
    import httpx

    # 1. Verify snake_case `cursor_type` extraction (used by guest `UserHighlightsTweets`)
    cursors = extract_cursors(
        {
            "data": {
                "instructions": [
                    {
                        "__typename": "TimelineAddEntries",
                        "entries": [
                            {"entryId": "cursor-top-1", "content": {"cursor_type": "Top", "value": "TOP_CUR"}},
                            {"entryId": "cursor-bottom-1", "content": {"cursor_type": "Bottom", "value": "BOT_CUR"}},
                        ],
                    }
                ]
            }
        }
    )
    assert cursors.get("Bottom") == "BOT_CUR" and cursors.get("Top") == "TOP_CUR"

    # 2. Verify syndication `__NEXT_DATA__` HTML parser
    sample_html = (
        '<html><body><script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(
            {
                "props": {
                    "pageProps": {
                        "timeline": {
                            "entries": [
                                {
                                    "type": "tweet",
                                    "content": {
                                        "tweet": {
                                            "id_str": "20",
                                            "created_at": "Tue Mar 21 20:50:14 +0000 2006",
                                            "full_text": "just setting up my twttr",
                                            "favorite_count": 295000,
                                            "retweet_count": 115000,
                                            "reply_count": 18000,
                                            "quote_count": 9000,
                                            "lang": "en",
                                            "user": {
                                                "id_str": "12",
                                                "screen_name": "jack",
                                                "name": "jack",
                                                "followers_count": 6500000,
                                                "is_blue_verified": True,
                                            },
                                        }
                                    },
                                }
                            ]
                        }
                    }
                }
            }
        )
        + "</script></body></html>"
    )
    parsed_synd = parse_syndication_timeline_html(sample_html)
    assert len(parsed_synd) == 1
    assert parsed_synd[0]["tweet_id"] == "20"
    assert parsed_synd[0]["author_username"] == "jack"
    assert parsed_synd[0]["metrics"]["likes"] == 295000

    # 3. Verify zero-sleep guest_token rotation when a guest GraphQL call hits HTTP 429
    calls: list[tuple[str, str]] = []
    token_seq = iter(["gt_initial", "gt_rotated"])

    def _handler(request: httpx.Request) -> httpx.Response:
        if "guest/activate.json" in str(request.url):
            return httpx.Response(200, json={"guest_token": next(token_seq)})
        gt = request.headers.get("x-guest-token", "")
        calls.append((str(request.url.path), gt))
        if gt == "gt_initial":
            return httpx.Response(429, text="Rate limit exceeded")
        return httpx.Response(200, json={"data": {"ok_with": gt}})

    async def _run_mock() -> None:
        with tempfile.TemporaryDirectory() as tmp:
            c = XGraphQLClient(proxy="none", cache_dir=Path(tmp))
            c._http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
            try:
                t0 = time.perf_counter()
                res = await c.call("TweetResultByRestId", {"restId": "20", "withFocalTweet": True})
                elapsed = time.perf_counter() - t0
                assert res["data"]["ok_with"] == "gt_rotated"
                assert len(calls) == 2 and calls[0][1] == "gt_initial" and calls[1][1] == "gt_rotated"
                assert elapsed < 0.8  # Zero backoff sleep on guest 429 rotation
            finally:
                await c.close()

    asyncio.run(_run_mock())
    print("[PASS] guest_429_rotation_and_syndication_parser")


def test_fastapi_and_streamable_http_mcp() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(data_dir=tmp)
        with TestClient(app) as client:
            assert client.get("/health").status_code == 200
            assert len(client.get("/api/status").json()["providers"]) == 6

            # Test MCP Streamable HTTP (/mcp)
            init_r = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            )
            assert init_r.status_code == 200
            assert init_r.json()["result"]["serverInfo"]["name"] == "x-intel"

            notif_r = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
            assert notif_r.status_code == 202

            tools_r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            assert len(tools_r.json()["result"]["tools"]) == 24
            print("[PASS] fastapi_and_streamable_http_mcp (24 tools over HTTP /mcp)")


async def test_bundled_txid_and_live_graphql() -> None:
    daemon = TxIdDaemon()
    try:
        tx1 = await daemon.generate("/i/api/graphql/Rmw8uYjnKGzhFtcqQVlvRQ/TweetResultByRestId", "GET")
        t0 = time.perf_counter()
        tx2 = await daemon.generate("/i/api/graphql/wpr2r_G_rNu2D8tj6_LEnA/SearchByRawQuery", "GET")
        ms = (time.perf_counter() - t0) * 1000.0
        assert tx1 and len(tx1) == 94 and tx2 and len(tx2) == 94
        print(f"[PASS] bundled TxIdDaemon: len=94, warm={ms:.2f}ms")
    finally:
        await daemon.close()

    with tempfile.TemporaryDirectory() as tmp:
        svc = IntelService(data_dir=tmp)
        lu = await svc.lookup_user("4398626122")
        assert lu["profile"]["username"].lower() == "openai" and lu["profile"]["followers_count"] > 1_000_000

        ut = await svc.user_timeline("zhanx888", limit=3)
        assert ut["provider_used"] == "x_graphql" and ut["count"] >= 1

        tr = await svc.trending(limit=4)
        assert tr["provider_used"] == "x_graphql" and tr["count"] >= 2
        print(
            f"[PASS] live bundled x_graphql: @OpenAI={lu['profile']['followers_count']} followers, "
            f"@zhanx888={ut['count']} posts, trending={tr['count']} posts"
        )


def test_mcp_stdio_24_tools_e2e() -> None:
    project_root = str(Path(__file__).resolve().parent.parent)
    with tempfile.TemporaryDirectory() as tmp:
        env = os.environ.copy()
        env["PYTHONPATH"] = project_root
        env["PYTHONUTF8"] = "1"
        env["X_INTEL_DATA_DIR"] = tmp

        proc = subprocess.Popen(
            [sys.executable, "-m", "x_intel.mcp_server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        assert proc.stdin and proc.stdout

        def rpc(payload: dict) -> dict:
            proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))  # type: ignore[union-attr]
            proc.stdin.flush()  # type: ignore[union-attr]
            return json.loads(proc.stdout.readline().decode("utf-8"))  # type: ignore[union-attr]

        try:
            assert rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})["result"]["serverInfo"]["name"] == "x-intel"
            tools = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
            assert len(tools) == 24
            print(f"[PASS] mcp_stdio_24_tools_e2e: {len(tools)} tools verified over stdio")
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    test_query_builder_and_client_installer()
    test_storage_fts5_and_cjk()
    test_cookie_pool_failover_logic()
    test_guest_429_rotation_and_syndication_parser()
    test_fastapi_and_streamable_http_mcp()
    test_mcp_stdio_24_tools_e2e()
    asyncio.run(test_bundled_txid_and_live_graphql())
    print("\nALL SELF-CONTAINED RELEASE TESTS PASSED!")
