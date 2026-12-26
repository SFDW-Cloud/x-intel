"""Unified Pydantic domain models for tweets, profiles, threads, watchlist, and search specs."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class MediaItem(BaseModel):
    type: str = "photo"
    url: str = ""
    preview_url: str = ""
    alt_text: str = ""
    width: Optional[int] = None
    height: Optional[int] = None


class TweetMetrics(BaseModel):
    likes: int = 0
    retweets: int = 0
    replies: int = 0
    quotes: int = 0
    bookmarks: int = 0
    views: Optional[int] = None


class AuthorProfile(BaseModel):
    user_id: str = ""
    username: str = ""
    display_name: str = ""
    description: str = ""
    followers_count: int = 0
    following_count: int = 0
    tweet_count: int = 0
    verified: bool = False
    verified_type: str = ""
    protected: bool = False
    avatar_url: str = ""
    banner_url: str = ""
    website: str = ""
    location: str = ""
    created_at: str = ""
    profile_url: str = ""
    pinned_tweet_id: str = ""
    source_provider: str = ""
    collected_at: str = Field(default_factory=utc_now_iso)
    raw: dict[str, Any] = Field(default_factory=dict)


class TweetRecord(BaseModel):
    tweet_id: str
    url: str = ""
    text: str = ""
    author_username: str = ""
    author_name: str = ""
    author_id: str = ""
    author_followers: int = 0
    author_verified: bool = False
    author_avatar: str = ""
    created_at: str = ""
    created_timestamp: int = 0
    lang: str = ""
    conversation_id: str = ""
    in_reply_to_tweet_id: str = ""
    in_reply_to_username: str = ""
    is_retweet: bool = False
    is_quote: bool = False
    is_reply: bool = False
    is_article: bool = False
    article_title: str = ""
    metrics: TweetMetrics = Field(default_factory=TweetMetrics)
    hashtags: list[str] = Field(default_factory=list)
    mentions: list[str] = Field(default_factory=list)
    urls: list[str] = Field(default_factory=list)
    media: list[MediaItem] = Field(default_factory=list)
    quoted_tweet: Optional[dict[str, Any]] = None
    community_note: Optional[str] = None
    source_provider: str = ""
    collected_at: str = Field(default_factory=utc_now_iso)
    tags: list[str] = Field(default_factory=list)
    notes: str = ""
    velocity: Optional[dict[str, Any]] = None
    raw: dict[str, Any] = Field(default_factory=dict)

    def compact_dict(self, include_raw: bool = False) -> dict[str, Any]:
        data = self.model_dump()
        if not include_raw:
            data.pop("raw", None)
        if data.get("velocity") is None:
            try:
                from .growth_lens import compute_tweet_velocity

                vel = compute_tweet_velocity(data)
                if vel.get("available"):
                    data["velocity"] = vel
            except Exception:
                pass
        return data


class SearchSpec(BaseModel):
    query: str = ""
    from_users: list[str] = Field(default_factory=list)
    to_users: list[str] = Field(default_factory=list)
    mentions: list[str] = Field(default_factory=list)
    hashtags: list[str] = Field(default_factory=list)
    min_likes: Optional[int] = None
    min_retweets: Optional[int] = None
    min_replies: Optional[int] = None
    lang: str = ""
    since: str = ""
    until: str = ""
    exclude_retweets: bool = True
    exclude_replies: bool = False
    only_links: bool = False
    only_media: bool = False
    sort: Literal["top", "latest"] = "top"
    limit: int = Field(default=20, ge=1, le=200)
    provider: str = "auto"


class ThreadResult(BaseModel):
    root_tweet_id: str = ""
    focus_tweet: Optional[TweetRecord] = None
    thread_tweets: list[TweetRecord] = Field(default_factory=list)
    replies: list[TweetRecord] = Field(default_factory=list)
    total_collected: int = 0
    provider_used: str = ""
    warnings: list[str] = Field(default_factory=list)


class WatchTarget(BaseModel):
    id: Optional[int] = None
    target_type: Literal["user", "list", "search"]
    value: str
    label: str = ""
    provider_override: str = "auto"
    interval_minutes: int = 60
    enabled: bool = True
    last_synced_at: str = ""
    last_status: str = ""
    tags: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)


class ProviderHealth(BaseModel):
    name: str
    display_name: str
    configured: bool
    available: bool
    requires_key: bool
    supports_search: bool = True
    supports_user_timeline: bool = True
    supports_thread_replies: bool = True
    supports_list: bool = True
    detail: str = ""
