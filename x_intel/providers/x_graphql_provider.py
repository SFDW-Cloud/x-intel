"""Native pure-HTTP X.com Web GraphQL provider powered by `xrev/x_graphql.py`.

Zero browser rendering overhead for reading data:
- Without cookies (Guest Token mode): natively handles single tweets, X Articles, full `TweetDetail`
  threads + HighQuality top replies, `@username` profiles, numeric `user_id` reverse lookup,
  global live trending posts, and public community timelines!
- With `x_auth_token` + `x_ct0` (or saved `x_cookies.json`): unlocks full `SearchByRawQuery`
  (Top / Latest / People / Media), `globalSearchTypeaheadQuery`, segmented user timelines
  (`originals`, `highlights`, `articles`, `photos`, `videos`), X Lists, Retweeters, and Bookmarks,
  with automatic on-demand sub-millisecond `x-client-transaction-id` signing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, Optional

from ..config import AppConfig
from ..graphql_client import ASSETS_DIR as BUNDLED_XREV_ASSETS, XGraphQLClient
from ..models import (
    AuthorProfile,
    MediaItem,
    ProviderHealth,
    SearchSpec,
    ThreadResult,
    TweetMetrics,
    TweetRecord,
)
from ..query_builder import (
    apply_local_filters,
    build_web_search_query,
    parse_list_id,
    parse_username,
)
from .base import (
    BaseProvider,
    ProviderAuthRequiredError,
    ProviderError,
    ProviderNotConfiguredError,
)


class XGraphQLProvider(BaseProvider):
    name = "x_graphql"
    display_name = "X Native Web GraphQL (内置纯 HTTP 极速引擎 + 多号池支持)"
    requires_key = False

    def __init__(self, config: AppConfig) -> None:
        super().__init__(config)
        self._client: Optional[XGraphQLClient] = None
        self._client_sig: Optional[str] = None

    def _resolve_account_pool(self) -> list[dict[str, str]]:
        pool: list[dict[str, str]] = []
        seen: set[str] = set()

        for item in self.config.cookie_pool or []:
            if isinstance(item, dict):
                tok = str(item.get("auth_token") or "").strip()
                if tok and tok not in seen:
                    seen.add(tok)
                    pool.append(
                        {
                            "label": str(item.get("label") or f"pool_{len(pool)+1}"),
                            "auth_token": tok,
                            "ct0": str(item.get("ct0") or "").strip(),
                        }
                    )

        auth_tok = self.config.x_auth_token.strip()
        ct0_tok = self.config.x_ct0.strip()
        if auth_tok and auth_tok not in seen:
            seen.add(auth_tok)
            pool.append({"label": "primary", "auth_token": auth_tok, "ct0": ct0_tok})

        cfile = self.config.resolved_browser_profile_dir() / "x_cookies.json"
        if cfile.is_file():
            try:
                items = json.loads(cfile.read_text(encoding="utf-8"))
                file_auth, file_ct0 = "", ""
                if isinstance(items, list):
                    for c in items:
                        if isinstance(c, dict):
                            if c.get("name") == "auth_token" and c.get("value") and not file_auth:
                                file_auth = str(c["value"])
                            elif c.get("name") == "ct0" and c.get("value") and not file_ct0:
                                file_ct0 = str(c["value"])
                if file_auth and file_auth not in seen:
                    seen.add(file_auth)
                    pool.append({"label": "browser_saved", "auth_token": file_auth, "ct0": file_ct0})
            except Exception:
                pass
        return pool

    def _resolved_assets_dir(self) -> Path:
        if self.config.xrev_dir.strip():
            custom = Path(self.config.xrev_dir.strip()) / "assets"
            if (custom / "pv_map.json").is_file():
                return custom
        return BUNDLED_XREV_ASSETS

    def _engine_ready(self) -> bool:
        return (self._resolved_assets_dir() / "pv_map.json").is_file()

    def _get_client(self) -> XGraphQLClient:
        if not self._engine_ready():
            raise ProviderNotConfiguredError("内置 xrev_assets/pv_map.json 未找到")
        pool = self._resolve_account_pool()
        proxy = self.config.resolved_proxy() or "none"
        assets_dir = self._resolved_assets_dir()
        sig = json.dumps({"assets": str(assets_dir), "pool": pool, "proxy": proxy}, sort_keys=True)
        if self._client is None or self._client_sig != sig:
            self._client = XGraphQLClient(
                cookie_pool=pool,
                proxy=proxy,
                txid_mode="on_demand",
                timeout=self.config.request_timeout_seconds,
                assets_dir=assets_dir,
                cache_dir=self.config.resolved_data_dir() / "xrev_cache",
            )
            self._client_sig = sig
        return self._client

    def has_auth_cookies(self) -> bool:
        return len(self._resolve_account_pool()) > 0

    def health(self) -> ProviderHealth:
        ready = self._engine_ready()
        pool = self._resolve_account_pool()
        has_auth = len(pool) > 0
        if not ready:
            detail = "未找到内置 pv_map.json"
        elif has_auth:
            detail = (
                f"纯 HTTP 登录态已激活（号池账号数: {len(pool)}）：全站搜索、搜博主(People)、分栏时间线、"
                "List、书签、热榜、数字ID反查与 429 自动切号全部就绪"
            )
        else:
            detail = (
                "纯 HTTP 匿名 Guest Token 模式开箱即用：免 Key 直连单推文、X 长文、完整对话树+高赞评论、"
                "博主资料、近期原创/高光推文、纯数字 User ID 反查与全球实时热榜（填入 auth_token 或 cookie_pool 可解锁全站搜索与无限翻页）"
            )
        return ProviderHealth(
            name=self.name,
            display_name=self.display_name,
            configured=ready,
            available=ready,
            requires_key=False,
            supports_search=has_auth,
            supports_user_timeline=True,
            supports_thread_replies=True,
            supports_list=has_auth,
            detail=detail,
        )

    def _to_author(self, raw: Optional[dict[str, Any]]) -> Optional[AuthorProfile]:
        if not raw or not isinstance(raw, dict):
            return None
        return AuthorProfile(
            user_id=str(raw.get("user_id") or ""),
            username=str(raw.get("username") or ""),
            display_name=str(raw.get("display_name") or ""),
            description=str(raw.get("description") or ""),
            followers_count=int(raw.get("followers_count") or 0),
            following_count=int(raw.get("following_count") or 0),
            tweet_count=int(raw.get("tweet_count") or 0),
            verified=bool(raw.get("verified")),
            verified_type=str(raw.get("verified_type") or ""),
            protected=bool(raw.get("protected")),
            avatar_url=str(raw.get("avatar_url") or ""),
            banner_url=str(raw.get("banner_url") or ""),
            website=str(raw.get("website") or ""),
            location=str(raw.get("location") or ""),
            created_at=str(raw.get("created_at") or ""),
            profile_url=str(raw.get("profile_url") or ""),
            pinned_tweet_id=str(raw.get("pinned_tweet_id") or ""),
            source_provider=self.name,
            raw=raw,
        )

    def _to_tweet(self, d: dict[str, Any]) -> TweetRecord:
        m = d.get("metrics") or {}
        media = [MediaItem(**it) for it in (d.get("media") or []) if isinstance(it, dict)]
        return TweetRecord(
            tweet_id=str(d["tweet_id"]),
            url=str(d.get("url") or ""),
            text=str(d.get("text") or ""),
            author_username=str(d.get("author_username") or ""),
            author_name=str(d.get("author_name") or ""),
            author_id=str(d.get("author_id") or ""),
            author_followers=int(d.get("author_followers") or 0),
            author_verified=bool(d.get("author_verified")),
            author_avatar=str(d.get("author_avatar") or ""),
            created_at=str(d.get("created_at") or ""),
            created_timestamp=int(d.get("created_timestamp") or 0),
            lang=str(d.get("lang") or ""),
            conversation_id=str(d.get("conversation_id") or d["tweet_id"]),
            in_reply_to_tweet_id=str(d.get("in_reply_to_tweet_id") or ""),
            in_reply_to_username=str(d.get("in_reply_to_username") or ""),
            is_retweet=bool(d.get("is_retweet")),
            is_quote=bool(d.get("is_quote")),
            is_reply=bool(d.get("is_reply")),
            is_article=bool(d.get("is_article")),
            article_title=str(d.get("article_title") or ""),
            metrics=TweetMetrics(
                likes=int(m.get("likes") or 0),
                retweets=int(m.get("retweets") or 0),
                replies=int(m.get("replies") or 0),
                quotes=int(m.get("quotes") or 0),
                bookmarks=int(m.get("bookmarks") or 0),
                views=m.get("views"),
            ),
            hashtags=list(d.get("hashtags") or []),
            mentions=list(d.get("mentions") or []),
            urls=list(d.get("urls") or []),
            media=media,
            quoted_tweet=d.get("quoted_tweet"),
            community_note=d.get("community_note"),
            source_provider=self.name,
            raw=d,
        )

    def _wrap_exc(self, exc: Exception) -> ProviderError:
        cls_name = exc.__class__.__name__
        if cls_name == "XAuthRequiredError":
            return ProviderAuthRequiredError(str(exc))
        return ProviderError(str(exc))

    # ==================== Standard BaseProvider Interface ====================

    async def search(self, spec: SearchSpec) -> list[TweetRecord]:
        if not self.has_auth_cookies():
            raise ProviderNotConfiguredError("x_graphql 搜索需要配置 x_auth_token + x_ct0（未配置时自动降级 public 搜索水合）")
        query = build_web_search_query(spec)
        if not query:
            raise ProviderError("搜索关键词不能为空")
        client = self._get_client()
        product: Literal["Top", "Latest", "Media"] = "Media" if spec.only_media else ("Latest" if spec.sort == "latest" else "Top")
        try:
            items = await client.search_tweets(query, product=product, limit=max(spec.limit, 20))
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        tweets = [self._to_tweet(it) for it in items]
        return apply_local_filters(tweets, spec)

    async def get_user_profile(self, username: str) -> Optional[AuthorProfile]:
        client = self._get_client()
        cleaned = (username or "").strip()
        try:
            if cleaned.isdigit():
                raw = await client.get_user_by_rest_id(cleaned)
            else:
                handle = parse_username(cleaned)
                raw = await client.get_user(handle) if handle else None
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return self._to_author(raw)

    async def get_user_tweets(
        self,
        username: str,
        *,
        limit: int = 20,
        include_replies: bool = False,
        tab: str = "tweets",
        sort_by_likes: bool = False,
    ) -> tuple[Optional[AuthorProfile], list[TweetRecord]]:
        if tab == "articles" and not self.has_auth_cookies():
            raise ProviderNotConfiguredError("UserArticlesTweets 分栏需要登录态 Cookie")
        client = self._get_client()
        cleaned = (username or "").strip()
        profile = await self.get_user_profile(cleaned)
        handle = profile.username if profile and profile.username else parse_username(cleaned)
        if not handle:
            return profile, []
        if not self.has_auth_cookies() and tab == "tweets":
            effective_tab = "originals"
        else:
            effective_tab = tab if tab != "tweets" else ("tweets" if include_replies else "originals")
        try:
            items = await client.get_user_timeline(
                handle,
                tab=effective_tab,
                limit=limit,
                sort_by_most_liked=sort_by_likes,
            )
            if not items and effective_tab == "originals" and self.has_auth_cookies():
                items = await client.get_user_timeline(
                    handle,
                    tab="tweets",
                    limit=limit,
                    sort_by_most_liked=sort_by_likes,
                )
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        tweets = [self._to_tweet(it) for it in items]
        if not include_replies and tab == "tweets":
            tweets = [t for t in tweets if not t.is_reply or (t.in_reply_to_username or "").lower() == handle.lower()]
        return profile, tweets[:limit]

    async def get_tweet(self, tweet_id: str, username: Optional[str] = None) -> Optional[TweetRecord]:
        client = self._get_client()
        try:
            raw = await client.get_tweet(tweet_id)
            if raw and not raw.get("is_article"):
                # Try ArticleByTweetId only if text looks like an article stub
                pass
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return self._to_tweet(raw) if raw else None

    async def get_thread(
        self,
        tweet_id: str,
        *,
        username: Optional[str] = None,
        max_replies: int = 30,
    ) -> ThreadResult:
        client = self._get_client()
        try:
            detail = await client.get_tweet_detail(tweet_id, max_replies=max_replies)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc

        focal_raw = detail.get("focal_tweet")
        if not focal_raw:
            raise ProviderError(f"x_graphql 未找到推文 {tweet_id} 的详情")

        focal = self._to_tweet(focal_raw)
        thread_tweets = [self._to_tweet(it) for it in (detail.get("thread_tweets") or [])]
        replies = [self._to_tweet(it) for it in (detail.get("replies") or [])][:max_replies]
        warnings: list[str] = []
        if not self.has_auth_cookies():
            warnings.append("当前通过原生 GraphQL Guest Token 获取了对话上下文与精选高赞评论；配置 auth_token+ct0 可翻页加载更多深层回复。")

        return ThreadResult(
            root_tweet_id=str(detail.get("root_tweet_id") or focal.tweet_id),
            focus_tweet=focal,
            thread_tweets=thread_tweets,
            replies=replies,
            total_collected=len(thread_tweets) + len(replies),
            provider_used=self.name,
            warnings=warnings,
        )

    async def get_list_tweets(self, list_id: str, *, limit: int = 30) -> list[TweetRecord]:
        if not self.has_auth_cookies():
            raise ProviderNotConfiguredError("x_graphql 拉取 X List 需要配置 x_auth_token + x_ct0")
        client = self._get_client()
        lid = parse_list_id(list_id)
        try:
            items = await client.get_list_tweets(lid, limit=limit)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return [self._to_tweet(it) for it in items][:limit]

    # ==================== Extended Native GraphQL Capabilities ====================

    async def search_users_native(self, query: str, *, limit: int = 20) -> list[AuthorProfile]:
        if not self.has_auth_cookies():
            raise ProviderNotConfiguredError("原生 People/Typeahead 搜人需要 x_auth_token + x_ct0")
        client = self._get_client()
        try:
            people_task = client.search_users(query, limit=limit)
            ta_task = client.typeahead(query)
            import asyncio

            people_raw, ta_res = await asyncio.gather(people_task, ta_task, return_exceptions=True)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc

        merged: list[AuthorProfile] = []
        seen: set[str] = set()
        for bucket in (
            people_raw if isinstance(people_raw, list) else [],
            (ta_res.get("users") or []) if isinstance(ta_res, dict) else [],
        ):
            for u in bucket:
                prof = self._to_author(u)
                if prof and prof.username and prof.username.lower() not in seen:
                    seen.add(prof.username.lower())
                    merged.append(prof)
        return merged[:limit]

    async def get_trending(self, *, limit: int = 25, search_tab: bool = False) -> list[TweetRecord]:
        client = self._get_client()
        try:
            items = await client.get_global_trending(limit=limit, search_tab=search_tab)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return [self._to_tweet(it) for it in items][:limit]

    async def get_community_tweets(self, community_id: str, *, limit: int = 20) -> list[TweetRecord]:
        client = self._get_client()
        try:
            items = await client.get_community_tweets(community_id, limit=limit)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return [self._to_tweet(it) for it in items][:limit]

    async def get_bookmarks(self, *, query: str = "", limit: int = 30) -> list[TweetRecord]:
        if not self.has_auth_cookies():
            raise ProviderNotConfiguredError("拉取或搜索个人 X 书签需要配置 x_auth_token + x_ct0")
        client = self._get_client()
        try:
            items = await client.get_bookmarks(query=query, limit=limit)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return [self._to_tweet(it) for it in items][:limit]

    async def get_home_timeline(
        self,
        *,
        mode: str = "for_you",
        limit: int = 20,
        cursor: Optional[str] = None,
    ) -> tuple[list[TweetRecord], dict[str, str]]:
        if not self.has_auth_cookies():
            raise ProviderNotConfiguredError("x_home_timeline 需要登录态 Cookie (x_auth_token + x_ct0)")
        client = self._get_client()
        try:
            items, cursors = await client.get_home_timeline(
                latest=(mode == "following"),
                limit=limit,
                cursor=cursor,
            )
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return [self._to_tweet(it) for it in items][:limit], cursors

    async def get_followers(
        self,
        screen_name: str,
        *,
        limit: int = 20,
        cursor: Optional[str] = None,
    ) -> tuple[list[AuthorProfile], dict[str, str]]:
        if not self.has_auth_cookies():
            raise ProviderNotConfiguredError("x_followers 需要登录态 Cookie (x_auth_token + x_ct0)")
        client = self._get_client()
        try:
            users, cursors = await client.get_followers_page(screen_name, limit=limit, cursor=cursor)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return [p for u in users if (p := self._to_author(u)) is not None], cursors

    async def get_following(
        self,
        screen_name: str,
        *,
        limit: int = 20,
        cursor: Optional[str] = None,
    ) -> tuple[list[AuthorProfile], dict[str, str]]:
        if not self.has_auth_cookies():
            raise ProviderNotConfiguredError("x_following 需要登录态 Cookie (x_auth_token + x_ct0)")
        client = self._get_client()
        try:
            users, cursors = await client.get_following_page(screen_name, limit=limit, cursor=cursor)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return [p for u in users if (p := self._to_author(u)) is not None], cursors

    async def get_likes(
        self,
        user_id: str,
        *,
        limit: int = 20,
        cursor: Optional[str] = None,
    ) -> tuple[list[TweetRecord], dict[str, str]]:
        if not self.has_auth_cookies():
            raise ProviderNotConfiguredError("x_likes 需要登录态 Cookie (x_auth_token + x_ct0)")
        client = self._get_client()
        try:
            items, cursors = await client.get_likes(user_id, limit=limit, cursor=cursor)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return [self._to_tweet(it) for it in items][:limit], cursors

    async def get_notifications(
        self,
        *,
        timeline_type: str = "All",
        limit: int = 20,
        cursor: Optional[str] = None,
    ) -> dict[str, Any]:
        if not self.has_auth_cookies():
            raise ProviderNotConfiguredError("x_notifications 需要登录态 Cookie (x_auth_token + x_ct0)")
        client = self._get_client()
        try:
            res = await client.get_notifications(timeline_type=timeline_type, limit=limit, cursor=cursor)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return {
            "tweets": [self._to_tweet(it).compact_dict() for it in res.get("tweets") or []],
            "users": [p.model_dump(exclude={"raw"}) for u in res.get("users") or [] if (p := self._to_author(u))],
            "cursors": res.get("cursors") or {},
        }

    async def get_explore(self) -> dict[str, Any]:
        if not self.has_auth_cookies():
            raise ProviderNotConfiguredError("x_explore 需要登录态 Cookie (x_auth_token + x_ct0)；免登录可直接调用 x_trending")
        client = self._get_client()
        try:
            res = await client.get_explore()
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return {
            "tweets": [self._to_tweet(it).compact_dict() for it in res.get("tweets") or []],
            "cursors": res.get("cursors") or {},
            "data_keys": list((res.get("raw") or {}).get("data", {}).keys()),
        }

    async def raw_query(self, operation: str, variables: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        client = self._get_client()
        try:
            return await client.call(operation, variables or {})
        except PermissionError as exc:
            raise ProviderError(str(exc)) from exc
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
