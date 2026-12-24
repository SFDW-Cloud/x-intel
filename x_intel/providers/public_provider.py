"""Zero-key public provider: fxtwitter hydration + oEmbed + Bing RSS discovery + optional RSS mirrors."""

from __future__ import annotations

import asyncio
import re
import urllib.parse
import xml.etree.ElementTree as ET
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
    extract_entities_from_text,
    parse_any_datetime,
    parse_username,
)
from .base import BaseProvider, ProviderError, ProviderUnsupportedError

STATUS_URL_PATTERN = re.compile(
    r"https?://(?:www\.|mobile\.)?(?:x\.com|twitter\.com|xcancel\.com|nitter\.[^/\s\"'<>]+)/"
    r"([A-Za-z0-9_]{1,30})/status(?:es)?/(\d{1,25})",
    re.IGNORECASE,
)


class PublicProvider(BaseProvider):
    name = "public"
    display_name = "Public Zero-Key (FxTwitter + 公开检索水合)"
    requires_key = False

    def health(self) -> ProviderHealth:
        return ProviderHealth(
            name=self.name,
            display_name=self.display_name,
            configured=True,
            available=True,
            requires_key=False,
            supports_search=True,
            supports_user_timeline=True,
            supports_thread_replies=False,
            supports_list=False,
            detail="免 API Key 开箱即用：支持推文/长文水合、博主资料、公开索引搜索与向上回溯 Thread（完整评论区/实时全量搜索建议配置 API 或本地浏览器会话）",
        )

    def _parse_fx_user(self, raw: dict[str, Any]) -> AuthorProfile:
        username = str(raw.get("screen_name") or raw.get("username") or "")
        created_iso, _ = parse_any_datetime(raw.get("joined"))
        website = raw.get("website")
        website_url = website.get("url", "") if isinstance(website, dict) else str(website or "")
        verification = raw.get("verification") or {}
        return AuthorProfile(
            user_id=str(raw.get("id") or ""),
            username=username,
            display_name=str(raw.get("name") or ""),
            description=str(raw.get("description") or ""),
            followers_count=int(raw.get("followers") or 0),
            following_count=int(raw.get("following") or 0),
            tweet_count=int(raw.get("tweets") or 0),
            verified=bool(verification.get("verified")),
            verified_type=str(verification.get("type") or ""),
            avatar_url=str(raw.get("avatar_url") or ""),
            banner_url=str(raw.get("banner_url") or ""),
            website=website_url,
            location=str(raw.get("location") or ""),
            created_at=created_iso,
            profile_url=str(raw.get("url") or (f"https://x.com/{username}" if username else "")),
            source_provider=self.name,
            raw=raw,
        )

    def _parse_fx_tweet(self, raw: dict[str, Any]) -> Optional[TweetRecord]:
        tid = str(raw.get("id") or "")
        if not tid:
            return None
        author = raw.get("author") or {}
        username = str(author.get("screen_name") or "")
        text = str(raw.get("text") or "")

        # Extract X Article full text if present
        article = raw.get("article")
        is_article = False
        article_title = ""
        if isinstance(article, dict):
            is_article = True
            article_title = str(article.get("title") or "")
            blocks = ((article.get("content") or {}).get("blocks")) or []
            block_texts = [str(b.get("text") or "").strip() for b in blocks if isinstance(b, dict) and b.get("text")]
            preview = str(article.get("preview_text") or "")
            article_body = "\n\n".join(block_texts) if block_texts else preview
            if article_body:
                text = f"{article_title}\n\n{article_body}".strip() if article_title else article_body

        created_iso, created_ts = parse_any_datetime(raw.get("created_timestamp") or raw.get("created_at"))
        hashtags, mentions, urls = extract_entities_from_text(text)

        # Also extract expanded links from raw_text.facets
        for facet in ((raw.get("raw_text") or {}).get("facets")) or []:
            if isinstance(facet, dict) and facet.get("type") == "url":
                expanded = facet.get("replacement") or facet.get("original")
                if expanded and expanded not in urls:
                    urls.append(str(expanded))

        media_items: list[MediaItem] = []
        media_block = raw.get("media") or {}
        if isinstance(media_block, dict):
            for p in media_block.get("photos") or []:
                if isinstance(p, dict):
                    media_items.append(
                        MediaItem(
                            type="photo",
                            url=str(p.get("url") or ""),
                            alt_text=str(p.get("altText") or ""),
                            width=p.get("width"),
                            height=p.get("height"),
                        )
                    )
            for v in media_block.get("videos") or []:
                if isinstance(v, dict):
                    media_items.append(
                        MediaItem(
                            type=str(v.get("type") or "video"),
                            url=str(v.get("url") or ""),
                            preview_url=str(v.get("thumbnail_url") or ""),
                            width=v.get("width"),
                            height=v.get("height"),
                        )
                    )

        quote_raw = raw.get("quote")
        quoted_obj = None
        if isinstance(quote_raw, dict) and quote_raw.get("id"):
            qa = quote_raw.get("author") or {}
            quoted_obj = {
                "tweet_id": str(quote_raw.get("id")),
                "author_username": qa.get("screen_name", ""),
                "author_name": qa.get("name", ""),
                "text": quote_raw.get("text", ""),
                "url": quote_raw.get("url") or f"https://x.com/{qa.get('screen_name', 'i')}/status/{quote_raw.get('id')}",
                "likes": int(quote_raw.get("likes") or 0),
            }

        community_note = None
        cn = raw.get("community_note")
        if isinstance(cn, dict) and cn.get("text"):
            community_note = str(cn.get("text"))
        elif isinstance(cn, str) and cn.strip():
            community_note = cn.strip()

        reply_to_id = str(raw.get("replying_to_status") or "")
        reply_to_user = str(raw.get("replying_to") or "")
        verification = author.get("verification") or {}

        return TweetRecord(
            tweet_id=tid,
            url=str(raw.get("url") or f"https://x.com/{username or 'i'}/status/{tid}"),
            text=text,
            author_username=username,
            author_name=str(author.get("name") or ""),
            author_id=str(author.get("id") or ""),
            author_followers=int(author.get("followers") or 0),
            author_verified=bool(verification.get("verified")),
            author_avatar=str(author.get("avatar_url") or ""),
            created_at=created_iso,
            created_timestamp=created_ts,
            lang=str(raw.get("lang") or ""),
            conversation_id=tid,
            in_reply_to_tweet_id=reply_to_id,
            in_reply_to_username=reply_to_user,
            is_retweet=text.startswith("RT @"),
            is_quote=bool(quoted_obj),
            is_reply=bool(reply_to_id),
            is_article=is_article,
            article_title=article_title,
            metrics=TweetMetrics(
                likes=int(raw.get("likes") or 0),
                retweets=int(raw.get("retweets") or 0),
                replies=int(raw.get("replies") or 0),
                quotes=int(raw.get("quotes") or 0),
                bookmarks=int(raw.get("bookmarks") or 0),
                views=int(raw["views"]) if raw.get("views") is not None else None,
            ),
            hashtags=hashtags,
            mentions=mentions,
            urls=urls,
            media=media_items,
            quoted_tweet=quoted_obj,
            community_note=community_note,
            source_provider=self.name,
            raw=raw,
        )

    async def _fetch_fx_tweet(self, client: Any, tweet_id: str, username: Optional[str] = None) -> Optional[TweetRecord]:
        user_seg = parse_username(username or "") or "i"
        url = f"https://api.fxtwitter.com/{user_seg}/status/{tweet_id}"
        try:
            resp = await request_with_retry(
            client,
            "GET",
            url,
            headers={"User-Agent": "XIntelBot/1.0 (+https://github.com/x-intel)"},
            retries=1,
        )
            if resp.status_code == 200:
                payload = resp.json()
                tw_raw = payload.get("tweet")
                if isinstance(tw_raw, dict):
                    return self._parse_fx_tweet(tw_raw)
        except Exception:
            pass

        # Secondary fallback: official publish.twitter.com/oembed
        try:
            oembed_url = (
                "https://publish.twitter.com/oembed?url="
                + urllib.parse.quote(f"https://x.com/{user_seg}/status/{tweet_id}", safe="")
            )
            resp = await request_with_retry(client, "GET", oembed_url, retries=0)
            if resp.status_code == 200:
                data = resp.json()
                html = str(data.get("html") or "")
                text_clean = re.sub(r"<[^>]+>", " ", html)
                text_clean = re.sub(r"\s+", " ", text_clean).strip()
                author_url = str(data.get("author_url") or "")
                handle = parse_username(author_url) or (username or "")
                hashtags, mentions, urls = extract_entities_from_text(text_clean)
                return TweetRecord(
                    tweet_id=tweet_id,
                    url=str(data.get("url") or f"https://x.com/{handle or 'i'}/status/{tweet_id}"),
                    text=text_clean,
                    author_username=handle,
                    author_name=str(data.get("author_name") or handle),
                    hashtags=hashtags,
                    mentions=mentions,
                    urls=urls,
                    source_provider=f"{self.name}:oembed",
                    raw=data,
                )
        except Exception:
            pass
        return None

    async def _hydrate_refs(self, refs: list[tuple[str, str]], limit: int) -> list[TweetRecord]:
        unique_refs: list[tuple[str, str]] = []
        seen_ids: set[str] = set()
        for user, tid in refs:
            if tid not in seen_ids:
                seen_ids.add(tid)
                unique_refs.append((user, tid))
        target_refs = unique_refs[: max(limit * 2, 25)]

        sem = asyncio.Semaphore(6)
        async with create_async_client(
            self.config,
            headers={"User-Agent": "XIntelBot/1.0 (+https://github.com/x-intel)"},
            timeout=15.0,
        ) as client:
            async def _one(u: str, tid: str) -> Optional[TweetRecord]:
                async with sem:
                    return await self._fetch_fx_tweet(client, tid, username=u)

            results = await asyncio.gather(*(_one(u, tid) for u, tid in target_refs), return_exceptions=True)

        tweets: list[TweetRecord] = []
        for item in results:
            if isinstance(item, TweetRecord):
                tweets.append(item)
        return tweets

    async def _discover_via_bing_rss(self, bing_queries: list[str], pages_per_query: int = 2) -> list[tuple[str, str]]:
        refs: list[tuple[str, str]] = []
        async with create_async_client(self.config, timeout=12.0) as client:
            tasks = []
            for q in bing_queries:
                for page in range(pages_per_query):
                    first = page * 10 + 1
                    url = (
                        "https://www.bing.com/search?q="
                        + urllib.parse.quote(q)
                        + f"&format=rss&count=20&first={first}"
                    )
                    tasks.append(request_with_retry(client, "GET", url, retries=1))

            responses = await asyncio.gather(*tasks, return_exceptions=True)
            for resp in responses:
                if isinstance(resp, Exception) or getattr(resp, "status_code", 0) != 200:
                    continue
                text = resp.text
                # Extract from both raw XML text and parsed <link> items
                for m in STATUS_URL_PATTERN.finditer(text):
                    refs.append((m.group(1), m.group(2)))
                try:
                    root = ET.fromstring(text)
                    for item in root.findall(".//item"):
                        link = item.findtext("link") or ""
                        desc = item.findtext("description") or ""
                        for blob in (link, desc):
                            for m in STATUS_URL_PATTERN.finditer(blob):
                                refs.append((m.group(1), m.group(2)))
                except ET.ParseError:
                    pass
        return refs

    async def _discover_via_rss_mirrors(self, username: str) -> list[tuple[str, str]]:
        """Optionally try user-configured Nitter / XCancel / RSSHub instances."""
        refs: list[tuple[str, str]] = []
        if not self.config.rss_instances:
            return refs
        handle = parse_username(username)
        async with create_async_client(self.config, timeout=6.0) as client:
            for base in self.config.rss_instances:
                base_clean = base.rstrip("/")
                if "rsshub" in base_clean.lower():
                    feed_url = f"{base_clean}/twitter/user/{handle}"
                else:
                    feed_url = f"{base_clean}/{handle}/rss"
                try:
                    resp = await client.get(feed_url)
                    if resp.status_code == 200 and "<rss" in resp.text[:500].lower():
                        for m in STATUS_URL_PATTERN.finditer(resp.text):
                            refs.append((m.group(1), m.group(2)))
                        if refs:
                            break
                except Exception:
                    continue
        return refs

    async def search(self, spec: SearchSpec) -> list[TweetRecord]:
        terms: list[str] = []
        if spec.query.strip():
            # Strip X-only operators that confuse web search engines
            cleaned = re.sub(
                r"(?:-?(?:filter|is|has):\S+|\b(?:min_faves|min_retweets|min_replies|since|until|lang):\S+)",
                "",
                spec.query,
            )
            cleaned = re.sub(r"\s+", " ", cleaned).strip()
            if cleaned:
                terms.append(cleaned)

        for tag in spec.hashtags:
            t = tag.lstrip("#").strip()
            if t:
                terms.append(f"#{t}")
        for m in spec.mentions:
            u = parse_username(m)
            if u:
                terms.append(f"@{u}")

        kw_part = " ".join(terms).strip()
        bing_queries: list[str] = []
        used_broad_user_fallback = False

        if spec.from_users:
            for u in spec.from_users[:4]:
                handle = parse_username(u)
                if handle:
                    if kw_part:
                        bing_queries.append(f"site:x.com/{handle}/status {kw_part}")
                    bing_queries.append(f"site:x.com/{handle}/status")
                    used_broad_user_fallback = bool(kw_part)
        else:
            if not kw_part:
                raise ProviderError("搜索关键词不能为空")
            bing_queries.append(f'site:x.com "status" {kw_part}')
            bing_queries.append(f'site:twitter.com "status" {kw_part}')

        pages = 3 if spec.limit > 15 else 2
        refs = await self._discover_via_bing_rss(bing_queries, pages_per_query=pages)
        if not refs:
            return []
        tweets = await self._hydrate_refs(refs, limit=max(spec.limit, 20))
        if used_broad_user_fallback and kw_part:
            kw_tokens = [tok.lower() for tok in re.split(r"\s+", kw_part) if tok and tok.upper() not in {"OR", "AND"}]
            matched = [
                tw for tw in tweets
                if any(tok in (tw.text or "").lower() or tok in (tw.article_title or "").lower() for tok in kw_tokens)
            ]
            if matched:
                tweets = matched
        return apply_local_filters(tweets, spec)

    async def get_user_profile(self, username: str) -> Optional[AuthorProfile]:
        handle = parse_username(username)
        if not handle:
            return None
        async with create_async_client(
            self.config,
            headers={"User-Agent": "XIntelBot/1.0 (+https://github.com/x-intel)"},
            timeout=15.0,
        ) as client:
            resp = await request_with_retry(client, "GET", f"https://api.fxtwitter.com/{handle}", retries=1)
        if resp.status_code == 200:
            payload = resp.json()
            user_raw = payload.get("user")
            if isinstance(user_raw, dict):
                return self._parse_fx_user(user_raw)

        # Fallback: discover one status from the user and extract full author metadata from fxtwitter tweet payload
        refs = await self._discover_via_bing_rss([f"site:x.com/{handle}/status"], pages_per_query=1)
        matching = [(u, tid) for (u, tid) in refs if u.lower() == handle.lower()][:3]
        if matching:
            tweets = await self._hydrate_refs(matching, limit=3)
            for tw in tweets:
                author_raw = tw.raw.get("author") if isinstance(tw.raw, dict) else None
                if isinstance(author_raw, dict) and str(author_raw.get("screen_name", "")).lower() == handle.lower():
                    return self._parse_fx_user(author_raw)
        return None

    async def get_user_tweets(
        self,
        username: str,
        *,
        limit: int = 20,
        include_replies: bool = False,
    ) -> tuple[Optional[AuthorProfile], list[TweetRecord]]:
        handle = parse_username(username)
        async with create_async_client(
            self.config,
            headers={"User-Agent": "XIntelBot/1.0 (+https://github.com/x-intel)"},
            timeout=15.0,
        ) as client:
            async def _direct_profile() -> Optional[AuthorProfile]:
                try:
                    resp = await request_with_retry(client, "GET", f"https://api.fxtwitter.com/{handle}", retries=1)
                    if resp.status_code == 200:
                        user_raw = resp.json().get("user")
                        if isinstance(user_raw, dict):
                            return self._parse_fx_user(user_raw)
                except Exception:
                    pass
                return None

            profile, rss_refs, bing_refs = await asyncio.gather(
                _direct_profile(),
                self._discover_via_rss_mirrors(handle),
                self._discover_via_bing_rss(
                    [f"site:x.com/{handle}/status", f"site:twitter.com/{handle}/status"],
                    pages_per_query=3 if limit > 12 else 2,
                ),
            )

        # Keep only refs belonging to this handle
        all_refs = [
            (u, tid)
            for (u, tid) in (rss_refs + bing_refs)
            if u.lower() == handle.lower()
        ]
        tweets = await self._hydrate_refs(all_refs, limit=limit)

        # Hydrate missing profile from the first hydrated tweet's author payload
        if profile is None:
            for tw in tweets:
                author_raw = tw.raw.get("author") if isinstance(tw.raw, dict) else None
                if isinstance(author_raw, dict) and str(author_raw.get("screen_name", "")).lower() == handle.lower():
                    profile = self._parse_fx_user(author_raw)
                    break

        if not include_replies:
            non_replies = [
                t for t in tweets
                if not t.is_reply or (t.in_reply_to_username or "").lower() == handle.lower()
            ]
            # In public discovery mode, keep discovered replies if filtering would otherwise yield nothing
            if non_replies:
                tweets = non_replies
        tweets.sort(key=lambda t: (t.created_timestamp, t.metrics.likes), reverse=True)
        return profile, tweets[:limit]

    async def get_tweet(self, tweet_id: str, username: Optional[str] = None) -> Optional[TweetRecord]:
        async with create_async_client(
            self.config,
            headers={"User-Agent": "XIntelBot/1.0 (+https://github.com/x-intel)"},
            timeout=15.0,
        ) as client:
            return await self._fetch_fx_tweet(client, tweet_id, username=username)

    async def get_thread(
        self,
        tweet_id: str,
        *,
        username: Optional[str] = None,
        max_replies: int = 30,
    ) -> ThreadResult:
        warnings: list[str] = []
        async with create_async_client(
            self.config,
            headers={"User-Agent": "XIntelBot/1.0 (+https://github.com/x-intel)"},
            timeout=15.0,
        ) as client:
            focus = await self._fetch_fx_tweet(client, tweet_id, username=username)
            if not focus:
                raise ProviderError(f"未能通过公开接口获取到推文 {tweet_id}")

            # Walk upward along replying_to_status chain to reconstruct ancestor thread
            chain: dict[str, TweetRecord] = {focus.tweet_id: focus}
            cursor = focus
            hops = 0
            while cursor.in_reply_to_tweet_id and hops < 25:
                parent_id = cursor.in_reply_to_tweet_id
                if parent_id in chain:
                    break
                parent = await self._fetch_fx_tweet(
                    client,
                    parent_id,
                    username=cursor.in_reply_to_username or cursor.author_username,
                )
                if not parent:
                    break
                chain[parent.tweet_id] = parent
                cursor = parent
                hops += 1

        root = min(chain.values(), key=lambda t: (t.created_timestamp or 10**12, int(t.tweet_id) if t.tweet_id.isdigit() else 0))
        author_lower = root.author_username.lower()
        thread_tweets = [t for t in chain.values() if t.author_username.lower() == author_lower]
        thread_tweets.sort(key=lambda t: (t.created_timestamp, int(t.tweet_id) if t.tweet_id.isdigit() else 0))
        for tw in thread_tweets:
            tw.conversation_id = root.tweet_id

        other_context = [t for t in chain.values() if t.tweet_id not in {x.tweet_id for x in thread_tweets}]
        warnings.append(
            "当前为免 Key 公开模式：已通过 FxTwitter 还原推文正文与向上回复链；"
            "如需深挖完整评论区高赞回复与作者向下续写，建议启用本地浏览器会话（browser）或配置 X API / TwitterAPI.io。"
        )

        return ThreadResult(
            root_tweet_id=root.tweet_id,
            focus_tweet=focus,
            thread_tweets=thread_tweets,
            replies=other_context[:max_replies],
            total_collected=len(thread_tweets) + len(other_context[:max_replies]),
            provider_used=self.name,
            warnings=warnings,
        )

    async def get_list_tweets(self, list_id: str, *, limit: int = 30) -> list[TweetRecord]:
        raise ProviderUnsupportedError(
            "免 Key 公开源不支持直接抓取 X List，请启用本地已登录浏览器会话（browser）或配置 X API / TwitterAPI.io / Apify。"
        )
