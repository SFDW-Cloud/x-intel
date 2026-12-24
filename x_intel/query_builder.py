"""X advanced search query compiler, URL/ID parsers, and post-fetch filters."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional

from .models import SearchSpec, TweetRecord

TWEET_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.|mobile\.)?"
    r"(?:x\.com|twitter\.com|fxtwitter\.com|vxtwitter\.com|fixupx\.com|xcancel\.com|nitter\.[^/\s]+)/"
    r"([A-Za-z0-9_]{1,30}|i/web)/status(?:es)?/(\d{1,25})",
    re.IGNORECASE,
)

USER_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.|mobile\.)?"
    r"(?:x\.com|twitter\.com|fxtwitter\.com|xcancel\.com|nitter\.[^/\s]+)/"
    r"@?([A-Za-z0-9_]{1,30})(?:[/?#]|$)",
    re.IGNORECASE,
)

LIST_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.|mobile\.)?(?:x\.com|twitter\.com)/i/lists/(\d{4,25})",
    re.IGNORECASE,
)

HASHTAG_RE = re.compile(r"(?:^|\s)#([A-Za-z0-9_\u4e00-\u9fff]+)")
MENTION_RE = re.compile(r"(?:^|\s)@([A-Za-z0-9_]{1,30})")
URL_RE = re.compile(r"https?://[^\s<>\"')]+")


def parse_tweet_ref(value: str) -> tuple[Optional[str], Optional[str]]:
    """Return (username_or_none, tweet_id) from a tweet URL or raw numeric tweet ID."""
    cleaned = (value or "").strip()
    if not cleaned:
        return None, None
    if cleaned.isdigit() and len(cleaned) >= 1:
        return None, cleaned
    m = TWEET_URL_RE.search(cleaned)
    if m:
        user, tid = m.group(1), m.group(2)
        if user.lower() in {"i/web", "i"}:
            user = None
        return user, tid
    digits = re.search(r"/status(?:es)?/(\d{1,25})", cleaned)
    if digits:
        return None, digits.group(1)
    return None, None


def parse_username(value: str) -> str:
    """Extract clean screen_name (without @) from handle or profile URL."""
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith("http://") or cleaned.startswith("https://") or "/" in cleaned:
        m = USER_URL_RE.search(cleaned)
        if m:
            candidate = m.group(1)
            if candidate.lower() not in {"i", "home", "explore", "search", "notifications", "messages"}:
                return candidate
    return cleaned.lstrip("@").strip("/")


def parse_list_id(value: str) -> str:
    """Extract numeric list ID from a list URL or raw ID."""
    cleaned = (value or "").strip()
    if cleaned.isdigit():
        return cleaned
    m = LIST_URL_RE.search(cleaned)
    if m:
        return m.group(1)
    m2 = re.search(r"(\d{5,25})", cleaned)
    return m2.group(1) if m2 else cleaned


def extract_entities_from_text(text: str) -> tuple[list[str], list[str], list[str]]:
    """Extract (hashtags, mentions, urls) from plain text."""
    hashtags = list(dict.fromkeys(HASHTAG_RE.findall(text or "")))
    mentions = list(dict.fromkeys(MENTION_RE.findall(text or "")))
    urls = list(dict.fromkeys(URL_RE.findall(text or "")))
    return hashtags, mentions, urls


def parse_any_datetime(value: str | int | float | None) -> tuple[str, int]:
    """Normalize Twitter RFC2822, ISO8601, or unix timestamp into (ISO UTC str, unix int)."""
    if value is None or value == "":
        return "", 0
    if isinstance(value, (int, float)):
        ts = int(value)
        if ts > 10_000_000_000:
            ts //= 1000
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z"), ts

    s = str(value).strip()
    if s.isdigit():
        return parse_any_datetime(int(s))

    # Try ISO 8601
    try:
        iso_norm = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso_norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z"), int(dt.timestamp())
    except ValueError:
        pass

    # Try RFC 2822 (e.g., "Tue Mar 21 20:50:14 +0000 2006")
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z"), int(dt.timestamp())
    except (TypeError, ValueError):
        pass

    return s, 0


def build_web_search_query(spec: SearchSpec) -> str:
    """Build standard X Web / twitterapi.io / Apify advanced search query syntax."""
    parts: list[str] = []
    if spec.query.strip():
        parts.append(spec.query.strip())

    if spec.from_users:
        users = [parse_username(u) for u in spec.from_users if parse_username(u)]
        if len(users) == 1:
            parts.append(f"from:{users[0]}")
        elif len(users) > 1:
            parts.append("(" + " OR ".join(f"from:{u}" for u in users) + ")")

    if spec.to_users:
        users = [parse_username(u) for u in spec.to_users if parse_username(u)]
        if len(users) == 1:
            parts.append(f"to:{users[0]}")
        elif len(users) > 1:
            parts.append("(" + " OR ".join(f"to:{u}" for u in users) + ")")

    for m in spec.mentions:
        u = parse_username(m)
        if u:
            parts.append(f"@{u}")

    for tag in spec.hashtags:
        cleaned = tag.lstrip("#").strip()
        if cleaned:
            parts.append(f"#{cleaned}")

    if spec.min_likes is not None and spec.min_likes > 0:
        parts.append(f"min_faves:{spec.min_likes}")
    if spec.min_retweets is not None and spec.min_retweets > 0:
        parts.append(f"min_retweets:{spec.min_retweets}")
    if spec.min_replies is not None and spec.min_replies > 0:
        parts.append(f"min_replies:{spec.min_replies}")

    if spec.lang.strip():
        parts.append(f"lang:{spec.lang.strip()}")
    if spec.since.strip():
        parts.append(f"since:{spec.since.strip()}")
    if spec.until.strip():
        parts.append(f"until:{spec.until.strip()}")

    if spec.exclude_retweets and "-filter:retweets" not in spec.query and "-is:retweet" not in spec.query:
        parts.append("-filter:retweets")
    if spec.exclude_replies and "-filter:replies" not in spec.query and "-is:reply" not in spec.query:
        parts.append("-filter:replies")
    if spec.only_links:
        parts.append("filter:links")
    if spec.only_media:
        parts.append("filter:media")

    return " ".join(parts).strip()


def build_x_api_v2_query(spec: SearchSpec) -> str:
    """Compile SearchSpec into X Official API v2 compatible search query.

    Note: X API v2 rejects min_faves/min_retweets/min_replies/since/until inside the query string,
    so those are handled via start_time/end_time params and local post-filtering.
    """
    parts: list[str] = []
    if spec.query.strip():
        # Strip web-only operators from user-supplied raw query if present
        cleaned = re.sub(r"\b(?:min_faves|min_retweets|min_replies|since|until):\S+", "", spec.query)
        cleaned = cleaned.replace("-filter:retweets", "-is:retweet").replace("-filter:replies", "-is:reply")
        cleaned = cleaned.replace("filter:links", "has:links").replace("filter:media", "has:media")
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if cleaned:
            parts.append(cleaned)

    if spec.from_users:
        users = [parse_username(u) for u in spec.from_users if parse_username(u)]
        if len(users) == 1:
            parts.append(f"from:{users[0]}")
        elif len(users) > 1:
            parts.append("(" + " OR ".join(f"from:{u}" for u in users) + ")")

    if spec.to_users:
        users = [parse_username(u) for u in spec.to_users if parse_username(u)]
        if len(users) == 1:
            parts.append(f"to:{users[0]}")
        elif len(users) > 1:
            parts.append("(" + " OR ".join(f"to:{u}" for u in users) + ")")

    for m in spec.mentions:
        u = parse_username(m)
        if u:
            parts.append(f"@{u}")

    for tag in spec.hashtags:
        cleaned = tag.lstrip("#").strip()
        if cleaned:
            parts.append(f"#{cleaned}")

    if spec.lang.strip():
        parts.append(f"lang:{spec.lang.strip()}")
    if spec.exclude_retweets and "-is:retweet" not in " ".join(parts):
        parts.append("-is:retweet")
    if spec.exclude_replies and "-is:reply" not in " ".join(parts):
        parts.append("-is:reply")
    if spec.only_links:
        parts.append("has:links")
    if spec.only_media:
        parts.append("has:media")

    return " ".join(parts).strip()


def apply_local_filters(tweets: list[TweetRecord], spec: SearchSpec) -> list[TweetRecord]:
    """Apply uniform engagement, language, date, and sorting rules across all providers."""
    since_ts: Optional[int] = None
    until_ts: Optional[int] = None
    if spec.since.strip():
        _, ts = parse_any_datetime(spec.since.strip() if "T" in spec.since else f"{spec.since.strip()}T00:00:00Z")
        if ts:
            since_ts = ts
    if spec.until.strip():
        _, ts = parse_any_datetime(spec.until.strip() if "T" in spec.until else f"{spec.until.strip()}T23:59:59Z")
        if ts:
            until_ts = ts

    allowed_authors = {parse_username(u).lower() for u in spec.from_users if parse_username(u)}
    filtered: list[TweetRecord] = []

    for tw in tweets:
        if allowed_authors and tw.author_username.lower() not in allowed_authors:
            continue
        if spec.exclude_retweets and tw.is_retweet:
            continue
        if spec.exclude_replies and tw.is_reply:
            continue
        if spec.min_likes is not None and tw.metrics.likes < spec.min_likes:
            continue
        if spec.min_retweets is not None and tw.metrics.retweets < spec.min_retweets:
            continue
        if spec.min_replies is not None and tw.metrics.replies < spec.min_replies:
            continue
        if spec.lang.strip() and tw.lang and tw.lang.lower() != spec.lang.strip().lower():
            continue
        if spec.only_links and not tw.urls:
            continue
        if spec.only_media and not tw.media:
            continue
        if since_ts is not None and tw.created_timestamp and tw.created_timestamp < since_ts:
            continue
        if until_ts is not None and tw.created_timestamp and tw.created_timestamp > until_ts:
            continue
        filtered.append(tw)

    if spec.sort == "latest":
        filtered.sort(key=lambda t: (t.created_timestamp, t.metrics.likes), reverse=True)
    else:
        filtered.sort(
            key=lambda t: (t.metrics.likes + t.metrics.retweets * 2 + t.metrics.replies, t.created_timestamp),
            reverse=True,
        )

    return filtered[: spec.limit]
