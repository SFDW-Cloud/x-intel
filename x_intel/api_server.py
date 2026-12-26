"""Headless background JSON HTTP API & optional periodic watchlist scheduler (no UI)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from . import __version__
from .mcp_server import StdioMCPServer
from .models import SearchSpec
from .service import IntelService


class SearchRequest(SearchSpec):
    save: bool = True
    tags: list[str] = Field(default_factory=list)


class WatchCreateRequest(BaseModel):
    target_type: str
    value: str
    label: str = ""
    provider_override: str = "auto"
    interval_minutes: int = 60
    tags: list[str] = Field(default_factory=list)


class AnnotateRequest(BaseModel):
    tags: Optional[list[str]] = None
    notes: Optional[str] = None


class DigestRequest(BaseModel):
    title: str = "X.com 信息情报简报"
    query: str = ""
    author: str = ""
    tag: str = ""
    min_likes: Optional[int] = None
    since: str = ""
    until: str = ""
    sort: str = "likes"
    limit: int = 30
    use_llm: bool = False
    llm_instruction: str = ""
    write_file: bool = True


class CookieImportRequest(BaseModel):
    auth_token: str = ""
    ct0: str = ""


class RadarScanRequest(BaseModel):
    target_market: str = "both"
    mode: str = "fast"
    layers: Optional[list[str]] = None
    hours_window: int = 24
    min_likes_en: int = 200
    min_likes_jp: int = 100
    min_likes_cn: int = 40
    custom_keywords: Optional[list[str]] = None
    check_arbitrage: bool = True
    auto_discover_pools: bool = True
    limit: int = 20


def create_app(data_dir: Optional[str] = None) -> FastAPI:
    service = IntelService(data_dir=data_dir)
    mcp_dispatcher = StdioMCPServer(data_dir=data_dir)
    mcp_dispatcher.service = service

    async def _scheduler_loop() -> None:
        while True:
            interval = service.config.sync_interval_minutes
            if interval and interval > 0:
                await asyncio.sleep(max(60, interval * 60))
                try:
                    await service.sync_watchlist()
                except Exception:
                    pass
            else:
                await asyncio.sleep(60)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        task = asyncio.create_task(_scheduler_loop())
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = FastAPI(
        title="X-Intel Headless JSON API",
        version=__version__,
        description="Silent headless background HTTP+JSON API for AI agents and automated X.com intelligence pipelines.",
        lifespan=lifespan,
    )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "service": "x-intel", "version": __version__}

    @app.get("/api/status")
    async def status(verify_online: bool = False, renew_session: bool = True) -> dict[str, Any]:
        return await service.status_async(verify_online=verify_online, renew_session=renew_session)

    @app.post("/api/auth/verify")
    async def verify_auth(renew_session: bool = True) -> dict[str, Any]:
        return await service.verify_auth(renew_session=renew_session)

    @app.post("/api/search")
    async def search(req: SearchRequest) -> dict[str, Any]:
        try:
            spec = SearchSpec(**req.model_dump(exclude={"save", "tags"}))
            return await service.search(spec, save=req.save, tags=req.tags)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/users/{username}")
    async def user_timeline(
        username: str,
        tab: str = "tweets",
        limit: int = Query(default=20, ge=1, le=1500),
        sort_by_likes: bool = False,
        include_replies: bool = False,
        provider: str = "auto",
        save: bool = True,
    ) -> dict[str, Any]:
        try:
            return await service.user_timeline(
                username,
                tab=tab,
                limit=limit,
                sort_by_likes=sort_by_likes,
                include_replies=include_replies,
                provider=provider,
                save=save,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/lookup/user")
    async def lookup_user(
        target: str,
        include_monetization: bool = False,
        provider: str = "auto",
        save: bool = True,
    ) -> dict[str, Any]:
        try:
            return await service.lookup_user(
                target,
                include_monetization=include_monetization,
                provider=provider,
                save=save,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/lookup/batch-users")
    async def batch_users(ids: str, hydrate_full: bool = False, save: bool = True) -> dict[str, Any]:
        try:
            id_list = [x.strip() for x in ids.split(",") if x.strip()]
            return await service.batch_users(id_list, hydrate_full=hydrate_full, save=save)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/monetization/{target}")
    async def creator_monetization(target: str) -> dict[str, Any]:
        try:
            return await service.creator_monetization(target)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/archeology/{target}")
    async def account_archeology(
        target: str,
        max_highlight_pages: int = Query(default=35, ge=1, le=120),
        use_auth_search: bool = True,
        save: bool = True,
    ) -> dict[str, Any]:
        try:
            return await service.account_archeology(
                target,
                max_highlight_pages=max_highlight_pages,
                use_auth_search=use_auth_search,
                save=save,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/search/users")
    async def search_users(query: str, limit: int = Query(default=15, ge=1, le=100), save: bool = True) -> dict[str, Any]:
        try:
            return await service.search_users(query, limit=limit, save=save)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/trending")
    async def trending(limit: int = Query(default=25, ge=1, le=100), search_tab: bool = False, save: bool = True) -> dict[str, Any]:
        try:
            return await service.trending(limit=limit, search_tab=search_tab, save=save)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/communities/{community_id}")
    async def community_tweets(
        community_id: str,
        mode: str = "latest",
        include_info: bool = True,
        limit: int = Query(default=20, ge=1, le=200),
        save: bool = True,
    ) -> dict[str, Any]:
        try:
            return await service.community_tweets(
                community_id,
                limit=limit,
                mode=mode,
                include_info=include_info,
                save=save,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/bookmarks")
    async def bookmarks(query: str = "", limit: int = Query(default=30, ge=1, le=100), save: bool = True) -> dict[str, Any]:
        try:
            return await service.bookmarks(query=query, limit=limit, save=save)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/tweets/{tweet_id}")
    async def get_tweet(tweet_id: str, provider: str = "auto", save: bool = True) -> dict[str, Any]:
        try:
            return await service.get_tweet(tweet_id, provider=provider, save=save)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/threads/{tweet_id}")
    async def get_thread(
        tweet_id: str,
        max_replies: int = Query(default=30, ge=0, le=100),
        provider: str = "auto",
        save: bool = True,
        export_markdown: bool = False,
    ) -> dict[str, Any]:
        try:
            return await service.get_thread(
                tweet_id,
                max_replies=max_replies,
                provider=provider,
                save=save,
                export_markdown=export_markdown,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/lists/{list_id}")
    async def list_tweets(
        list_id: str,
        limit: int = Query(default=30, ge=1, le=100),
        provider: str = "auto",
        save: bool = True,
    ) -> dict[str, Any]:
        try:
            return await service.list_tweets(list_id, limit=limit, provider=provider, save=save)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/watchlist")
    async def list_watches() -> dict[str, Any]:
        return {"ok": True, "watches": service.list_watches()}

    @app.post("/api/watchlist")
    async def add_watch(req: WatchCreateRequest) -> dict[str, Any]:
        try:
            return service.add_watch(**req.model_dump())
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.delete("/api/watchlist/{watch_id}")
    async def delete_watch(watch_id: int) -> dict[str, Any]:
        return service.delete_watch(watch_id)

    @app.post("/api/watchlist/sync")
    async def sync_watchlist(watch_id: Optional[int] = None, limit_per_target: int = 20) -> dict[str, Any]:
        return await service.sync_watchlist(watch_id=watch_id, limit_per_target=limit_per_target)

    @app.get("/api/kb/search")
    async def kb_search(
        query: str = "",
        author: str = "",
        tag: str = "",
        min_likes: Optional[int] = None,
        since: str = "",
        until: str = "",
        sort: str = "latest",
        limit: int = Query(default=30, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        return service.kb_search(
            query=query,
            author=author,
            tag=tag,
            min_likes=min_likes,
            since=since,
            until=until,
            sort=sort,
            limit=limit,
            offset=offset,
        )

    @app.patch("/api/kb/tweets/{tweet_id}")
    async def kb_annotate(tweet_id: str, req: AnnotateRequest) -> dict[str, Any]:
        try:
            return service.kb_annotate(tweet_id, tags=req.tags, notes=req.notes)
        except Exception as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/digest")
    async def export_digest(req: DigestRequest) -> dict[str, Any]:
        return await service.export_digest(**req.model_dump())

    @app.post("/api/cookies")
    async def import_cookies(req: CookieImportRequest) -> dict[str, Any]:
        try:
            return service.import_cookies(auth_token=req.auth_token, ct0=req.ct0)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/config")
    async def update_config(updates: dict[str, Any]) -> dict[str, Any]:
        return service.configure(updates)

    @app.post("/api/radar/scan")
    async def radar_scan(req: RadarScanRequest) -> dict[str, Any]:
        return await service.radar_scan(**req.model_dump())

    @app.get("/api/radar/pools")
    async def radar_pools(
        action: str = "list",
        market: str = "all",
        status: str = "all",
        query: str = "",
        username: str = "",
        min_likes: int = 120,
        limit: int = 25,
    ) -> dict[str, Any]:
        return await service.discover_pools(
            action=action,
            market=market,
            status=status,
            query=query,
            username=username,
            min_likes=min_likes,
            limit=limit,
        )

    @app.get("/api/radar/arbitrage")
    async def radar_arbitrage(tweet: str = "", query: str = "", hours: int = 36) -> dict[str, Any]:
        return await service.arbitrage_check(tweet_url_or_id=tweet, topic_query=query, hours_window=hours)

    @app.get("/api/radar/seeds")
    async def radar_seeds(action: str = "list") -> dict[str, Any]:
        return service.seed_packs(action=action)

    @app.get("/api/search/lists")
    async def search_lists(query: str, limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
        try:
            return await service.search_lists(query, limit=limit)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/growth/reply-radar")
    async def growth_reply_radar(
        seed_pack: str = "cn_ai_benchmarks",
        include_trending: bool = True,
        community_id: str = "",
        query: str = "",
        window_minutes: int = 180,
        min_followers: int = 1000,
        max_existing_replies: int = 80,
        limit: int = Query(default=20, ge=1, le=60),
    ) -> dict[str, Any]:
        return await service.reply_radar(
            seed_pack=seed_pack,
            include_trending=include_trending,
            community_id=community_id,
            query=query,
            window_minutes=window_minutes,
            min_followers=min_followers,
            max_existing_replies=max_existing_replies,
            limit=limit,
        )

    @app.get("/api/growth/cockpit/{username}")
    async def growth_cockpit(
        username: str,
        target_impressions: int = 5_000_000,
        known_90d_impressions: Optional[int] = None,
        sample_limit: int = Query(default=80, ge=10, le=400),
        scan_interaction_threads: int = Query(default=6, ge=0, le=12),
    ) -> dict[str, Any]:
        try:
            return await service.growth_cockpit(
                username,
                target_impressions=target_impressions,
                known_90d_impressions=known_90d_impressions,
                sample_limit=sample_limit,
                scan_interaction_threads=scan_interaction_threads,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # ---------- Standard MCP Streamable HTTP Endpoint (/mcp) ----------

    @app.get("/mcp")
    async def mcp_info() -> dict[str, Any]:
        return {
            "name": "x-intel",
            "version": __version__,
            "transport": "streamable-http",
            "endpoint": "/mcp",
            "description": "POST JSON-RPC 2.0 MCP requests to /mcp",
        }

    @app.post("/mcp", response_model=None)
    async def mcp_streamable_http(request: Request) -> Any:
        try:
            payload = await request.json()
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}

        if isinstance(payload, list):
            replies = []
            for item in payload:
                if isinstance(item, dict):
                    rep = await mcp_dispatcher.handle_message(item)
                    if rep is not None:
                        replies.append(rep)
            if not replies:
                return Response(status_code=202)
            return replies

        if isinstance(payload, dict):
            reply = await mcp_dispatcher.handle_message(payload)
            if reply is None:
                return Response(status_code=202)
            return reply

        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}

    return app
