"""Third-party Apify Tweet Scraper provider (requires APIFY_TOKEN)."""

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


class ApifyProvider(BaseProvider):
    name = "apify"
    display_name = "Apify Tweet Scraper (云端采集)"
    requires_key = True
    base_url = "https://api.apify.com/v2"

    def health(self) -> ProviderHealth:
        configured = bool(self.config.apify_token.strip())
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
            detail=f"Actor: {self.config.apify_actor_id}" if configured else "未配置 APIFY_TOKEN（支持云端并发采集）",
        )

    async def _run_actor(self, actor_input: dict[str, Any]) -> list[dict[str, Any]]:
        token = self.config.apify_token.strip()
        if not token:
            raise ProviderNotConfiguredError("Apify 未配置 APIFY_TOKEN")
        actor_slug = self.config.apify_actor_id.strip().replace("/", "~")
        url = f"{self.base_url}/acts/{actor_slug}/run-sync-get-dataset-items"
        async with create_async_client(self.config, timeout=120.0) as client:
            resp = await request_with_retry(
                client,
                "POST",
                url,
                params={"token": token, "clean": "true"},
                json=actor_input,
                retries=1,
            )
        if resp.status_code == 429:
            raise ProviderRateLimitError("Apify 触发速率限制 (HTTP 429)")
        if resp.status_code >= 400:
            raise ProviderError(f"Apify Actor 运行失败 (HTTP {resp.status_code}): {resp.text[:300]}")
        data = resp.json()
        return data if isinstance(data, list) else []

    def _parse_item(self, raw: dict[str, Any]) -> Optional[TweetRecord]:
        tid = str(raw.get("id") or raw.get("tweetId") or "")
        if not tid:
            return None
        author = raw.get("author") or {}
        username = str(author.get("userName") or author.get("screen_name") or raw.get("username") or "")
        text = str(raw.get("text") or raw.get("fullText") or "")
        created_iso, created_ts = parse_any_datetime(raw.get("createdAt") or raw.get("created_at"))
        hashtags, mentions, urls = extract_entities_from_text(text)

        media_items: list[MediaItem] = []
        for m in raw.get("media") or []:
            if isinstance(m, str):
                media_items.append(MediaItem(type="photo", url=m))
            elif isinstance(m, dict):
                media_items.append(
                    MediaItem(
                        type=str(m.get("type") or "photo"),
                        url=str(m.get("url") or m.get("media_url_https") or ""),
                    )
                )

        return TweetRecord(
            tweet_id=tid,
            url=str(raw.get("url") or f"https://x.com/{username or 'i'}/status/{tid}"),
            text=text,
            author_username=username,
            author_name=str(author.get("name") or ""),
            author_id=str(author.get("id") or ""),
            author_followers=int(author.get("followers") or 0),
            author_verified=bool(author.get("isVerified") or author.get("isBlueVerified")),
            author_avatar=str(author.get("profilePicture") or ""),
            created_at=created_iso,
            created_timestamp=created_ts,
            lang=str(raw.get("lang") or ""),
            conversation_id=str(raw.get("conversationId") or tid),
            in_reply_to_tweet_id=str(raw.get("inReplyToId") or ""),
            in_reply_to_username=str(raw.get("inReplyToUsername") or ""),
            is_retweet=bool(raw.get("isRetweet") or text.startswith("RT @")),
            is_quote=bool(raw.get("isQuote")),
            is_reply=bool(raw.get("isReply") or raw.get("inReplyToId")),
            metrics=TweetMetrics(
                likes=int(raw.get("likeCount") or 0),
                retweets=int(raw.get("retweetCount") or 0),
                replies=int(raw.get("replyCount") or 0),
                quotes=int(raw.get("quoteCount") or 0),
                bookmarks=int(raw.get("bookmarkCount") or 0),
                views=int(raw["viewCount"]) if raw.get("viewCount") is not None else None,
            ),
            hashtags=hashtags,
            mentions=mentions,
            urls=urls,
            media=media_items,
            source_provider=self.name,
            raw=raw,
        )

    async def search(self, spec: SearchSpec) -> list[TweetRecord]:
        query = build_web_search_query(spec)
        if not query:
            raise ProviderError("搜索关键词不能为空")
        items = await self._run_actor(
            {
                "searchTerms": [query],
                "sort": "Latest" if spec.sort == "latest" else "Top",
                "maxItems": spec.limit,
            }
        )
        tweets = [t for raw in items if (t := self._parse_item(raw)) is not None]
        return apply_local_filters(tweets, spec)

    async def get_user_profile(self, username: str) -> Optional[AuthorProfile]:
        profile, _ = await self.get_user_tweets(username, limit=1)
        return profile

    async def get_user_tweets(
        self,
        username: str,
        *,
        limit: int = 20,
        include_replies: bool = False,
    ) -> tuple[Optional[AuthorProfile], list[TweetRecord]]:
        handle = parse_username(username)
        items = await self._run_actor(
            {
                "twitterHandles": [handle],
                "maxItems": limit,
                "includeSearchTerms": False,
            }
        )
        tweets = [t for raw in items if (t := self._parse_item(raw)) is not None]
        if not include_replies:
            tweets = [t for t in tweets if not t.is_reply]

        profile: Optional[AuthorProfile] = None
        for raw in items:
            author = raw.get("author")
            if isinstance(author, dict) and (author.get("userName") or "").lower() == handle.lower():
                profile = AuthorProfile(
                    user_id=str(author.get("id") or ""),
                    username=str(author.get("userName") or handle),
                    display_name=str(author.get("name") or ""),
                    description=str(author.get("description") or ""),
                    followers_count=int(author.get("followers") or 0),
                    following_count=int(author.get("following") or 0),
                    verified=bool(author.get("isVerified") or author.get("isBlueVerified")),
                    avatar_url=str(author.get("profilePicture") or ""),
                    profile_url=f"https://x.com/{handle}",
                    source_provider=self.name,
                    raw=author,
                )
                break
        return profile, tweets[:limit]

    async def get_tweet(self, tweet_id: str, username: Optional[str] = None) -> Optional[TweetRecord]:
        url = f"https://x.com/{username or 'i'}/status/{tweet_id}"
        items = await self._run_actor({"startUrls": [url], "maxItems": 5})
        for raw in items:
            tw = self._parse_item(raw)
            if tw and tw.tweet_id == tweet_id:
                return tw
        return self._parse_item(items[0]) if items else None

    async def get_thread(
        self,
        tweet_id: str,
        *,
        username: Optional[str] = None,
        max_replies: int = 30,
    ) -> ThreadResult:
        url = f"https://x.com/{username or 'i'}/status/{tweet_id}"
        items = await self._run_actor({"startUrls": [url], "maxItems": max_replies + 20})
        tweets = [t for raw in items if (t := self._parse_item(raw)) is not None]
        if not tweets:
            raise ProviderError(f"Apify 未抓取到推文 {tweet_id} 的对话内容")

        focus = next((t for t in tweets if t.tweet_id == tweet_id), tweets[0])
        author_lower = focus.author_username.lower()
        thread_tweets = [t for t in tweets if author_lower and t.author_username.lower() == author_lower]
        thread_tweets.sort(key=lambda t: t.created_timestamp)

        thread_ids = {t.tweet_id for t in thread_tweets}
        replies = [t for t in tweets if t.tweet_id not in thread_ids]
        replies.sort(key=lambda t: (t.metrics.likes, t.metrics.retweets), reverse=True)

        return ThreadResult(
            root_tweet_id=thread_tweets[0].tweet_id if thread_tweets else tweet_id,
            focus_tweet=focus,
            thread_tweets=thread_tweets,
            replies=replies[:max_replies],
            total_collected=len(thread_tweets) + min(len(replies), max_replies),
            provider_used=self.name,
        )

    async def get_list_tweets(self, list_id: str, *, limit: int = 30) -> list[TweetRecord]:
        lid = parse_list_id(list_id)
        items = await self._run_actor({"startUrls": [f"https://x.com/i/lists/{lid}"], "maxItems": limit})
        return [t for raw in items if (t := self._parse_item(raw)) is not None][:limit]
