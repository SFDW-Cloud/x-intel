"""Third-party low-cost X API provider: twitterapi.io."""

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
    build_web_search_query,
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


class TwitterApiIoProvider(BaseProvider):
    name = "twitterapi_io"
    display_name = "TwitterAPI.io (第三方低成本接口)"
    requires_key = True
    base_url = "https://api.twitterapi.io/twitter"

    def health(self) -> ProviderHealth:
        configured = bool(self.config.twitterapi_io_key.strip())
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
            detail="已配置 TWITTERAPI_IO_KEY" if configured else "未配置 TWITTERAPI_IO_KEY（按量付费，支持全量搜索/Thread/List）",
        )

    def _headers(self) -> dict[str, str]:
        key = self.config.twitterapi_io_key.strip()
        if not key:
            raise ProviderNotConfiguredError("TwitterAPI.io 未配置 TWITTERAPI_IO_KEY")
        return {"X-API-Key": key, "Accept": "application/json"}

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        async with create_async_client(self.config, headers=self._headers()) as client:
            resp = await request_with_retry(client, "GET", f"{self.base_url}{path}", params=params)
        if resp.status_code == 429:
            raise ProviderRateLimitError("TwitterAPI.io 触发限流 (HTTP 429)")
        if resp.status_code >= 400:
            raise ProviderError(f"TwitterAPI.io 请求失败 (HTTP {resp.status_code}): {resp.text[:300]}")
        return resp.json()

    def _parse_user(self, raw: dict[str, Any]) -> AuthorProfile:
        username = str(raw.get("userName") or raw.get("screen_name") or raw.get("username") or "")
        created_iso, _ = parse_any_datetime(raw.get("createdAt") or raw.get("created_at"))
        return AuthorProfile(
            user_id=str(raw.get("id") or ""),
            username=username,
            display_name=str(raw.get("name") or ""),
            description=str(raw.get("description") or ""),
            followers_count=int(raw.get("followers") or raw.get("followersCount") or 0),
            following_count=int(raw.get("following") or raw.get("followingCount") or 0),
            tweet_count=int(raw.get("statusesCount") or raw.get("tweetsCount") or 0),
            verified=bool(raw.get("isBlueVerified") or raw.get("isVerified") or raw.get("verified")),
            verified_type=str(raw.get("verifiedType") or ""),
            avatar_url=str(raw.get("profilePicture") or raw.get("avatar") or ""),
            banner_url=str(raw.get("coverPicture") or ""),
            website=str(raw.get("url") or ""),
            location=str(raw.get("location") or ""),
            created_at=created_iso,
            profile_url=f"https://x.com/{username}" if username else "",
            source_provider=self.name,
            raw=raw,
        )

    def _parse_tweet(self, raw: dict[str, Any]) -> Optional[TweetRecord]:
        tid = str(raw.get("id") or raw.get("tweetId") or "")
        if not tid:
            return None
        author = raw.get("author") or raw.get("user") or {}
        username = str(author.get("userName") or author.get("screen_name") or author.get("username") or "")
        text = str(raw.get("text") or raw.get("fullText") or "")
        created_iso, created_ts = parse_any_datetime(raw.get("createdAt") or raw.get("created_at"))

        entities = raw.get("entities") or {}
        hashtags = [h.get("text", "") for h in (entities.get("hashtags") or []) if isinstance(h, dict) and h.get("text")]
        mentions = [
            m.get("screen_name") or m.get("username") or ""
            for m in (entities.get("user_mentions") or [])
            if isinstance(m, dict)
        ]
        urls = [
            u.get("expanded_url") or u.get("url") or ""
            for u in (entities.get("urls") or [])
            if isinstance(u, dict)
        ]
        if not hashtags and not mentions and not urls:
            hashtags, mentions, urls = extract_entities_from_text(text)

        ext_media = (raw.get("extendedEntities") or {}).get("media") or raw.get("media") or []
        media_items: list[MediaItem] = []
        for m in ext_media:
            if isinstance(m, dict):
                media_items.append(
                    MediaItem(
                        type=str(m.get("type") or "photo"),
                        url=str(m.get("media_url_https") or m.get("url") or ""),
                        preview_url=str(m.get("media_url_https") or ""),
                    )
                )

        quoted_raw = raw.get("quoted_tweet") or raw.get("quotedTweet")
        quoted_obj = None
        if isinstance(quoted_raw, dict) and quoted_raw.get("id"):
            qa = quoted_raw.get("author") or {}
            quoted_obj = {
                "tweet_id": str(quoted_raw.get("id")),
                "author_username": qa.get("userName") or qa.get("username") or "",
                "author_name": qa.get("name") or "",
                "text": quoted_raw.get("text") or "",
                "url": quoted_raw.get("url") or f"https://x.com/{qa.get('userName', 'i')}/status/{quoted_raw.get('id')}",
            }

        return TweetRecord(
            tweet_id=tid,
            url=str(raw.get("url") or f"https://x.com/{username or 'i'}/status/{tid}"),
            text=text,
            author_username=username,
            author_name=str(author.get("name") or ""),
            author_id=str(author.get("id") or ""),
            author_followers=int(author.get("followers") or author.get("followersCount") or 0),
            author_verified=bool(author.get("isBlueVerified") or author.get("isVerified") or author.get("verified")),
            author_avatar=str(author.get("profilePicture") or ""),
            created_at=created_iso,
            created_timestamp=created_ts,
            lang=str(raw.get("lang") or ""),
            conversation_id=str(raw.get("conversationId") or raw.get("conversation_id") or tid),
            in_reply_to_tweet_id=str(raw.get("inReplyToId") or raw.get("in_reply_to_status_id") or ""),
            in_reply_to_username=str(raw.get("inReplyToUsername") or ""),
            is_retweet=bool(raw.get("retweeted_tweet") or text.startswith("RT @")),
            is_quote=bool(quoted_obj),
            is_reply=bool(raw.get("isReply") or raw.get("inReplyToId")),
            metrics=TweetMetrics(
                likes=int(raw.get("likeCount") or raw.get("likes") or 0),
                retweets=int(raw.get("retweetCount") or raw.get("retweets") or 0),
                replies=int(raw.get("replyCount") or raw.get("replies") or 0),
                quotes=int(raw.get("quoteCount") or raw.get("quotes") or 0),
                bookmarks=int(raw.get("bookmarkCount") or raw.get("bookmarks") or 0),
                views=int(raw["viewCount"]) if raw.get("viewCount") is not None else None,
            ),
            hashtags=[h for h in dict.fromkeys(hashtags) if h],
            mentions=[m for m in dict.fromkeys(mentions) if m],
            urls=[u for u in dict.fromkeys(urls) if u],
            media=media_items,
            quoted_tweet=quoted_obj,
            source_provider=self.name,
            raw=raw,
        )

    def _extract_tweet_list(self, payload: dict[str, Any]) -> list[TweetRecord]:
        raw_list = payload.get("tweets") or (payload.get("data") or {}).get("tweets") or payload.get("replies") or []
        out: list[TweetRecord] = []
        for item in raw_list:
            if isinstance(item, dict):
                tw = self._parse_tweet(item)
                if tw:
                    out.append(tw)
        return out

    async def search(self, spec: SearchSpec) -> list[TweetRecord]:
        query = build_web_search_query(spec)
        if not query:
            raise ProviderError("搜索关键词不能为空")

        collected: list[TweetRecord] = []
        cursor = ""
        pages = 0
        while len(collected) < spec.limit and pages < 6:
            params: dict[str, Any] = {
                "query": query,
                "queryType": "Latest" if spec.sort == "latest" else "Top",
            }
            if cursor:
                params["cursor"] = cursor
            payload = await self._get("/tweet/advanced_search", params)
            batch = self._extract_tweet_list(payload)
            if not batch:
                break
            collected.extend(batch)
            pages += 1
            if not payload.get("has_next_page") or not payload.get("next_cursor"):
                break
            cursor = str(payload.get("next_cursor") or "")

        return apply_local_filters(collected, spec)

    async def get_user_profile(self, username: str) -> Optional[AuthorProfile]:
        handle = parse_username(username)
        if not handle:
            return None
        payload = await self._get("/user/info", {"userName": handle})
        data = payload.get("data") or payload.get("user") or payload
        return self._parse_user(data) if isinstance(data, dict) and data.get("userName") else None

    async def get_user_tweets(
        self,
        username: str,
        *,
        limit: int = 20,
        include_replies: bool = False,
    ) -> tuple[Optional[AuthorProfile], list[TweetRecord]]:
        handle = parse_username(username)
        profile = await self.get_user_profile(handle)
        collected: list[TweetRecord] = []
        cursor = ""
        pages = 0
        while len(collected) < limit and pages < 6:
            params: dict[str, Any] = {
                "userName": handle,
                "includeReplies": str(include_replies).lower(),
            }
            if cursor:
                params["cursor"] = cursor
            payload = await self._get("/user/last_tweets", params)
            batch = self._extract_tweet_list(payload)
            if not batch:
                break
            collected.extend(batch)
            pages += 1
            if not payload.get("has_next_page") or not payload.get("next_cursor"):
                break
            cursor = str(payload.get("next_cursor") or "")
        return profile, collected[:limit]

    async def get_tweet(self, tweet_id: str, username: Optional[str] = None) -> Optional[TweetRecord]:
        payload = await self._get("/tweets", {"tweet_ids": tweet_id})
        items = self._extract_tweet_list(payload)
        return items[0] if items else None

    async def get_thread(
        self,
        tweet_id: str,
        *,
        username: Optional[str] = None,
        max_replies: int = 30,
    ) -> ThreadResult:
        warnings: list[str] = []
        focus = await self.get_tweet(tweet_id, username=username)

        thread_batch: list[TweetRecord] = []
        try:
            ctx_payload = await self._get("/tweet/thread_context", {"tweetId": tweet_id})
            thread_batch = self._extract_tweet_list(ctx_payload)
        except ProviderError as exc:
            warnings.append(f"thread_context 获取异常: {exc}")

        replies_batch: list[TweetRecord] = []
        try:
            rep_payload = await self._get("/tweet/replies", {"tweetId": tweet_id})
            replies_batch = self._extract_tweet_list(rep_payload)
        except ProviderError as exc:
            warnings.append(f"replies 获取异常: {exc}")

        seen: dict[str, TweetRecord] = {}
        for tw in ([focus] if focus else []) + thread_batch + replies_batch:
            seen[tw.tweet_id] = tw

        if not focus and seen:
            focus = seen.get(tweet_id) or next(iter(seen.values()))
        if not focus:
            raise ProviderError(f"TwitterAPI.io 未找到推文 {tweet_id}")

        author_lower = focus.author_username.lower()
        thread_tweets = [tw for tw in seen.values() if author_lower and tw.author_username.lower() == author_lower]
        thread_tweets.sort(key=lambda t: (t.created_timestamp, int(t.tweet_id) if t.tweet_id.isdigit() else 0))

        thread_ids = {t.tweet_id for t in thread_tweets}
        replies = [tw for tw in seen.values() if tw.tweet_id not in thread_ids]
        replies.sort(key=lambda t: (t.metrics.likes, t.metrics.retweets, t.created_timestamp), reverse=True)

        root_id = thread_tweets[0].tweet_id if thread_tweets else (focus.conversation_id or focus.tweet_id)
        return ThreadResult(
            root_tweet_id=root_id,
            focus_tweet=focus,
            thread_tweets=thread_tweets,
            replies=replies[:max_replies],
            total_collected=len(thread_tweets) + min(len(replies), max_replies),
            provider_used=self.name,
            warnings=warnings,
        )

    async def get_list_tweets(self, list_id: str, *, limit: int = 30) -> list[TweetRecord]:
        lid = parse_list_id(list_id)
        collected: list[TweetRecord] = []
        cursor = ""
        pages = 0
        while len(collected) < limit and pages < 5:
            params: dict[str, Any] = {"listId": lid}
            if cursor:
                params["cursor"] = cursor
            payload = await self._get("/list/tweets", params)
            batch = self._extract_tweet_list(payload)
            if not batch:
                break
            collected.extend(batch)
            pages += 1
            if not payload.get("has_next_page") or not payload.get("next_cursor"):
                break
            cursor = str(payload.get("next_cursor") or "")
        return collected[:limit]
