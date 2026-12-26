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

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from typing import Any, Literal, Optional
import urllib.parse

from ..config import AppConfig, save_config_updates
from ..graphql_client import ASSETS_DIR as BUNDLED_XREV_ASSETS, TRACKED_SESSION_COOKIES, XGraphQLClient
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

    def _resolve_account_pool(self) -> list[dict[str, Any]]:
        pool: list[dict[str, Any]] = []
        seen: set[str] = set()

        cfile = self.config.resolved_browser_profile_dir() / "x_cookies.json"
        file_extra: dict[str, str] = {}
        file_auth, file_ct0 = "", ""
        if cfile.is_file():
            try:
                items = json.loads(cfile.read_text(encoding="utf-8"))
                if isinstance(items, list):
                    for c in items:
                        if isinstance(c, dict) and c.get("name") and c.get("value"):
                            cname = str(c["name"])
                            cval = str(c["value"])
                            if cname == "auth_token" and not file_auth:
                                file_auth = cval
                            elif cname == "ct0" and not file_ct0:
                                file_ct0 = cval
                            elif cname in TRACKED_SESSION_COOKIES:
                                file_extra[cname] = cval
            except Exception:
                pass

        for item in self.config.cookie_pool or []:
            if isinstance(item, dict):
                tok = str(item.get("auth_token") or "").strip()
                if tok and tok not in seen:
                    seen.add(tok)
                    extra = dict(file_extra) if tok == file_auth else {}
                    pool.append(
                        {
                            "label": str(item.get("label") or f"pool_{len(pool)+1}"),
                            "auth_token": tok,
                            "ct0": str(item.get("ct0") or (file_ct0 if tok == file_auth else "")).strip(),
                            "extra_cookies": extra,
                            "source": "cookie_pool",
                        }
                    )

        auth_tok = self.config.x_auth_token.strip()
        ct0_tok = self.config.x_ct0.strip()
        if auth_tok and auth_tok not in seen:
            seen.add(auth_tok)
            extra = dict(file_extra) if auth_tok == file_auth else {}
            pool.append(
                {
                    "label": "primary",
                    "auth_token": auth_tok,
                    "ct0": ct0_tok or (file_ct0 if auth_tok == file_auth else ""),
                    "extra_cookies": extra,
                    "source": "config_primary",
                }
            )

        if file_auth and file_auth not in seen:
            seen.add(file_auth)
            pool.append(
                {
                    "label": "browser_saved",
                    "auth_token": file_auth,
                    "ct0": file_ct0,
                    "extra_cookies": dict(file_extra),
                    "source": "x_cookies.json",
                }
            )
        return pool

    def _persist_refreshed_cookies(self, acc: dict[str, Any], updates: list[dict[str, Any]]) -> None:
        """Atomically persist rotated `ct0`/`twid`/`att` & rolling `Expires` back to `x_cookies.json` and `config.json`."""
        if not updates:
            return
        profile_dir = self.config.resolved_browser_profile_dir()
        profile_dir.mkdir(parents=True, exist_ok=True)
        cfile = profile_dir / "x_cookies.json"

        existing: list[dict[str, Any]] = []
        if cfile.is_file():
            try:
                raw = json.loads(cfile.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    existing = [c for c in raw if isinstance(c, dict) and c.get("name")]
            except Exception:
                existing = []

        file_auth = next((str(c.get("value") or "") for c in existing if c.get("name") == "auth_token"), "")
        is_same_file_account = (not file_auth) or (file_auth == acc.get("auth_token"))

        if is_same_file_account:
            by_name: dict[str, dict[str, Any]] = {str(c["name"]): dict(c) for c in existing}
            now_plus_year = round(time.time() + 365 * 86400, 3)
            if acc.get("auth_token") and "auth_token" not in by_name:
                by_name["auth_token"] = {
                    "name": "auth_token",
                    "value": str(acc["auth_token"]),
                    "domain": ".x.com",
                    "path": "/",
                    "expires": now_plus_year,
                    "httpOnly": True,
                    "secure": True,
                    "sameSite": "Lax",
                }
            for upd in updates:
                nm = str(upd["name"])
                prev = by_name.get(nm, {})
                merged = {
                    "name": nm,
                    "value": str(upd["value"]),
                    "domain": str(upd.get("domain") or prev.get("domain") or ".x.com"),
                    "path": str(upd.get("path") or prev.get("path") or "/"),
                    "expires": float(upd["expires"]) if upd.get("expires") else float(prev.get("expires") or now_plus_year),
                    "httpOnly": bool(upd.get("httpOnly", prev.get("httpOnly", False))),
                    "secure": bool(upd.get("secure", prev.get("secure", True))),
                    "sameSite": str(upd.get("sameSite") or prev.get("sameSite") or "Lax"),
                }
                by_name[nm] = merged

            tmp_file = profile_dir / f"x_cookies.{os.getpid()}.tmp"
            tmp_file.write_text(json.dumps(list(by_name.values()), ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp_file), str(cfile))

        # Also keep config.json `x_ct0` or `cookie_pool` in sync if this account lives there
        new_ct0 = next((str(u["value"]) for u in updates if u.get("name") == "ct0" and u.get("value")), "")
        if new_ct0:
            cfg_patch: dict[str, Any] = {}
            if self.config.x_auth_token.strip() == acc.get("auth_token") and self.config.x_ct0.strip() != new_ct0:
                cfg_patch["x_ct0"] = new_ct0
            if self.config.cookie_pool:
                pool_changed = False
                new_pool = []
                for item in self.config.cookie_pool:
                    it = dict(item)
                    if it.get("auth_token") == acc.get("auth_token") and it.get("ct0") != new_ct0:
                        it["ct0"] = new_ct0
                        pool_changed = True
                    new_pool.append(it)
                if pool_changed:
                    cfg_patch["cookie_pool"] = new_pool
            if cfg_patch:
                try:
                    self.config = save_config_updates(cfg_patch, data_dir=self.config.data_dir)
                except Exception:
                    pass

    def _auth_state_cache_file(self) -> Path:
        d = self.config.resolved_data_dir() / "xrev_cache"
        d.mkdir(parents=True, exist_ok=True)
        return d / "auth_health_state.json"

    def inspect_cookie_lifetimes(self) -> dict[str, Any]:
        """Inspect local saved cookie lifetimes, remaining days, and last verified online status (zero network calls)."""
        now = time.time()
        pool = self._resolve_account_pool()
        cfile = self.config.resolved_browser_profile_dir() / "x_cookies.json"
        cookie_details: list[dict[str, Any]] = []
        min_core_days_left: Optional[float] = None
        decoded_twid_uid = ""

        if cfile.is_file():
            try:
                items = json.loads(cfile.read_text(encoding="utf-8"))
                if isinstance(items, list):
                    for c in items:
                        if not isinstance(c, dict):
                            continue
                        nm = str(c.get("name") or "")
                        if nm not in {"auth_token", "ct0", "twid", "kdt", "att"}:
                            continue
                        val = str(c.get("value") or "")
                        if nm == "twid" and val:
                            unq = urllib.parse.unquote(val)
                            decoded_twid_uid = unq.lstrip("u=").strip() if unq.startswith("u=") else unq
                        exp = c.get("expires")
                        days_left: Optional[float] = None
                        exp_iso = "session"
                        if exp is not None and float(exp) > 0:
                            days_left = round((float(exp) - now) / 86400.0, 1)
                            exp_iso = (
                                datetime.fromtimestamp(float(exp), tz=timezone.utc)
                                .replace(microsecond=0)
                                .isoformat()
                                .replace("+00:00", "Z")
                            )
                            if nm in {"auth_token", "ct0"}:
                                min_core_days_left = (
                                    days_left if min_core_days_left is None else min(min_core_days_left, days_left)
                                )
                        cookie_details.append(
                            {
                                "name": nm,
                                "present": bool(val),
                                "length": len(val),
                                "expires_at": exp_iso,
                                "days_remaining": days_left,
                            }
                        )
            except Exception:
                pass

        if not pool:
            lifecycle = "UNAUTHENTICATED_GUEST"
        elif min_core_days_left is not None and min_core_days_left <= 0:
            lifecycle = "EXPIRED_ON_DISK"
        elif min_core_days_left is not None and min_core_days_left < 14:
            lifecycle = "EXPIRING_SOON_RENEW_RECOMMENDED"
        else:
            lifecycle = "HEALTHY_LONG_LIVED"

        cached_online: Optional[dict[str, Any]] = None
        state_file = self._auth_state_cache_file()
        if state_file.is_file():
            try:
                cached_online = json.loads(state_file.read_text(encoding="utf-8"))
            except Exception:
                cached_online = None

        return {
            "authenticated": len(pool) > 0,
            "pool_size": len(pool),
            "lifecycle_status": lifecycle,
            "min_core_cookie_days_remaining": min_core_days_left,
            "bound_user_id": decoded_twid_uid,
            "auto_renewal_enabled": True,
            "auto_renewal_mechanism": "Set-Cookie realtime capture (ct0/twid/att/kdt) + 403 CSRF auto-heal + x.com/home rolling keepalive",
            "guest_first_quota_saver": True,
            "traffic_stats": dict(self._client.traffic_stats) if self._client is not None else None,
            "cookies": cookie_details,
            "last_online_verification": cached_online,
        }

    async def verify_and_renew_sessions(self, *, renew_home: bool = True) -> dict[str, Any]:
        """Perform live online OAuth2Session validation & trigger server-side rolling cookie expiry extension."""
        pool = self._resolve_account_pool()
        if not pool:
            return {
                "ok": False,
                "authenticated": False,
                "verdict": "NO_AUTH_COOKIES_CONFIGURED",
                "accounts": [],
                "lifetimes": self.inspect_cookie_lifetimes(),
            }

        client = self._get_client()
        results: list[dict[str, Any]] = []
        for acc in client._accounts:
            res = await client.probe_and_renew_account(acc, renew_home=renew_home)
            results.append(res)

        all_valid = all(r["online_valid"] for r in results)
        any_valid = any(r["online_valid"] for r in results)
        checked_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        summary = {
            "checked_at": checked_at,
            "checked_timestamp": time.time(),
            "all_valid": all_valid,
            "any_valid": any_valid,
            "accounts": results,
        }
        try:
            self._auth_state_cache_file().write_text(
                json.dumps(summary, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

        return {
            "ok": any_valid,
            "authenticated": any_valid,
            "all_accounts_valid": all_valid,
            "checked_at": checked_at,
            "accounts": results,
            "lifetimes": self.inspect_cookie_lifetimes(),
        }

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
                on_cookie_refresh=self._persist_refreshed_cookies,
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
                "博主资料、免登录搜博主(People)/搜列表(Lists)、千条高光深翻、数字 User ID 反查与全球实时热榜"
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

    async def search_users_native(self, query: str, *, limit: int = 20, hydrate_followers: bool = True) -> list[AuthorProfile]:
        """Search creators natively in BOTH Guest mode (`TickerPostsQuery` People, paginated!) and Auth mode (`People` + `Typeahead`)."""
        client = self._get_client()
        import asyncio

        try:
            if self.has_auth_cookies():
                people_raw, ta_res = await asyncio.gather(
                    client.search_users(query, limit=limit),
                    client.typeahead(query),
                    return_exceptions=True,
                )
            else:
                people_raw = await client.search_users(query, limit=limit, force_guest=True)
                ta_res = {}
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

        # `TickerPostsQuery` guest nodes omit relationship_counts; hydrate top candidates concurrently via guest `get_user`
        if hydrate_followers and merged:
            need_hydrate = [i for i, p in enumerate(merged[: min(len(merged), 16)]) if p.followers_count == 0 and p.username]
            if need_hydrate:
                sem = asyncio.Semaphore(6)

                async def _hyd(idx: int) -> None:
                    async with sem:
                        try:
                            full = await self.get_user_profile(merged[idx].username)
                            if full and full.username:
                                merged[idx] = full
                        except Exception:
                            pass

                await asyncio.gather(*(_hyd(i) for i in need_hydrate))

        return merged[:limit]

    async def search_lists_native(self, query: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """Search public X Lists by keyword (works in zero-login Guest mode via `TickerPostsQuery` product='Lists'!)."""
        client = self._get_client()
        try:
            return await client.search_lists(query, limit=limit)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc

    async def get_trending(self, *, limit: int = 25, search_tab: bool = False) -> list[TweetRecord]:
        client = self._get_client()
        try:
            items = await client.get_global_trending(limit=limit, search_tab=search_tab)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return [self._to_tweet(it) for it in items][:limit]

    async def get_community_info(self, community_id: str) -> Optional[dict[str, Any]]:
        client = self._get_client()
        try:
            return await client.get_community_info(community_id)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc

    async def get_community_tweets(
        self,
        community_id: str,
        *,
        limit: int = 20,
        mode: Literal["latest", "ranked", "media"] = "latest",
    ) -> list[TweetRecord]:
        client = self._get_client()
        try:
            items = await client.get_community_tweets(community_id, limit=limit, mode=mode)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return [self._to_tweet(it) for it in items][:limit]

    async def get_batch_users(self, user_ids: list[str], *, hydrate_full: bool = False) -> list[AuthorProfile]:
        client = self._get_client()
        try:
            users = await client.get_users_by_rest_ids(user_ids, hydrate_full=hydrate_full)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        return [p for u in users if (p := self._to_author(u)) is not None]

    async def get_creator_monetization(self, username_or_id: str) -> dict[str, Any]:
        client = self._get_client()
        try:
            return await client.get_creator_monetization(username_or_id)
        except Exception as exc:
            raise self._wrap_exc(exc) from exc

    async def get_account_archeology(
        self,
        username_or_id: str,
        *,
        max_highlight_pages: int = 35,
        use_auth_search: bool = True,
    ) -> dict[str, Any]:
        client = self._get_client()
        try:
            res = await client.find_account_origin(
                username_or_id,
                max_highlight_pages=max_highlight_pages,
                use_auth_search=use_auth_search,
            )
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
        if res.get("earliest_tweet") and isinstance(res["earliest_tweet"], dict):
            res["earliest_tweet"] = self._to_tweet(res["earliest_tweet"]).compact_dict()
        if isinstance(res.get("early_timeline_sample"), list):
            res["early_timeline_sample"] = [
                self._to_tweet(it).compact_dict()
                for it in res["early_timeline_sample"]
                if isinstance(it, dict) and it.get("tweet_id")
            ]
        return res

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

    async def raw_query(
        self,
        operation: str,
        variables: Optional[dict[str, Any]] = None,
        *,
        auto_heal_422: bool = True,
    ) -> dict[str, Any]:
        client = self._get_client()
        try:
            return await client.call(operation, variables or {}, auto_heal_422=auto_heal_422)
        except PermissionError as exc:
            raise ProviderError(str(exc)) from exc
        except Exception as exc:
            raise self._wrap_exc(exc) from exc
