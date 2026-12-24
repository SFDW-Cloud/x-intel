"""Official X API v2 provider (requires X_BEARER_TOKEN)."""

from __future__ import annotations

from typing import Any, Optional

from ..http_client import create_async_client, request_with_retry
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
    build_x_api_v2_query,
    extract_entities_from_text,
    parse_any_datetime,
    parse_list_id,
    parse_username,
)
from .base import (
    BaseProvider,
    ProviderError,
    ProviderNotConfiguredError,
    ProviderRateLimitError,
)

TWEET_FIELDS = (
    "created_at,public_metrics,lang,conversation_id,in_reply_to_user_id,"
    "referenced_tweets,entities,note_tweet,attachments"
)
USER_FIELDS = (
    "name,username,description,public_metrics,verified,verified_type,"
    "profile_image_url,url,location,created_at,pinned_tweet_id"
)
MEDIA_FIELDS = "type,url,preview_image_url,alt_text,width,height"
EXPANSIONS = "author_id,attachments.media_keys,referenced_tweets.id,referenced_tweets.id.author_id"


class XApiV2Provider(BaseProvider):
    name = "x_api"
    display_name = "X Official API v2"
    requires_key = True
    base_url = "https://api.x.com/2"

    def health(self) -> ProviderHealth:
        configured = bool(self.config.x_bearer_token.strip())
        return ProviderHealth(
            name=self.name,
            display_name=self.display_name,
            configured=configured,
            available=configured,
            requires_key=True,
            supports_search=True,
            supports_user_timeline=True,
            supports_thread_replies=True,
            supports_list=True,
            detail="已配置 X Bearer Token" if configured else "未配置 X_BEARER_TOKEN（在设置或 .env 中填入即可启用）",
        )

    def _headers(self) -> dict[str, str]:
        token = self.config.x_bearer_token.strip()
        if not token:
            raise ProviderNotConfiguredError("X Official API v2 未配置 X_BEARER_TOKEN")
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        async with create_async_client(self.config, headers=self._headers()) as client:
            resp = await request_with_retry(client, "GET", f"{self.base_url}{path}", params=params)
        if resp.status_code == 429:
            raise ProviderRateLimitError("X API v2 触发限流 (HTTP 429)")
        if resp.status_code in {401, 403}:
            raise ProviderError(f"X API v2 鉴权或套餐权限不足 (HTTP {resp.status_code}): {resp.text[:300]}")
        if resp.status_code >= 400:
            raise ProviderError(f"X API v2 请求失败 (HTTP {resp.status_code}): {resp.text[:300]}")
        return resp.json()

    def _parse_user(self, raw: dict[str, Any]) -> AuthorProfile:
        pm = raw.get("public_metrics") or {}
        username = raw.get("username", "")
        created_iso, _ = parse_any_datetime(raw.get("created_at"))
        return AuthorProfile(
            user_id=str(raw.get("id", "")),
            username=username,
            display_name=raw.get("name", ""),
            description=raw.get("description", ""),
            followers_count=int(pm.get("followers_count") or 0),
            following_count=int(pm.get("following_count") or 0),
            tweet_count=int(pm.get("tweet_count") or 0),
            verified=bool(raw.get("verified")) or bool(raw.get("verified_type")),
            verified_type=str(raw.get("verified_type") or ""),
            avatar_url=str(raw.get("profile_image_url") or ""),
            website=str(raw.get("url") or ""),
            location=str(raw.get("location") or ""),
            created_at=created_iso,
            profile_url=f"https://x.com/{username}" if username else "",
            pinned_tweet_id=str(raw.get("pinned_tweet_id") or ""),
            source_provider=self.name,
            raw=raw,
        )

    def _parse_tweets_payload(self, payload: dict[str, Any]) -> list[TweetRecord]:
        data = payload.get("data")
        if not data:
            return []
        if isinstance(data, dict):
            data = [data]

        includes = payload.get("includes") or {}
        users_by_id = {str(u.get("id")): u for u in (includes.get("users") or []) if u.get("id")}
        media_by_key = {str(m.get("media_key")): m for m in (includes.get("media") or []) if m.get("media_key")}
        ref_tweets_by_id = {str(t.get("id")): t for t in (includes.get("tweets") or []) if t.get("id")}

        records: list[TweetRecord] = []
        for item in data:
            tid = str(item.get("id", ""))
            if not tid:
                continue
            author = users_by_id.get(str(item.get("author_id", "")), {})
            author_pm = author.get("public_metrics") or {}
            username = str(author.get("username") or "")

            note_text = (item.get("note_tweet") or {}).get("text")
            text = str(note_text or item.get("text") or "")

            pm = item.get("public_metrics") or {}
            created_iso, created_ts = parse_any_datetime(item.get("created_at"))

            refs = item.get("referenced_tweets") or []
            is_retweet = any(r.get("type") == "retweeted" for r in refs)
            is_quote = any(r.get("type") == "quoted" for r in refs)
            is_reply = any(r.get("type") == "replied_to" for r in refs)
            reply_to_id = next((str(r.get("id")) for r in refs if r.get("type") == "replied_to"), "")
            quote_id = next((str(r.get("id")) for r in refs if r.get("type") == "quoted"), "")

            quoted_obj = None
            if quote_id and quote_id in ref_tweets_by_id:
                qt = ref_tweets_by_id[quote_id]
                q_author = users_by_id.get(str(qt.get("author_id", "")), {})
                quoted_obj = {
                    "tweet_id": quote_id,
                    "author_username": q_author.get("username", ""),
                    "author_name": q_author.get("name", ""),
                    "text": (qt.get("note_tweet") or {}).get("text") or qt.get("text", ""),
                    "url": f"https://x.com/{q_author.get('username', 'i')}/status/{quote_id}",
                }

            entities = item.get("entities") or {}
            hashtags = [h.get("tag", "") for h in (entities.get("hashtags") or []) if h.get("tag")]
            mentions = [m.get("username", "") for m in (entities.get("mentions") or []) if m.get("username")]
            urls = [
                u.get("expanded_url") or u.get("url", "")
                for u in (entities.get("urls") or [])
                if u.get("expanded_url") or u.get("url")
            ]
            if not hashtags and not mentions and not urls:
                hashtags, mentions, urls = extract_entities_from_text(text)

            media_items: list[MediaItem] = []
            for mk in (item.get("attachments") or {}).get("media_keys") or []:
                m = media_by_key.get(str(mk))
                if m:
                    media_items.append(
                        MediaItem(
                            type=str(m.get("type") or "photo"),
                            url=str(m.get("url") or m.get("preview_image_url") or ""),
                            preview_url=str(m.get("preview_image_url") or ""),
                            alt_text=str(m.get("alt_text") or ""),
                            width=m.get("width"),
                            height=m.get("height"),
                        )
                    )

            records.append(
                TweetRecord(
                    tweet_id=tid,
                    url=f"https://x.com/{username or 'i'}/status/{tid}",
                    text=text,
                    author_username=username,
                    author_name=str(author.get("name") or ""),
                    author_id=str(item.get("author_id") or ""),
                    author_followers=int(author_pm.get("followers_count") or 0),
                    author_verified=bool(author.get("verified")) or bool(author.get("verified_type")),
                    author_avatar=str(author.get("profile_image_url") or ""),
                    created_at=created_iso,
                    created_timestamp=created_ts,
                    lang=str(item.get("lang") or ""),
                    conversation_id=str(item.get("conversation_id") or tid),
                    in_reply_to_tweet_id=reply_to_id,
                    is_retweet=is_retweet,
                    is_quote=is_quote,
                    is_reply=is_reply,
                    metrics=TweetMetrics(
                        likes=int(pm.get("like_count") or 0),
                        retweets=int(pm.get("retweet_count") or 0),
                        replies=int(pm.get("reply_count") or 0),
                        quotes=int(pm.get("quote_count") or 0),
                        bookmarks=int(pm.get("bookmark_count") or 0),
                        views=pm.get("impression_count"),
                    ),
                    hashtags=list(dict.fromkeys(hashtags)),
                    mentions=list(dict.fromkeys(mentions)),
                    urls=list(dict.fromkeys(urls)),
                    media=media_items,
                    quoted_tweet=quoted_obj,
                    source_provider=self.name,
                    raw=item,
                )
            )
        return records

    async def search(self, spec: SearchSpec) -> list[TweetRecord]:
        query = build_x_api_v2_query(spec)
        if not query:
            raise ProviderError("搜索关键词不能为空")

        collected: list[TweetRecord] = []
        next_token: Optional[str] = None
        target_fetch = min(max(spec.limit * 2, 20), 200)

        while len(collected) < target_fetch:
            params: dict[str, Any] = {
                "query": query,
                "max_results": min(100, max(10, target_fetch - len(collected))),
                "sort_order": "recency" if spec.sort == "latest" else "relevancy",
                "tweet.fields": TWEET_FIELDS,
                "user.fields": USER_FIELDS,
                "media.fields": MEDIA_FIELDS,
                "expansions": EXPANSIONS,
            }
            if spec.since.strip():
                iso, _ = parse_any_datetime(spec.since if "T" in spec.since else f"{spec.since}T00:00:00Z")
                if iso:
                    params["start_time"] = iso
            if spec.until.strip():
                iso, _ = parse_any_datetime(spec.until if "T" in spec.until else f"{spec.until}T23:59:59Z")
                if iso:
                    params["end_time"] = iso
            if next_token:
                params["next_token"] = next_token

            payload = await self._get("/tweets/search/recent", params)
            batch = self._parse_tweets_payload(payload)
            if not batch:
                break
            collected.extend(batch)
            next_token = (payload.get("meta") or {}).get("next_token")
            if not next_token:
                break

        return apply_local_filters(collected, spec)

    async def get_user_profile(self, username: str) -> Optional[AuthorProfile]:
        handle = parse_username(username)
        if not handle:
            return None
        payload = await self._get(f"/users/by/username/{handle}", {"user.fields": USER_FIELDS})
        data = payload.get("data")
        return self._parse_user(data) if isinstance(data, dict) else None

    async def get_user_tweets(
        self,
        username: str,
        *,
        limit: int = 20,
        include_replies: bool = False,
    ) -> tuple[Optional[AuthorProfile], list[TweetRecord]]:
        profile = await self.get_user_profile(username)
        if not profile or not profile.user_id:
            return None, []
        excludes = ["retweets"]
        if not include_replies:
            excludes.append("replies")

        collected: list[TweetRecord] = []
        next_token: Optional[str] = None
        while len(collected) < limit:
            params: dict[str, Any] = {
                "max_results": min(100, max(5, limit - len(collected))),
                "exclude": ",".join(excludes),
                "tweet.fields": TWEET_FIELDS,
                "user.fields": USER_FIELDS,
                "media.fields": MEDIA_FIELDS,
                "expansions": EXPANSIONS,
            }
            if next_token:
                params["pagination_token"] = next_token
            payload = await self._get(f"/users/{profile.user_id}/tweets", params)
            batch = self._parse_tweets_payload(payload)
            if not batch:
                break
            collected.extend(batch)
            next_token = (payload.get("meta") or {}).get("next_token")
            if not next_token:
                break
        return profile, collected[:limit]

    async def get_tweet(self, tweet_id: str, username: Optional[str] = None) -> Optional[TweetRecord]:
        payload = await self._get(
            f"/tweets/{tweet_id}",
            {
                "tweet.fields": TWEET_FIELDS,
                "user.fields": USER_FIELDS,
                "media.fields": MEDIA_FIELDS,
                "expansions": EXPANSIONS,
            },
        )
        items = self._parse_tweets_payload(payload)
        return items[0] if items else None

    async def get_thread(
        self,
        tweet_id: str,
        *,
        username: Optional[str] = None,
        max_replies: int = 30,
    ) -> ThreadResult:
        focus = await self.get_tweet(tweet_id, username=username)
        if not focus:
            raise ProviderError(f"未找到推文 {tweet_id}")

        root_id = focus.conversation_id or focus.tweet_id
        root = focus if root_id == focus.tweet_id else await self.get_tweet(root_id)
        author_lower = (root.author_username if root else focus.author_username).lower()

        warnings: list[str] = []
        conv_tweets: list[TweetRecord] = []
        try:
            payload = await self._get(
                "/tweets/search/recent",
                {
                    "query": f"conversation_id:{root_id}",
                    "max_results": min(100, max(20, max_replies + 20)),
                    "tweet.fields": TWEET_FIELDS,
                    "user.fields": USER_FIELDS,
                    "media.fields": MEDIA_FIELDS,
                    "expansions": EXPANSIONS,
                },
            )
            conv_tweets = self._parse_tweets_payload(payload)
        except ProviderError as exc:
            warnings.append(f"会话搜索受限（官方 recent search 仅覆盖近 7 天或受套餐限制）：{exc}")

        seen: dict[str, TweetRecord] = {}
        for tw in ([root] if root else []) + [focus] + conv_tweets:
            seen[tw.tweet_id] = tw

        thread_tweets = [
            tw for tw in seen.values() if author_lower and tw.author_username.lower() == author_lower
        ]
        thread_tweets.sort(key=lambda t: (t.created_timestamp, int(t.tweet_id) if t.tweet_id.isdigit() else 0))

        replies = [
            tw for tw in seen.values() if tw.tweet_id not in {t.tweet_id for t in thread_tweets}
        ]
        replies.sort(key=lambda t: (t.metrics.likes, t.metrics.retweets, t.created_timestamp), reverse=True)
        replies = replies[:max_replies]

        return ThreadResult(
            root_tweet_id=root_id,
            focus_tweet=focus,
            thread_tweets=thread_tweets,
            replies=replies,
            total_collected=len(thread_tweets) + len(replies),
            provider_used=self.name,
            warnings=warnings,
        )

    async def get_list_tweets(self, list_id: str, *, limit: int = 30) -> list[TweetRecord]:
        lid = parse_list_id(list_id)
        collected: list[TweetRecord] = []
        next_token: Optional[str] = None
        while len(collected) < limit:
            params: dict[str, Any] = {
                "max_results": min(100, max(10, limit - len(collected))),
                "tweet.fields": TWEET_FIELDS,
                "user.fields": USER_FIELDS,
                "media.fields": MEDIA_FIELDS,
                "expansions": EXPANSIONS,
            }
            if next_token:
                params["pagination_token"] = next_token
            payload = await self._get(f"/lists/{lid}/tweets", params)
            batch = self._parse_tweets_payload(payload)
            if not batch:
                break
            collected.extend(batch)
            next_token = (payload.get("meta") or {}).get("next_token")
            if not next_token:
                break
        return collected[:limit]
