"""Core orchestration service shared by MCP Server, CLI, and headless JSON HTTP API."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from .config import AppConfig, load_config, save_config_updates
from .digest import render_thread_markdown, render_tweets_markdown, summarize_with_llm, write_export_markdown
from .models import SearchSpec, TweetRecord, WatchTarget, utc_now_iso
from .providers.base import ProviderError
from .providers.router import ProviderRouter
from .query_builder import parse_list_id, parse_tweet_ref, parse_username
from .radar import SEED_PACKS, AntiBubbleRadarEngine, analyze_tweet_signals
from .storage import IntelStorage


class IntelService:
    """High-level facade coordinating providers, SQLite FTS5 storage, watchlist sync, and exports."""

    def __init__(self, data_dir: Optional[str] = None) -> None:
        self.data_dir = data_dir
        self.config: AppConfig = load_config(data_dir=data_dir)
        self.storage = IntelStorage(self.config.db_path())
        self.router = ProviderRouter(self.config)
        self.radar = AntiBubbleRadarEngine(self)

    def reload_config(self) -> AppConfig:
        self.config = load_config(data_dir=self.data_dir)
        self.router.reload(self.config)
        return self.config

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "config": self.config.masked_dict(),
            "auth_session": self.router.graphql_provider().inspect_cookie_lifetimes(),
            "providers": [h.model_dump() for h in self.router.health_report()],
            "storage": self.storage.get_stats(),
            "recent_runs": self.storage.list_runs(limit=10),
        }

    async def status_async(
        self,
        *,
        verify_online: bool = False,
        renew_session: bool = True,
    ) -> dict[str, Any]:
        import time as _time

        gql = self.router.graphql_provider()
        lifetimes = gql.inspect_cookie_lifetimes()
        last_ver = lifetimes.get("last_online_verification") or {}
        last_ts = float(last_ver.get("checked_timestamp") or 0.0)
        stale_auto_check = bool(lifetimes.get("authenticated") and (_time.time() - last_ts) >= 1800.0)

        live_verification = None
        if lifetimes.get("authenticated") and (verify_online or stale_auto_check):
            live_verification = await gql.verify_and_renew_sessions(renew_home=renew_session)
            lifetimes = live_verification.get("lifetimes") or gql.inspect_cookie_lifetimes()

        return {
            "ok": True,
            "config": self.config.masked_dict(),
            "auth_session": lifetimes,
            "online_auth_probe": live_verification,
            "providers": [h.model_dump() for h in self.router.health_report()],
            "storage": self.storage.get_stats(),
            "recent_runs": self.storage.list_runs(limit=10),
        }

    async def verify_auth(self, *, renew_session: bool = True) -> dict[str, Any]:
        return await self.router.graphql_provider().verify_and_renew_sessions(renew_home=renew_session)

    def configure(self, updates: dict[str, Any]) -> dict[str, Any]:
        self.config = save_config_updates(updates, data_dir=self.config.data_dir)
        self.router.reload(self.config)
        return {
            "ok": True,
            "config": self.config.masked_dict(),
            "providers": [h.model_dump() for h in self.router.health_report()],
        }

    def import_cookies(
        self,
        *,
        auth_token: str = "",
        ct0: str = "",
        cookies_file: Optional[str] = None,
    ) -> dict[str, Any]:
        raw_cookies = None
        if cookies_file:
            p = Path(cookies_file)
            if not p.is_file():
                raise ProviderError(f"Cookie 文件不存在: {cookies_file}")
            raw_cookies = json.loads(p.read_text(encoding="utf-8"))
        saved = self.router.browser_provider().save_cookies(
            auth_token=auth_token,
            ct0=ct0,
            raw_cookies=raw_cookies if isinstance(raw_cookies, list) else None,
        )
        if auth_token or ct0:
            self.configure({"x_auth_token": auth_token or self.config.x_auth_token, "x_ct0": ct0 or self.config.x_ct0})
        return {
            "ok": True,
            **saved,
            "browser_health": self.router.browser_provider().health().model_dump(),
        }

    async def browser_login(self, wait_seconds: int = 180) -> dict[str, Any]:
        res = await self.router.browser_provider().launch_login_session(wait_seconds=wait_seconds)
        return {
            "ok": bool(res.get("logged_in")),
            **res,
            "browser_health": self.router.browser_provider().health().model_dump(),
        }

    async def search(
        self,
        spec: SearchSpec,
        *,
        save: bool = True,
        tags: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        started = utc_now_iso()
        try:
            tweets, provider_used, chain, warnings = await self.router.search(spec)
            new_cnt, upd_cnt = (0, 0)
            if save and tweets:
                new_cnt, upd_cnt = self.storage.upsert_tweets(tweets, extra_tags=tags)
            self.storage.record_run(
                run_type="search",
                target=spec.query or ",".join(spec.from_users),
                provider_used=provider_used,
                fetched_count=len(tweets),
                stored_new=new_cnt,
                stored_updated=upd_cnt,
                status="ok",
                started_at=started,
            )
            return {
                "ok": True,
                "provider_used": provider_used,
                "fallback_chain": chain,
                "count": len(tweets),
                "stored_new": new_cnt,
                "stored_updated": upd_cnt,
                "warnings": warnings,
                "tweets": [t.compact_dict() for t in tweets],
            }
        except Exception as exc:
            self.storage.record_run(
                run_type="search",
                target=spec.query or ",".join(spec.from_users),
                provider_used=spec.provider,
                fetched_count=0,
                stored_new=0,
                stored_updated=0,
                status="error",
                error=str(exc),
                started_at=started,
            )
            raise

    async def user_timeline(
        self,
        username: str,
        *,
        limit: int = 20,
        include_replies: bool = False,
        tab: str = "tweets",
        sort_by_likes: bool = False,
        provider: str = "auto",
        save: bool = True,
        tags: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        raw_target = (username or "").strip()
        resolved_profile = None
        if raw_target.isdigit():
            # Numeric user_id -> resolve via x_graphql first
            resolved_profile = await self.router.graphql_provider().get_user_profile(raw_target)
            handle = resolved_profile.username if resolved_profile else ""
        else:
            handle = parse_username(raw_target)
        if not handle:
            raise ProviderError(f"无法从 '{username}' 解析或反查出有效的 X 用户名")
        started = utc_now_iso()
        try:
            gql_prov = self.router.graphql_provider()
            if (tab != "tweets" or sort_by_likes) and (provider in {"auto", "x_graphql"}):
                profile, tweets = await gql_prov.get_user_tweets(
                    handle,
                    limit=limit,
                    include_replies=include_replies,
                    tab=tab,
                    sort_by_likes=sort_by_likes,
                )
                provider_used = gql_prov.name
                chain = [gql_prov.name]
                warnings: list[str] = []
            else:
                (profile, tweets), provider_used, chain, warnings = await self.router.get_user_tweets(
                    handle,
                    limit=limit,
                    include_replies=include_replies,
                    provider=provider,
                )
                if tab != "tweets" and provider_used != "x_graphql":
                    warnings.append(f"当前数据源 [{provider_used}] 不支持 '{tab}' 独立分栏，已返回常规时间线（配置 x_auth_token+x_ct0 可启用纯 HTTP 分栏）。")
            if profile is None and resolved_profile is not None:
                profile = resolved_profile
            elif profile is None:
                try:
                    profile = await gql_prov.get_user_profile(handle)
                except Exception:
                    pass
            new_cnt, upd_cnt = (0, 0)
            if save:
                if profile:
                    self.storage.upsert_author(profile)
                if tweets:
                    merged_tags = list(dict.fromkeys([*(tags or []), f"user:{handle.lower()}"]))
                    new_cnt, upd_cnt = self.storage.upsert_tweets(tweets, extra_tags=merged_tags)
            self.storage.record_run(
                run_type="user",
                target=f"@{handle}:{tab}",
                provider_used=provider_used,
                fetched_count=len(tweets),
                stored_new=new_cnt,
                stored_updated=upd_cnt,
                status="ok",
                started_at=started,
            )
            return {
                "ok": True,
                "username": handle,
                "tab": tab,
                "provider_used": provider_used,
                "fallback_chain": chain,
                "profile": profile.model_dump(exclude={"raw"}) if profile else None,
                "count": len(tweets),
                "stored_new": new_cnt,
                "stored_updated": upd_cnt,
                "warnings": warnings,
                "tweets": [t.compact_dict() for t in tweets],
            }
        except Exception as exc:
            self.storage.record_run(
                run_type="user",
                target=f"@{handle}:{tab}",
                provider_used=provider,
                fetched_count=0,
                stored_new=0,
                stored_updated=0,
                status="error",
                error=str(exc),
                started_at=started,
            )
            raise

    async def lookup_user(
        self,
        username_or_id: str,
        *,
        include_monetization: bool = False,
        provider: str = "auto",
        save: bool = True,
    ) -> dict[str, Any]:
        """Lookup user profile by @username, profile URL, OR numeric X User Rest ID (optional paid subscriber inspection)."""
        cleaned = (username_or_id or "").strip()
        if not cleaned:
            raise ProviderError("请提供 @用户名、主页链接或纯数字 User ID")
        if cleaned.isdigit():
            prof = await self.router.graphql_provider().get_user_profile(cleaned)
            prov_used = "x_graphql"
            chain = ["x_graphql"]
            warnings: list[str] = []
        else:
            handle = parse_username(cleaned)
            prof, prov_used, chain, warnings = await self.router.get_user_profile(handle, provider=provider)
        if not prof:
            raise ProviderError(f"未找到用户: {username_or_id}")
        if save:
            self.storage.upsert_author(prof)

        monetization = None
        if include_monetization and prof.user_id:
            try:
                monetization = await self.router.graphql_provider().get_creator_monetization(prof.user_id)
            except Exception as exc:
                warnings.append(f"付费订阅数据读取受限: {exc}")

        out: dict[str, Any] = {
            "ok": True,
            "provider_used": prov_used,
            "fallback_chain": chain,
            "warnings": warnings,
            "profile": prof.model_dump(exclude={"raw"}),
        }
        if monetization is not None:
            out["monetization"] = monetization
        return out

    async def batch_users(
        self,
        user_ids: list[str],
        *,
        hydrate_full: bool = False,
        save: bool = True,
    ) -> dict[str, Any]:
        """Batch-resolve multiple numeric X User IDs in zero-login Guest mode."""
        gql = self.router.graphql_provider()
        profiles = await gql.get_batch_users(user_ids, hydrate_full=hydrate_full)
        if save:
            for p in profiles:
                if p.username:
                    self.storage.upsert_author(p)
        return {
            "ok": True,
            "provider_used": gql.name,
            "requested_count": len(user_ids),
            "count": len(profiles),
            "hydrate_full": hydrate_full,
            "users": [p.model_dump(exclude={"raw"}) for p in profiles],
        }

    async def creator_monetization(self, username_or_id: str) -> dict[str, Any]:
        """Inspect a creator's real paid subscriber count & paid conversion ratio (works without login!)."""
        cleaned = (username_or_id or "").strip()
        if not cleaned:
            raise ProviderError("请提供 @用户名、主页链接或纯数字 User ID")
        target = cleaned if cleaned.isdigit() else parse_username(cleaned)
        if not target:
            raise ProviderError(f"无法解析目标用户: {username_or_id}")
        gql = self.router.graphql_provider()
        res = await gql.get_creator_monetization(target)
        return {"ok": True, "provider_used": gql.name, **res}

    async def account_archeology(
        self,
        username_or_id: str,
        *,
        max_highlight_pages: int = 35,
        use_auth_search: bool = True,
        save: bool = True,
    ) -> dict[str, Any]:
        """Pinpoint exact millisecond account creation timestamp, earliest/first tweet, and fake-old-account flags."""
        cleaned = (username_or_id or "").strip()
        if not cleaned:
            raise ProviderError("请提供 @用户名、主页链接或纯数字 User ID")
        target = cleaned if cleaned.isdigit() else parse_username(cleaned)
        if not target:
            raise ProviderError(f"无法解析目标用户: {username_or_id}")
        gql = self.router.graphql_provider()
        res = await gql.get_account_archeology(
            target,
            max_highlight_pages=max(1, min(int(max_highlight_pages or 35), 120)),
            use_auth_search=use_auth_search,
        )
        if save and res.get("earliest_tweet") and isinstance(res["earliest_tweet"], dict):
            try:
                tw = TweetRecord(**res["earliest_tweet"])
                self.storage.upsert_tweets([tw], extra_tags=["archeology:earliest_tweet", f"user:{res['username'].lower()}"])
            except Exception:
                pass
        return {"ok": True, "provider_used": gql.name, **res}

    async def search_users(
        self,
        query: str,
        *,
        limit: int = 20,
        save: bool = True,
    ) -> dict[str, Any]:
        """Search creator accounts by keyword, niche, or handle prefix (Auth People+Typeahead or Guest hybrid fallback)."""
        q = (query or "").strip()
        if not q:
            raise ProviderError("搜索博主的关键词不能为空")

        gql = self.router.graphql_provider()
        warnings: list[str] = []
        profiles = []
        provider_used = "x_graphql"

        if gql.has_auth_cookies():
            profiles = await gql.search_users_native(q, limit=limit)
        else:
            provider_used = "x_graphql+public"
            seen_handles: set[str] = set()

            # 1. If query looks like a single handle/token, try direct guest lookup first
            cand_handle = parse_username(q)
            if cand_handle and " " not in cand_handle and len(cand_handle) <= 20:
                try:
                    exact = await gql.get_user_profile(cand_handle)
                    if exact and exact.username:
                        seen_handles.add(exact.username.lower())
                        profiles.append(exact)
                except Exception:
                    pass

            # 2. Discover active creators posting on this topic via public search + hydrate full profiles via guest GraphQL
            try:
                pub_tweets = await self.router.get("public").search(
                    SearchSpec(query=q, limit=max(limit, 15), sort="top", provider="public")
                )
                candidate_handles: list[str] = []
                for tw in pub_tweets:
                    if tw.author_username and tw.author_username.lower() not in seen_handles:
                        seen_handles.add(tw.author_username.lower())
                        candidate_handles.append(tw.author_username)
                for h in candidate_handles[:limit]:
                    try:
                        p = await gql.get_user_profile(h)
                        if p:
                            profiles.append(p)
                    except Exception:
                        continue
            except Exception as exc:
                warnings.append(f"公开索引发现博主部分受限: {exc}")

            profiles.sort(key=lambda u: u.followers_count, reverse=True)
            warnings.append(
                "当前为免登录模式：已通过精确账号探测 + 话题热门推文作者聚合出相关博主档案；"
                "配置 x_auth_token+x_ct0 后将自动切换为 X 原生 People + Typeahead 全站搜人接口。"
            )

        if save:
            for p in profiles:
                self.storage.upsert_author(p)

        return {
            "ok": True,
            "query": q,
            "provider_used": provider_used,
            "count": len(profiles[:limit]),
            "warnings": warnings,
            "users": [p.model_dump(exclude={"raw"}) for p in profiles[:limit]],
        }

    async def trending(
        self,
        *,
        limit: int = 25,
        search_tab: bool = False,
        save: bool = True,
        tags: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Fetch live global trending posts on X (works without login via native x_graphql!)."""
        started = utc_now_iso()
        gql = self.router.graphql_provider()
        tweets = await gql.get_trending(limit=limit, search_tab=search_tab)
        new_cnt, upd_cnt = (0, 0)
        if save and tweets:
            merged_tags = list(dict.fromkeys([*(tags or []), "trending"]))
            new_cnt, upd_cnt = self.storage.upsert_tweets(tweets, extra_tags=merged_tags)
        self.storage.record_run(
            run_type="trending",
            target="global_trending_search" if search_tab else "global_trending",
            provider_used=gql.name,
            fetched_count=len(tweets),
            stored_new=new_cnt,
            stored_updated=upd_cnt,
            status="ok",
            started_at=started,
        )
        return {
            "ok": True,
            "provider_used": gql.name,
            "count": len(tweets),
            "stored_new": new_cnt,
            "stored_updated": upd_cnt,
            "tweets": [t.compact_dict() for t in tweets],
        }

    async def community_tweets(
        self,
        community_id: str,
        *,
        limit: int = 20,
        mode: str = "latest",
        include_info: bool = True,
        save: bool = True,
        tags: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Fetch posts & metadata/rules from a public X Community (`latest`, `ranked` top posts, or `media` demo videos)."""
        m = parse_list_id(community_id)  # extracts numeric ID from URL or raw digits
        if not m:
            raise ProviderError(f"无效的 Community ID 或链接: {community_id}")
        norm_mode = mode if mode in {"latest", "ranked", "media"} else "latest"
        started = utc_now_iso()
        gql = self.router.graphql_provider()
        comm_info = await gql.get_community_info(m) if include_info else None
        tweets = await gql.get_community_tweets(m, limit=limit, mode=norm_mode)  # type: ignore[arg-type]
        new_cnt, upd_cnt = (0, 0)
        if save and tweets:
            merged_tags = list(dict.fromkeys([*(tags or []), f"community:{m}", f"community_mode:{norm_mode}"]))
            new_cnt, upd_cnt = self.storage.upsert_tweets(tweets, extra_tags=merged_tags)
        self.storage.record_run(
            run_type="community",
            target=f"{m}:{norm_mode}",
            provider_used=gql.name,
            fetched_count=len(tweets),
            stored_new=new_cnt,
            stored_updated=upd_cnt,
            status="ok",
            started_at=started,
        )
        return {
            "ok": True,
            "community_id": m,
            "mode": norm_mode,
            "community_info": comm_info,
            "provider_used": gql.name,
            "count": len(tweets),
            "stored_new": new_cnt,
            "stored_updated": upd_cnt,
            "tweets": [t.compact_dict() for t in tweets],
        }

    async def bookmarks(
        self,
        *,
        query: str = "",
        limit: int = 30,
        save: bool = True,
        tags: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Sync or search personal X Bookmarks into the local SQLite FTS5 knowledge base."""
        started = utc_now_iso()
        gql = self.router.graphql_provider()
        tweets = await gql.get_bookmarks(query=query, limit=limit)
        new_cnt, upd_cnt = (0, 0)
        if save and tweets:
            merged_tags = list(dict.fromkeys([*(tags or []), "bookmark"]))
            new_cnt, upd_cnt = self.storage.upsert_tweets(tweets, extra_tags=merged_tags)
        self.storage.record_run(
            run_type="bookmarks",
            target=query or "all",
            provider_used=gql.name,
            fetched_count=len(tweets),
            stored_new=new_cnt,
            stored_updated=upd_cnt,
            status="ok",
            started_at=started,
        )
        return {
            "ok": True,
            "query": query,
            "provider_used": gql.name,
            "count": len(tweets),
            "stored_new": new_cnt,
            "stored_updated": upd_cnt,
            "tweets": [t.compact_dict() for t in tweets],
        }

    # ---------- Full Table Parity Operations (Auth & Raw GraphQL) ----------

    async def home_timeline(
        self,
        *,
        mode: str = "for_you",
        limit: int = 20,
        cursor: Optional[str] = None,
        save: bool = True,
    ) -> dict[str, Any]:
        gql = self.router.graphql_provider()
        tweets, cursors = await gql.get_home_timeline(mode=mode, limit=limit, cursor=cursor)
        new_cnt, upd_cnt = self.storage.upsert_tweets(tweets, extra_tags=["home"]) if (save and tweets) else (0, 0)
        return {
            "ok": True,
            "mode": mode,
            "provider_used": gql.name,
            "count": len(tweets),
            "stored_new": new_cnt,
            "stored_updated": upd_cnt,
            "cursors": cursors,
            "tweets": [t.compact_dict() for t in tweets],
        }

    async def followers(self, username: str, *, limit: int = 20, cursor: Optional[str] = None, save: bool = True) -> dict[str, Any]:
        handle = parse_username(username)
        gql = self.router.graphql_provider()
        users, cursors = await gql.get_followers(handle, limit=limit, cursor=cursor)
        if save:
            for u in users:
                self.storage.upsert_author(u)
        return {
            "ok": True,
            "username": handle,
            "count": len(users),
            "cursors": cursors,
            "users": [u.model_dump(exclude={"raw"}) for u in users],
        }

    async def following(self, username: str, *, limit: int = 20, cursor: Optional[str] = None, save: bool = True) -> dict[str, Any]:
        handle = parse_username(username)
        gql = self.router.graphql_provider()
        users, cursors = await gql.get_following(handle, limit=limit, cursor=cursor)
        if save:
            for u in users:
                self.storage.upsert_author(u)
        return {
            "ok": True,
            "username": handle,
            "count": len(users),
            "cursors": cursors,
            "users": [u.model_dump(exclude={"raw"}) for u in users],
        }

    async def likes(self, user_id: str, *, limit: int = 20, cursor: Optional[str] = None, save: bool = True) -> dict[str, Any]:
        uid = user_id.strip()
        if not uid.isdigit():
            prof = await self.router.graphql_provider().get_user_profile(parse_username(uid))
            uid = prof.user_id if prof else uid
        gql = self.router.graphql_provider()
        tweets, cursors = await gql.get_likes(uid, limit=limit, cursor=cursor)
        new_cnt, upd_cnt = self.storage.upsert_tweets(tweets, extra_tags=[f"likes:{uid}"]) if (save and tweets) else (0, 0)
        return {
            "ok": True,
            "user_id": uid,
            "count": len(tweets),
            "stored_new": new_cnt,
            "stored_updated": upd_cnt,
            "cursors": cursors,
            "tweets": [t.compact_dict() for t in tweets],
        }

    async def notifications(self, *, timeline_type: str = "All", limit: int = 20, cursor: Optional[str] = None) -> dict[str, Any]:
        gql = self.router.graphql_provider()
        res = await gql.get_notifications(timeline_type=timeline_type, limit=limit, cursor=cursor)
        return {"ok": True, "type": timeline_type, **res}

    async def explore(self) -> dict[str, Any]:
        gql = self.router.graphql_provider()
        res = await gql.get_explore()
        return {"ok": True, **res}

    async def raw_query(self, operation: str, variables: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        gql = self.router.graphql_provider()
        data = await gql.raw_query(operation, variables)
        return {"ok": True, "operation": operation, "data": data}

    async def get_tweet(
        self,
        url_or_id: str,
        *,
        provider: str = "auto",
        save: bool = True,
        tags: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        username, tid = parse_tweet_ref(url_or_id)
        if not tid:
            raise ProviderError(f"无法从 '{url_or_id}' 解析出有效的 Tweet ID")
        tweet, provider_used, chain, warnings = await self.router.get_tweet(
            tid,
            username=username,
            provider=provider,
        )
        if not tweet:
            raise ProviderError(f"未找到推文 {tid}")
        new_cnt, upd_cnt = (0, 0)
        if save:
            new_cnt, upd_cnt = self.storage.upsert_tweets([tweet], extra_tags=tags)
        return {
            "ok": True,
            "provider_used": provider_used,
            "fallback_chain": chain,
            "stored_new": new_cnt,
            "stored_updated": upd_cnt,
            "warnings": warnings,
            "tweet": tweet.compact_dict(),
        }

    async def get_thread(
        self,
        url_or_id: str,
        *,
        max_replies: int = 30,
        provider: str = "auto",
        save: bool = True,
        export_markdown: bool = False,
        tags: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        username, tid = parse_tweet_ref(url_or_id)
        if not tid:
            raise ProviderError(f"无法从 '{url_or_id}' 解析出有效的 Tweet ID")
        started = utc_now_iso()
        try:
            result, provider_used, chain, warnings = await self.router.get_thread(
                tid,
                username=username,
                max_replies=max_replies,
                provider=provider,
            )
            all_warnings = list(dict.fromkeys([*warnings, *result.warnings]))
            result.warnings = all_warnings

            all_tweets: list[TweetRecord] = []
            seen_ids: set[str] = set()
            for tw in result.thread_tweets + result.replies:
                if tw.tweet_id not in seen_ids:
                    seen_ids.add(tw.tweet_id)
                    all_tweets.append(tw)

            new_cnt, upd_cnt = (0, 0)
            if save and all_tweets:
                merged_tags = list(dict.fromkeys([*(tags or []), f"thread:{result.root_tweet_id}"]))
                new_cnt, upd_cnt = self.storage.upsert_tweets(all_tweets, extra_tags=merged_tags)

            export_path = None
            if export_markdown:
                md = render_thread_markdown(result)
                author_label = result.focus_tweet.author_username if result.focus_tweet else result.root_tweet_id
                export_path = str(write_export_markdown(self.config.exports_dir(), f"thread-{author_label}", md))

            self.storage.record_run(
                run_type="thread",
                target=tid,
                provider_used=provider_used,
                fetched_count=len(all_tweets),
                stored_new=new_cnt,
                stored_updated=upd_cnt,
                status="ok",
                started_at=started,
            )
            return {
                "ok": True,
                "root_tweet_id": result.root_tweet_id,
                "provider_used": provider_used,
                "fallback_chain": chain,
                "thread_count": len(result.thread_tweets),
                "replies_count": len(result.replies),
                "stored_new": new_cnt,
                "stored_updated": upd_cnt,
                "export_path": export_path,
                "warnings": all_warnings,
                "thread_tweets": [t.compact_dict() for t in result.thread_tweets],
                "replies": [t.compact_dict() for t in result.replies],
            }
        except Exception as exc:
            self.storage.record_run(
                run_type="thread",
                target=tid,
                provider_used=provider,
                fetched_count=0,
                stored_new=0,
                stored_updated=0,
                status="error",
                error=str(exc),
                started_at=started,
            )
            raise

    async def list_tweets(
        self,
        list_url_or_id: str,
        *,
        limit: int = 30,
        provider: str = "auto",
        save: bool = True,
        tags: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        lid = parse_list_id(list_url_or_id)
        if not lid:
            raise ProviderError(f"无效的 List ID 或链接: {list_url_or_id}")
        started = utc_now_iso()
        try:
            tweets, provider_used, chain, warnings = await self.router.get_list_tweets(
                lid,
                limit=limit,
                provider=provider,
            )
            new_cnt, upd_cnt = (0, 0)
            if save and tweets:
                merged_tags = list(dict.fromkeys([*(tags or []), f"list:{lid}"]))
                new_cnt, upd_cnt = self.storage.upsert_tweets(tweets, extra_tags=merged_tags)
            self.storage.record_run(
                run_type="list",
                target=lid,
                provider_used=provider_used,
                fetched_count=len(tweets),
                stored_new=new_cnt,
                stored_updated=upd_cnt,
                status="ok",
                started_at=started,
            )
            return {
                "ok": True,
                "list_id": lid,
                "provider_used": provider_used,
                "fallback_chain": chain,
                "count": len(tweets),
                "stored_new": new_cnt,
                "stored_updated": upd_cnt,
                "warnings": warnings,
                "tweets": [t.compact_dict() for t in tweets],
            }
        except Exception as exc:
            self.storage.record_run(
                run_type="list",
                target=lid,
                provider_used=provider,
                fetched_count=0,
                stored_new=0,
                stored_updated=0,
                status="error",
                error=str(exc),
                started_at=started,
            )
            raise

    # ---------- Watchlist ----------

    def list_watches(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        return [w.model_dump() for w in self.storage.list_watch_targets(enabled_only=enabled_only)]

    def add_watch(
        self,
        *,
        target_type: str,
        value: str,
        label: str = "",
        provider_override: str = "auto",
        interval_minutes: int = 60,
        tags: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        ttype = target_type.strip().lower()
        if ttype not in {"user", "list", "search"}:
            raise ProviderError("target_type 必须是 'user'、'list' 或 'search'")
        normalized_val = value.strip()
        if ttype == "user":
            normalized_val = parse_username(normalized_val)
        elif ttype == "list":
            normalized_val = parse_list_id(normalized_val)
        if not normalized_val:
            raise ProviderError("监控目标值不能为空")
        created = self.storage.add_watch_target(
            WatchTarget(
                target_type=ttype,  # type: ignore[arg-type]
                value=normalized_val,
                label=label or normalized_val,
                provider_override=provider_override or "auto",
                interval_minutes=max(5, int(interval_minutes or 60)),
                tags=[t.strip() for t in (tags or []) if t and t.strip()],
            )
        )
        return {"ok": True, "watch": created.model_dump()}

    def toggle_watch(self, watch_id: int, enabled: bool) -> dict[str, Any]:
        ok = self.storage.toggle_watch_target(watch_id, enabled)
        return {"ok": ok, "watch_id": watch_id, "enabled": enabled}

    def delete_watch(self, watch_id: int) -> dict[str, Any]:
        ok = self.storage.delete_watch_target(watch_id)
        return {"ok": ok, "watch_id": watch_id}

    async def sync_watchlist(
        self,
        *,
        watch_id: Optional[int] = None,
        limit_per_target: int = 20,
    ) -> dict[str, Any]:
        targets = self.storage.list_watch_targets(enabled_only=(watch_id is None))
        if watch_id is not None:
            targets = [t for t in targets if t.id == watch_id]
        if not targets:
            return {"ok": True, "synced": 0, "total_new": 0, "total_updated": 0, "results": []}

        results: list[dict[str, Any]] = []
        total_new = 0
        total_updated = 0

        for target in targets:
            assert target.id is not None
            watch_tags = list(dict.fromkeys([*target.tags, f"watch:{target.label or target.value}"]))
            try:
                if target.target_type == "user":
                    res = await self.user_timeline(
                        target.value,
                        limit=limit_per_target,
                        provider=target.provider_override,
                        save=True,
                        tags=watch_tags,
                    )
                elif target.target_type == "list":
                    res = await self.list_tweets(
                        target.value,
                        limit=limit_per_target,
                        provider=target.provider_override,
                        save=True,
                        tags=watch_tags,
                    )
                else:
                    res = await self.search(
                        SearchSpec(
                            query=target.value,
                            limit=limit_per_target,
                            sort="latest",
                            provider=target.provider_override,
                        ),
                        save=True,
                        tags=watch_tags,
                    )
                n_new = int(res.get("stored_new", 0))
                n_upd = int(res.get("stored_updated", 0))
                total_new += n_new
                total_updated += n_upd
                status_msg = f"ok ({res.get('provider_used')}: +{n_new} new, {n_upd} updated)"
                self.storage.mark_watch_synced(target.id, status_msg)
                results.append(
                    {
                        "watch_id": target.id,
                        "type": target.target_type,
                        "value": target.value,
                        "ok": True,
                        "provider_used": res.get("provider_used"),
                        "fetched": res.get("count", 0),
                        "stored_new": n_new,
                        "stored_updated": n_upd,
                    }
                )
            except Exception as exc:
                err_msg = f"error: {exc}"
                self.storage.mark_watch_synced(target.id, err_msg)
                results.append(
                    {
                        "watch_id": target.id,
                        "type": target.target_type,
                        "value": target.value,
                        "ok": False,
                        "error": str(exc),
                    }
                )

        return {
            "ok": True,
            "synced": len(results),
            "total_new": total_new,
            "total_updated": total_updated,
            "results": results,
        }

    # ---------- Local Knowledge Base & Digest ----------

    def kb_search(
        self,
        *,
        query: str = "",
        author: str = "",
        tag: str = "",
        min_likes: Optional[int] = None,
        since: str = "",
        until: str = "",
        sort: str = "latest",
        limit: int = 30,
        offset: int = 0,
    ) -> dict[str, Any]:
        tweets = self.storage.search_local(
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
        return {
            "ok": True,
            "count": len(tweets),
            "tweets": [t.compact_dict() for t in tweets],
        }

    def kb_annotate(
        self,
        tweet_id: str,
        *,
        tags: Optional[list[str]] = None,
        notes: Optional[str] = None,
    ) -> dict[str, Any]:
        _, parsed_id = parse_tweet_ref(tweet_id)
        tid = parsed_id or tweet_id.strip()
        updated = self.storage.update_tweet_annotation(tid, tags=tags, notes=notes)
        if not updated:
            raise ProviderError(f"本地知识库中未找到推文 {tid}")
        return {"ok": True, "tweet": updated.compact_dict()}

    async def export_digest(
        self,
        *,
        title: str = "X.com 信息情报简报",
        query: str = "",
        author: str = "",
        tag: str = "",
        min_likes: Optional[int] = None,
        since: str = "",
        until: str = "",
        sort: str = "likes",
        limit: int = 30,
        use_llm: bool = False,
        llm_instruction: str = "",
        write_file: bool = True,
    ) -> dict[str, Any]:
        tweets = self.storage.search_local(
            query=query,
            author=author,
            tag=tag,
            min_likes=min_likes,
            since=since,
            until=until,
            sort=sort,
            limit=limit,
        )
        summary_text = ""
        llm_used = False
        if use_llm and tweets:
            maybe_summary = await summarize_with_llm(self.config, title, tweets, instruction=llm_instruction)
            if maybe_summary:
                summary_text = maybe_summary
                llm_used = True

        md = render_tweets_markdown(
            title,
            tweets,
            summary_text=summary_text,
            query_meta={
                "query": query,
                "author": author,
                "tag": tag,
                "min_likes": min_likes,
                "since": since,
                "until": until,
            },
        )
        export_path = None
        if write_file:
            export_path = str(write_export_markdown(self.config.exports_dir(), title, md))

        return {
            "ok": True,
            "title": title,
            "count": len(tweets),
            "llm_used": llm_used,
            "export_path": export_path,
            "markdown": md,
        }

    # ---------- Anti-Bubble 5-Layer Radar & CN/JP Cross-Market Arbitrage ----------

    async def radar_scan(
        self,
        *,
        target_market: str = "both",
        mode: str = "fast",
        layers: Optional[list[str]] = None,
        hours_window: int = 24,
        min_likes_en: int = 200,
        min_likes_jp: int = 100,
        min_likes_cn: int = 40,
        custom_keywords: Optional[list[str]] = None,
        check_arbitrage: bool = True,
        auto_discover_pools: bool = True,
        limit: int = 20,
    ) -> dict[str, Any]:
        return await self.radar.scan(
            target_market=target_market,
            mode=mode,
            layers=layers,
            hours_window=hours_window,
            min_likes_en=min_likes_en,
            min_likes_jp=min_likes_jp,
            min_likes_cn=min_likes_cn,
            custom_keywords=custom_keywords,
            check_arbitrage=check_arbitrage,
            auto_discover_pools=auto_discover_pools,
            limit=limit,
        )

    async def arbitrage_check(
        self,
        *,
        tweet_url_or_id: str = "",
        topic_query: str = "",
        hours_window: int = 36,
    ) -> dict[str, Any]:
        return await self.radar.check_topic_arbitrage(
            tweet_url_or_id=tweet_url_or_id,
            topic_query=topic_query,
            hours_window=hours_window,
        )

    async def discover_pools(
        self,
        *,
        action: str = "list",
        market: str = "all",
        status: str = "all",
        query: str = "",
        username: str = "",
        min_likes: int = 120,
        limit: int = 25,
    ) -> dict[str, Any]:
        act = (action or "list").strip().lower()
        if act == "list":
            pools = self.storage.list_discovered_pools(market=market, status=status, limit=limit)
            return {"ok": True, "action": "list", "count": len(pools), "pools": pools}

        if act == "promote":
            uname = parse_username(username)
            if not uname:
                raise ProviderError("promote 操作需要传入要转正的 username")
            updated = self.storage.update_discovered_pool_status(uname, "promoted")
            watch_res = self.add_watch(
                target_type="user",
                value=uname,
                label=f"[破圈发现] @{uname}",
                tags=["promoted_pool", f"market:{(updated or {}).get('market', market or 'all')}"],
            )
            return {"ok": True, "action": "promote", "pool": updated, "watch": watch_res.get("watch")}

        if act == "dismiss":
            uname = parse_username(username)
            if not uname:
                raise ProviderError("dismiss 操作需要传入 username")
            updated = self.storage.update_discovered_pool_status(uname, "dismissed")
            return {"ok": True, "action": "dismiss", "pool": updated}

        if act == "probe":
            # Active zero-prior probe: search wild high-engagement posts & strictly filter OUT all known watchlist/seed accounts
            known = self.radar._known_handles_set()
            lang = "ja" if market == "jp" else ("zh" if market == "cn" else ("en" if market == "en" else ""))
            base_q = query.strip() or (
                "(AI OR 生成AI OR プロンプト OR 個人開発 OR エージェント)"
                if market == "jp"
                else (
                    "(AI OR 提示词 OR 开源 OR 额度 OR Agent OR MCP)"
                    if market == "cn"
                    else "(AI OR LLM OR agent OR MCP OR open-source OR prompt)"
                )
            )
            res = await self.search(
                SearchSpec(
                    query=base_q,
                    lang=lang,
                    min_likes=max(20, int(min_likes or 120)),
                    exclude_retweets=True,
                    exclude_replies=True,
                    sort="top",
                    limit=min(60, max(20, limit * 2)),
                ),
                save=True,
                tags=["radar:wild_probe"],
            )
            discovered: list[dict[str, Any]] = []
            for raw_tw in res.get("tweets") or []:
                tw = TweetRecord(**raw_tw)
                if not tw.author_username or tw.author_username.lower() in known:
                    continue
                sig = analyze_tweet_signals(tw, known_handles=known)
                rec = self.storage.upsert_discovered_pool(
                    username=tw.author_username,
                    display_name=tw.author_name,
                    followers_count=tw.author_followers,
                    market=sig["market"],
                    discovery_reason=f"主动破圈探针 ({base_q[:40]}) | 撬动比 {sig['outlier_ratio']}x",
                    sample_tweet_id=tw.tweet_id,
                    sample_tweet_url=tw.url,
                    sample_text=(tw.text or "")[:240],
                    sample_likes=int(tw.metrics.likes or 0),
                    sample_views=int(tw.metrics.views or 0),
                    outlier_ratio=float(sig["outlier_ratio"]),
                    quoted_by_count=0,
                )
                discovered.append(rec)
            discovered.sort(key=lambda x: (x["outlier_ratio"], x["sample_likes"]), reverse=True)
            return {
                "ok": True,
                "action": "probe",
                "query": base_q,
                "market": market,
                "newly_discovered_count": len(discovered[:limit]),
                "pools": discovered[:limit],
            }

        raise ProviderError(f"不支持的 discover_pools action: {action}")

    def seed_packs(
        self,
        *,
        action: str = "list",
        packs: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        act = (action or "list").strip().lower()
        selected_keys = [k for k in (packs or list(SEED_PACKS.keys())) if k in SEED_PACKS]
        if act == "list":
            summary = {
                k: {
                    "title": SEED_PACKS[k]["title"],
                    "market": SEED_PACKS[k]["market"],
                    "accounts_count": len(SEED_PACKS[k].get("accounts") or []),
                    "searches_count": len(SEED_PACKS[k].get("searches") or []),
                    "communities_count": len(SEED_PACKS[k].get("communities") or []),
                    "accounts": SEED_PACKS[k].get("accounts") or [],
                    "searches": SEED_PACKS[k].get("searches") or [],
                    "communities": SEED_PACKS[k].get("communities") or [],
                }
                for k in selected_keys
            }
            return {"ok": True, "action": "list", "packs": summary}

        if act == "install":
            installed_users = 0
            installed_searches = 0
            for k in selected_keys:
                pack = SEED_PACKS[k]
                mkt = pack["market"]
                for acc in pack.get("accounts") or []:
                    self.add_watch(
                        target_type="user",
                        value=acc["username"],
                        label=acc.get("label") or acc["username"],
                        tags=[f"seed:{k}", f"market:{mkt}"],
                    )
                    installed_users += 1
                for sq in pack.get("searches") or []:
                    self.add_watch(
                        target_type="search",
                        value=sq["query"],
                        label=sq["label"],
                        tags=[f"seed:{k}", *(sq.get("tags") or [])],
                    )
                    installed_searches += 1
            return {
                "ok": True,
                "action": "install",
                "installed_packs": selected_keys,
                "installed_user_watches": installed_users,
                "installed_search_watches": installed_searches,
            }

        raise ProviderError(f"不支持的 seed_packs action: {action}")
