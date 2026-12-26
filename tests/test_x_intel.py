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
    parse_set_cookie_header,
    parse_syndication_timeline_html,
    snowflake_to_ms,
)
from x_intel.models import SearchSpec, TweetMetrics, TweetRecord
from x_intel.query_builder import (
    build_web_search_query,
    build_x_api_v2_query,
    parse_list_id,
    parse_tweet_ref,
    parse_username,
)
from x_intel.radar import (
    SEED_PACKS,
    analyze_tweet_signals,
    build_arbitrage_probe_query,
    build_dual_market_pitches,
    get_all_known_seed_handles,
    is_relevant_ai_tech_post,
    resolve_upstream_original_target,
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
            assert len(tools_r.json()["result"]["tools"]) == 34
            print("[PASS] fastapi_and_streamable_http_mcp (34 tools over HTTP /mcp)")


async def test_bundled_txid_and_live_graphql() -> None:
    import base64
    import hashlib
    from x_intel.txid_pure import PyTxIdEngine

    py_engine = PyTxIdEngine()
    t_py0 = time.perf_counter()
    for _ in range(100):
        py_tx = py_engine.generate("/i/api/graphql/Rmw8uYjnKGzhFtcqQVlvRQ/TweetResultByRestId", "GET")
    py_ms = ((time.perf_counter() - t_py0) * 1000.0) / 100.0
    assert py_tx and len(py_tx) == 94

    daemon = TxIdDaemon()
    try:
        test_path = "/i/api/graphql/Rmw8uYjnKGzhFtcqQVlvRQ/TweetResultByRestId"
        tx1 = await daemon.generate(test_path, "GET")
        t0 = time.perf_counter()
        tx2 = await daemon.generate("/i/api/graphql/wpr2r_G_rNu2D8tj6_LEnA/SearchByRawQuery", "GET")
        ms = (time.perf_counter() - t0) * 1000.0
        assert tx1 and len(tx1) == 94 and tx2 and len(tx2) == 94

        # Byte-for-byte SHA-256 verification between official ca0cb9d7eb5e3.js daemon and pure-Python PyTxIdEngine!
        raw_js = base64.b64decode(tx1 + "=" * (-len(tx1) % 4))
        rnd = raw_js[0]
        unxored = bytes(b ^ rnd for b in raw_js[1:])
        kb_len = len(py_engine.key_bytes)
        t_val = int.from_bytes(unxored[kb_len : kb_len + 4], "little")
        official_h16 = unxored[kb_len + 4 : kb_len + 20].hex()
        py_h16 = hashlib.sha256(f"GET!{test_path}!{t_val}{py_engine.keyword}{py_engine.animation_key}".encode()).digest()[:16].hex()
        assert py_h16 == official_h16, f"PyTxIdEngine hash mismatch: {py_h16} != {official_h16}"
        print(f"[PASS] PyTxIdEngine byte-for-byte SHA256 match! pure_python={py_ms:.4f}ms/call vs node_daemon={ms:.2f}ms")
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

        # v1.3.0 live verification: batch users, creator paid subscribers, community demo media, deep highlights, archeology
        bu = await svc.batch_users(["12", "44196397", "1605"])
        handles_found = {u["username"].lower() for u in bu["users"]}
        assert {"jack", "elonmusk", "sama"}.issubset(handles_found)

        mo = await svc.creator_monetization("elonmusk")
        assert mo["subscriber_count"] > 1000 and mo["monetization_tier"] == "TOP_MONETIZER"

        cm = await svc.community_tweets("1493446837214187523", mode="media", limit=8)
        assert cm["count"] >= 5 and cm["community_info"] and cm["community_info"]["name"]

        hl = await svc.user_timeline("elonmusk", tab="highlights", limit=35, sort_by_likes=True)
        assert hl["count"] >= 25  # Proves multi-page Bottom cursor is intact (previously capped at 4!)
        assert hl["tweets"][0]["metrics"]["likes"] >= hl["tweets"][-1]["metrics"]["likes"]

        arch = await svc.account_archeology("jack", max_highlight_pages=5, use_auth_search=False)
        assert arch["earliest_tweet"]["tweet_id"] == "20"
        assert arch["exact_first_tweet_verified"] is True

        # v1.4.0 live verification: Guest TickerPostsQuery People/Lists + Hourly Impression Velocity
        assert ut["tweets"][0].get("velocity") and ut["tweets"][0]["velocity"].get("views_per_hour") is not None
        su = await svc.search_users("OpenAI", limit=6)
        assert su["count"] >= 3
        sl = await svc.search_lists("AI", limit=6)
        assert sl["count"] >= 3 and sl["lists"][0]["list_id"].isdigit()

        print(
            f"[PASS] live bundled x_graphql v1.4.0: @OpenAI={lu['profile']['followers_count']} followers, "
            f"guest_people_search={su['count']}, guest_lists_search={sl['count']}, "
            f"@zhanx888 pace='{ut['tweets'][0]['velocity']['pace_badge']}'"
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
            tool_names = {t["name"] for t in tools}
            assert len(tools) == 34
            assert {
                "x_radar_scan",
                "x_discover_pools",
                "x_arbitrage_check",
                "x_seed_packs",
                "x_batch_users",
                "x_creator_monetization",
                "x_account_archeology",
                "x_search_lists",
                "x_reply_radar",
                "x_growth_cockpit",
            }.issubset(tool_names)
            print(f"[PASS] mcp_stdio_34_tools_e2e: {len(tools)} tools verified over stdio")
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def test_anti_bubble_radar_easter_eggs_and_dual_market_pools() -> None:
    known = set(get_all_known_seed_handles().keys())
    assert "thsottiaux" in known and "masahirochaen" in known and "mylesbaim" in known
    assert len(SEED_PACKS["jp_ai_benchmarks"]["accounts"]) >= 6

    # 1. Tibo's real parenthetical easter-egg post must trigger easter_egg_parenthetical
    tibo_post = TweetRecord(
        tweet_id="2135894450614550969",
        url="https://x.com/thsottiaux/status/2135894450614550969",
        text="Sound on. You can now generate sound for all your animation work, game dev, podcasts, videos, ... or just for fun (generating one for my reset button right now). Things were weirdly silent before.",
        author_username="thsottiaux",
        author_followers=1249164,
        lang="en",
        metrics=TweetMetrics(likes=13483, retweets=645, replies=3946, quotes=483, bookmarks=3119, views=2626850),
    )
    sig_tibo = analyze_tweet_signals(tibo_post, known_handles=known)
    assert "easter_egg_parenthetical" in sig_tibo["signal_tags"]
    assert any("reset button" in e for e in sig_tibo["easter_eggs"])
    pitches = build_dual_market_pitches(
        tibo_post,
        sig_tibo,
        {"opportunity_tag": "JP_BLUE_OCEAN"},
    )
    assert "Quote" in pitches["pitch_cn"] and "引用RP" in pitches["pitch_jp"]

    # 2. Unknown wild Japanese small creator exploding 75x over follower count -> breaks filter bubble & persists
    wild_jp = TweetRecord(
        tweet_id="9990001",
        url="https://x.com/unknown_jp_indie/status/9990001",
        text="Claude Code と MCP を使った個人開発の神プロンプトを公開しました！「このままコピペしてローカル環境を構築して」で一発完了します。",
        author_username="unknown_jp_indie",
        author_name="IndieJP",
        author_followers=600,
        lang="ja",
        metrics=TweetMetrics(likes=520, retweets=88, replies=24, bookmarks=410, views=45000),
    )
    sig_wild = analyze_tweet_signals(wild_jp, known_handles=known)
    assert sig_wild["is_outside_watchlist"] is True
    assert sig_wild["market"] == "jp"
    assert sig_wild["outlier_ratio"] == 75.0
    assert "wild_breakout_pool" in sig_wild["signal_tags"]
    assert "prompt_or_bookmark_magnet" in sig_wild["signal_tags"]

    # 3. Audit regressions: reject off-topic lifestyle complaints & crypto memecoin spam; split perk vs model leak
    off_topic_jp = TweetRecord(
        tweet_id="9990002",
        text="口コミ消されてるの？一番高いコースを無料で提供するからもう一回チャンスくれって美容院から電話きた",
        author_username="random_salon_user",
        lang="ja",
    )
    crypto_spam = TweetRecord(
        tweet_id="9990003",
        text="Huge AI memecoin $SOL airdrop! Follow & RT to win 5000 tokens on pump.fun",
        author_username="crypto_shill",
        lang="en",
    )
    assert is_relevant_ai_tech_post(off_topic_jp) is False
    assert is_relevant_ai_tech_post(crypto_spam) is False

    leak_post = TweetRecord(
        tweet_id="2136191233961685476",
        url="https://x.com/dummerspast39/status/2136191233961685476",
        text="Rumors I've been hearing: GPT-6.3 Sol and Gemini 4 Neon 2 are dropping around Opus 5.6.",
        author_username="dummerspast39",
        lang="en",
        metrics=TweetMetrics(likes=1200, views=80000),
    )
    sig_leak = analyze_tweet_signals(leak_post, known_handles=known)
    assert "model_release_or_leak" in sig_leak["signal_tags"]
    assert "perk_quota_reset" not in sig_leak["signal_tags"]
    leak_pitches = build_dual_market_pitches(leak_post, sig_leak, {"opportunity_tag": "JP_BLUE_OCEAN"})
    assert "额度刷出来" not in leak_pitches["pitch_cn"]
    assert "最新情報まとめ" in leak_pitches["pitch_jp"]
    probe_q = build_arbitrage_probe_query(leak_post, sig_leak)
    assert "url:2136191233961685476" in probe_q and "GPT-6.3 Sol" in probe_q

    # 4. Upstream original URL tracing (must point to first-hand original rather than middleman)
    relay_post = TweetRecord(
        tweet_id="888001",
        url="https://x.com/middleman_cn/status/888001",
        text="大家快看 Tibo 发的这条神帖 https://x.com/thsottiaux/status/2135894450614550969",
        author_username="middleman_cn",
        lang="zh",
    )
    up = resolve_upstream_original_target(relay_post)
    assert up["is_secondhand_relay"] is True
    assert up["upstream_original_url"] == "https://x.com/thsottiaux/status/2135894450614550969"

    # 5. Set-Cookie parser & 403 CSRF rotation self-heal + cross-event-loop safety
    sc = parse_set_cookie_header(
        "ct0=new_rotated_csrf_token_123; Max-Age=31536000; Expires=Sat, 25 Dec 2027 08:00:00 GMT; Path=/; Domain=.x.com; Secure",
        now_ts=1798185000.0,
    )
    assert sc and sc["name"] == "ct0" and sc["value"] == "new_rotated_csrf_token_123"
    assert sc["expires"] == 1798185000.0 + 31536000

    import httpx

    persisted_batches: list[list[dict]] = []
    attempt_counter = {"n": 0}

    def _csrf_heal_handler(request: httpx.Request) -> httpx.Response:
        attempt_counter["n"] += 1
        if attempt_counter["n"] == 1:
            # Simulate X code 353 CSRF mismatch returning fresh ct0 in Set-Cookie
            return httpx.Response(
                403,
                headers=[("set-cookie", "ct0=healed_ct0_999; Max-Age=31536000; Domain=.x.com; Path=/; Secure")],
                text='{"errors":[{"code":353,"message":"This request requires a matching csrf cookie and header."}]}',
            )
        assert request.headers.get("x-csrf-token") == "healed_ct0_999"
        assert "ct0=healed_ct0_999" in request.headers.get("cookie", "")
        return httpx.Response(200, json={"data": {"healed": True}})

    with tempfile.TemporaryDirectory() as tmp:
        c = XGraphQLClient(
            cookie_pool=[{"label": "p1", "auth_token": "tok_live", "ct0": "stale_ct0"}],
            on_cookie_refresh=lambda _acc, upds: persisted_batches.append(upds),
            proxy="none",
            cache_dir=Path(tmp),
        )
        # First asyncio.run loop
        async def _call1() -> dict:
            c._http = httpx.AsyncClient(transport=httpx.MockTransport(_csrf_heal_handler))
            c._http_loop = asyncio.get_running_loop()
            return await c.call("BookmarkTimeline", {"count": 1, "cursor": None}, require_auth=True)

        r1 = asyncio.run(_call1())
        assert r1["data"]["healed"] is True and attempt_counter["n"] == 2
        assert len(persisted_batches) >= 1 and persisted_batches[0][0]["value"] == "healed_ct0_999"

        # Second separate asyncio.run loop on same client must NOT raise `Event loop is closed`
        async def _call2() -> bool:
            cl = c._client()
            return not cl.is_closed

        assert asyncio.run(_call2()) is True

    with tempfile.TemporaryDirectory() as tmp:
        svc = IntelService(data_dir=tmp)
        svc.storage.upsert_discovered_pool(
            username=wild_jp.author_username,
            display_name=wild_jp.author_name,
            followers_count=wild_jp.author_followers,
            market=sig_wild["market"],
            discovery_reason="粉丝撬动比 75x",
            sample_tweet_id=wild_jp.tweet_id,
            sample_tweet_url=wild_jp.url,
            sample_text=wild_jp.text,
            sample_likes=520,
            sample_views=45000,
            outlier_ratio=sig_wild["outlier_ratio"],
        )
        listed = asyncio.run(svc.discover_pools(action="list", market="jp"))
        assert listed["count"] == 1 and listed["pools"][0]["username"] == "unknown_jp_indie"

        promoted = asyncio.run(svc.discover_pools(action="promote", username="unknown_jp_indie", market="jp"))
        assert promoted["pool"]["status"] == "promoted"
        assert any(w["value"].lower() == "unknown_jp_indie" for w in svc.list_watches())

        seed_inst = svc.seed_packs(action="install", packs=["jp_ai_benchmarks", "blind_sweep_queries"])
        assert seed_inst["installed_user_watches"] >= 6 and seed_inst["installed_search_watches"] >= 4
    print("[PASS] anti_bubble_radar_easter_eggs_and_dual_market_pools")


def test_v130_guest_quota_saver_highlights_fix_and_422_healer() -> None:
    import httpx

    # 1. Snowflake millisecond timestamp decoder
    sf_ms = snowflake_to_ms("2136369492770861073")
    assert sf_ms is not None and sf_ms > 1_700_000_000_000
    assert snowflake_to_ms("20") is None  # Pre-Snowflake ID (< 2^22)

    # 2. Guest-First quota saver + seamless fallback to Auth on 404 + Highlights sortByMostLiked guard + 422 healer
    seen_requests: list[tuple[str, bool, str]] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if "guest/activate.json" in url_str:
            return httpx.Response(200, json={"guest_token": "gt_saver_1"})
        has_cookie = "auth_token=" in request.headers.get("cookie", "")
        seen_requests.append((request.url.path, has_cookie, url_str))

        if "/UserHighlightsTweets" in request.url.path:
            # Verify sortByMostLiked is NEVER sent to UserHighlightsTweets
            assert "sortByMostLiked" not in urllib.parse.unquote(url_str)
            return httpx.Response(200, json={"data": {}})

        if "/TweetDetail" in request.url.path:
            # Simulate protected tweet returning 404 in guest mode -> must seamlessly fallback to Auth cookie!
            if not has_cookie:
                return httpx.Response(404, text="Not found in guest")
            return httpx.Response(200, json={"data": {"authed_fallback": True}})

        if "/articleReaderModeByTweetIdQuery" in request.url.path:
            if "restId" not in urllib.parse.unquote(url_str):
                return httpx.Response(
                    422,
                    json={"errors": [{"message": 'Variable "$restId" of required type "ID!" was not provided.', "path": ["variables", "restId"]}]},
                )
            return httpx.Response(200, json={"data": {"healed_422": True}})

        return httpx.Response(200, json={"data": {"guest_ok": not has_cookie}})

    import urllib.parse

    async def _run() -> None:
        with tempfile.TemporaryDirectory() as tmp:
            c = XGraphQLClient(
                cookie_pool=[{"label": "acc1", "auth_token": "tok_a", "ct0": "ct0_a"}],
                proxy="none",
                txid_mode="off",
                cache_dir=Path(tmp),
            )
            c._http = httpx.AsyncClient(transport=httpx.MockTransport(_mock_handler))
            c._http_loop = asyncio.get_running_loop()
            try:
                # Guest-preferred op must use guest_token instead of burning auth cookie!
                r_guest = await c.call("UserByScreenName", {"screenName": "jack", "withIdentity": True})
                assert r_guest["data"]["guest_ok"] is True
                assert c.traffic_stats["auth_quota_saved_calls"] >= 1

                # Highlights with sort_by_most_liked=True must NOT send sortByMostLiked to server
                await c.get_user_timeline("jack", tab="highlights", limit=30, sort_by_most_liked=True)

                # Protected TweetDetail must seamlessly fall back from auto-guest 404 to authenticated cookie
                r_fb = await c.call("TweetDetail", {"focalTweetId": "123"})
                assert r_fb["data"]["authed_fallback"] is True

                # 422 missing-variable auto-healer
                r_422 = await c.call("articleReaderModeByTweetIdQuery", {}, auto_heal_422=True)
                assert r_422["data"]["healed_422"] is True
            finally:
                await c.close()

    asyncio.run(_run())
    print("[PASS] v130_guest_quota_saver_highlights_fix_and_422_healer")


if __name__ == "__main__":
    test_query_builder_and_client_installer()
    test_storage_fts5_and_cjk()
    test_cookie_pool_failover_logic()
    test_guest_429_rotation_and_syndication_parser()
    test_v130_guest_quota_saver_highlights_fix_and_422_healer()
    test_anti_bubble_radar_easter_eggs_and_dual_market_pools()
    test_fastapi_and_streamable_http_mcp()
    test_mcp_stdio_24_tools_e2e()
    asyncio.run(test_bundled_txid_and_live_graphql())
    print("\nALL SELF-CONTAINED RELEASE TESTS PASSED!")
