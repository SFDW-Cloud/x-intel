#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
x_graphql.py — High-performance async read-only X.com Web GraphQL engine (2026-12 protocol).

Highlights:
- Async HTTP connection pooling (`httpx.AsyncClient`) with automatic Windows/env proxy discovery
- Persistent `guest_token` disk cache with automatic refresh on 401/403
- Sub-millisecond (~0.7ms) headless offline `x-client-transaction-id` daemon (`tools/make_txid.mjs --daemon`)
  invoked automatically on demand when logged-in endpoints require it
- Deep dual-schema parser supporting both 2026 GraphQL nodes (`core`/`details`/`counts`/`media_entities2`)
  and legacy nodes (`legacy.full_text`/`extended_entities`), plus X Articles, Note Tweets, Quote Tweets,
  Community Notes, structured Thread vs. Replies separation, Users, Lists, Communities, and Typeahead
- Automatic Bottom-cursor pagination with deduplication
- Strict read-only enforcement (blocks `mutation` operations)
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import os
from pathlib import Path
import platform
import re
import time
from typing import Any, Callable, Literal, Optional
import urllib.parse

import httpx

HERE = Path(__file__).resolve().parent
ASSETS_DIR = HERE / "xrev_assets"
CACHE_DIR = HERE.parent / "data" / "xrev_cache"

WEB_BEARER = (
    "AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs"
    "%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"
)
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)

GUEST_TOKEN_TTL_SECONDS = 9000  # 2.5 hours

TRACKED_SESSION_COOKIES = {
    "auth_token",
    "ct0",
    "twid",
    "kdt",
    "att",
    "lang",
    "guest_id",
    "guest_id_ads",
    "guest_id_marketing",
    "personalization_id",
    "__cf_bm",
}


def parse_set_cookie_header(raw_header: str, now_ts: Optional[float] = None) -> Optional[dict[str, Any]]:
    """Parse an HTTP `Set-Cookie` header into Playwright-compatible cookie metadata with numeric `expires`."""
    if not raw_header or "=" not in raw_header:
        return None
    parts = [p.strip() for p in raw_header.split(";") if p.strip()]
    if not parts or "=" not in parts[0]:
        return None
    name, value = parts[0].split("=", 1)
    name = name.strip()
    value = value.strip()
    if not name:
        return None

    now = now_ts if now_ts is not None else time.time()
    domain = ".x.com"
    path = "/"
    expires: Optional[float] = None
    max_age: Optional[int] = None
    secure = True
    http_only = name in {"auth_token", "kdt", "att"}
    same_site = "Lax"

    for attr in parts[1:]:
        low = attr.lower()
        if low == "secure":
            secure = True
        elif low == "httponly":
            http_only = True
        elif "=" in attr:
            ak, av = attr.split("=", 1)
            ak_low = ak.strip().lower()
            av_clean = av.strip()
            if ak_low == "domain" and av_clean:
                domain = av_clean if av_clean.startswith(".") else f".{av_clean}"
            elif ak_low == "path" and av_clean:
                path = av_clean
            elif ak_low == "samesite" and av_clean:
                cap = av_clean.capitalize()
                if cap in {"Lax", "Strict", "None"}:
                    same_site = cap
            elif ak_low == "max-age":
                try:
                    max_age = int(av_clean)
                except ValueError:
                    pass
            elif ak_low == "expires" and av_clean:
                try:
                    dt = parsedate_to_datetime(av_clean)
                    dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
                    expires = float(dt.timestamp())
                except Exception:
                    pass

    if max_age is not None:
        expires = float(now + max_age) if max_age > 0 else 0.0

    return {
        "name": name,
        "value": value,
        "domain": domain,
        "path": path,
        "expires": expires,
        "httpOnly": http_only,
        "secure": secure,
        "sameSite": same_site,
    }


class XGraphQLError(Exception):
    def __init__(self, status: int, body: str, op: str = "") -> None:
        self.status = status
        self.body = body
        self.op = op
        super().__init__(f"HTTP {status} [{op}]: {body[:320]}")


class XAuthRequiredError(XGraphQLError):
    """Raised when an operation requires X_AUTH_TOKEN + X_CT0 session cookies."""


def detect_system_proxy() -> Optional[str]:
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        val = os.environ.get(key, "").strip()
        if val:
            return val
    if platform.system().lower() == "windows":
        try:
            import winreg  # type: ignore

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as k:
                enabled, _ = winreg.QueryValueEx(k, "ProxyEnable")
                if int(enabled) == 1:
                    srv, _ = winreg.QueryValueEx(k, "ProxyServer")
                    s = str(srv).strip()
                    if not s:
                        return None
                    if "=" in s:
                        mp = dict(p.split("=", 1) for p in s.split(";") if "=" in p)
                        s = mp.get("https") or mp.get("http") or next(iter(mp.values()), "")
                    if s and "://" not in s:
                        s = f"http://{s}"
                    return s or None
        except Exception:
            return None
    return None


def normalize_datetime(val: str | int | float | None) -> tuple[str, int]:
    """Convert unix ms, unix s, ISO8601, or Twitter RFC2822 into (ISO8601 UTC str, unix seconds)."""
    if val is None or val == "":
        return "", 0
    if isinstance(val, (int, float)):
        ts = int(val)
        if ts > 10_000_000_000:
            ts //= 1000
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z"), ts
    s = str(val).strip()
    if s.isdigit():
        return normalize_datetime(int(s))
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z"), int(dt.timestamp())
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(s)
        dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z"), int(dt.timestamp())
    except Exception:
        return s, 0


TWITTER_EPOCH_MS = 1288834974657

# Verified Guest-200 operations that return full public payloads without burning logged-in cookie quota
GUEST_PREFERRED_OPS: set[str] = {
    "TweetResultByRestId",
    "ArticleByTweetId",
    "articleReaderModeByTweetIdQuery",
    "TweetDetail",
    "UserByScreenName",
    "userIdRedirectQuery",
    "UserHighlightsTweets",
    "UserOriginalsTimeline",
    "GlobalTrendingTimelineLoggedOut",
    "GlobalTrendingSearchTimelineLoggedOut",
    "CommunityByRestId",
    "CommunityTweetsLoggedOutTimeline",
    "communityTimelineRankedQuery",
    "communityTimelineMediaQuery",
    "creatorSubscribeLoggedOutQuery",
    "creatorSubscribeSlotQuery",
    "broadcastChatSessionSendersQuery",
    "tweetEditHistoryQuery",
    "TickerPostsQuery",
}


def snowflake_to_ms(tweet_id: str | int | None) -> Optional[int]:
    """Decode an X Snowflake tweet ID (>= 2^22) into exact UTC unix milliseconds."""
    if tweet_id is None:
        return None
    s = str(tweet_id).strip()
    if not s.isdigit():
        return None
    val = int(s)
    if val < (1 << 22):
        return None
    return (val >> 22) + TWITTER_EPOCH_MS


def _default_value_for_missing_var(var_name: str) -> Any:
    """Heuristic default filler for HTTP 422 missing-variable auto-healing in `x_raw_query`."""
    low = var_name.lower()
    if low in {"cursor", "after", "before", "referrer", "controllerdata", "ruxcontext", "rankingmode"}:
        return None
    if low in {"count", "limit", "first"}:
        return 20
    if low.startswith(("with", "include", "is", "has", "enable")):
        return True
    if low.endswith("ids") or low in {"userids", "restids", "seentweetids"}:
        return []
    if "screenname" in low:
        return "jack"
    if "communityid" in low:
        return "1493446837214187523"
    if low.endswith("id") or low in {"rest_id", "restid", "tweetid", "focaltweetid", "userid"}:
        return "20"
    if "query" in low:
        return "AI"
    if low == "product":
        return "Top"
    return ""


# ==================== Sub-millisecond Headless TxId Daemon ====================


class TxIdDaemon:
    """Manages a persistent background `node tools/make_txid.mjs --daemon` worker (~0.7ms/txid)."""

    def __init__(self, script_path: Optional[Path] = None) -> None:
        self.script_path = script_path or (ASSETS_DIR / "make_txid.mjs")
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._lock = asyncio.Lock()
        self._req_id = 0

    async def _ensure_started(self) -> asyncio.subprocess.Process:
        if self._proc is not None and self._proc.returncode is None:
            return self._proc
        if not self.script_path.is_file():
            raise FileNotFoundError(f"make_txid.mjs not found at {self.script_path}")
        env = os.environ.copy()
        sys_proxy = detect_system_proxy()
        if sys_proxy and not env.get("HTTPS_PROXY") and not env.get("https_proxy"):
            env["HTTPS_PROXY"] = sys_proxy
            env["HTTP_PROXY"] = sys_proxy
        env["NO_PROXY"] = "127.0.0.1,localhost"
        env["no_proxy"] = "127.0.0.1,localhost"
        self._proc = await asyncio.create_subprocess_exec(
            "node",
            str(self.script_path),
            "--daemon",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        return self._proc

    async def generate(self, path: str, method: str = "GET") -> Optional[str]:
        async with self._lock:
            try:
                proc = await self._ensure_started()
                assert proc.stdin and proc.stdout
                self._req_id += 1
                payload = json.dumps({"id": self._req_id, "path": path, "method": method}) + "\n"
                proc.stdin.write(payload.encode("utf-8"))
                await proc.stdin.drain()
                raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=30.0)
                if not raw_line:
                    self._proc = None
                    return None
                resp = json.loads(raw_line.decode("utf-8", "replace"))
                return str(resp["txid"]) if resp.get("ok") and resp.get("txid") else None
            except Exception:
                await self.close()
                return None

    async def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.returncode is None:
            try:
                if proc.stdin:
                    proc.stdin.write(b'{"cmd":"quit"}\n')
                    await proc.stdin.drain()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


# ==================== Deep 2026 + Legacy GraphQL Parsers ====================


def walk_nodes(obj: Any):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from walk_nodes(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk_nodes(v)


def parse_user_node(u: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Parse both 2026 User GraphQL node and legacy User node into a unified dictionary."""
    if not isinstance(u, dict):
        return None
    if u.get("__typename") == "UserUnavailable":
        return None
    if u.get("__typename") != "User" and not ("relationship_counts" in u or ("legacy" in u and "followers_count" in (u.get("legacy") or {}))):
        return None

    rest_id = str(u.get("rest_id") or "")
    core = u.get("core") if isinstance(u.get("core"), dict) else {}
    legacy = u.get("legacy") if isinstance(u.get("legacy"), dict) else {}
    screen_name = str(core.get("screen_name") or legacy.get("screen_name") or "")
    if not screen_name and not rest_id:
        return None

    display_name = str(core.get("name") or legacy.get("name") or screen_name)
    bio = str(((u.get("profile_bio") or {}).get("description")) or legacy.get("description") or "")
    rel = u.get("relationship_counts") if isinstance(u.get("relationship_counts"), dict) else {}
    tw_cnts = u.get("tweet_counts") if isinstance(u.get("tweet_counts"), dict) else {}
    verif = u.get("verification") if isinstance(u.get("verification"), dict) else {}
    avatar_obj = u.get("avatar") if isinstance(u.get("avatar"), dict) else {}
    banner_obj = u.get("banner") if isinstance(u.get("banner"), dict) else {}
    loc_obj = u.get("location") if isinstance(u.get("location"), dict) else {}
    priv_obj = u.get("privacy") if isinstance(u.get("privacy"), dict) else {}

    created_ms_raw = core.get("created_at_ms")
    created_raw = core.get("created_at") or created_ms_raw or legacy.get("created_at")
    created_iso, created_ts = normalize_datetime(created_raw)
    created_ms = (
        int(created_ms_raw)
        if isinstance(created_ms_raw, (int, float)) or (isinstance(created_ms_raw, str) and created_ms_raw.isdigit())
        else (created_ts * 1000 if created_ts > 0 else 0)
    )

    website = ""
    url_ents = (((legacy.get("entities") or {}).get("url") or {}).get("urls")) or []
    if url_ents and isinstance(url_ents[0], dict):
        website = str(url_ents[0].get("expanded_url") or url_ents[0].get("url") or "")

    pinned_list = legacy.get("pinned_tweet_ids_str") or []
    pinned_id = str(pinned_list[0]) if pinned_list else ""

    return {
        "user_id": rest_id,
        "username": screen_name,
        "display_name": display_name,
        "description": bio,
        "followers_count": int(rel.get("followers") if rel.get("followers") is not None else (legacy.get("followers_count") or 0)),
        "following_count": int(rel.get("following") if rel.get("following") is not None else (legacy.get("friends_count") or 0)),
        "tweet_count": int(tw_cnts.get("tweets") if tw_cnts.get("tweets") is not None else (legacy.get("statuses_count") or 0)),
        "verified": bool(verif.get("is_blue_verified") or u.get("is_blue_verified") or verif.get("verified") or legacy.get("verified")),
        "verified_type": str(verif.get("verified_type") or legacy.get("verified_type") or ""),
        "protected": bool(priv_obj.get("protected") or legacy.get("protected")),
        "avatar_url": str(avatar_obj.get("image_url") or legacy.get("profile_image_url_https") or ""),
        "banner_url": str(banner_obj.get("image_url") or legacy.get("profile_banner_url") or ""),
        "location": str(loc_obj.get("location") or legacy.get("location") or ""),
        "website": website,
        "created_at": created_iso,
        "created_at_ms": created_ms,
        "pinned_tweet_id": pinned_id,
        "profile_url": f"https://x.com/{screen_name}" if screen_name else "",
    }


def _extract_article_content(node: dict[str, Any]) -> tuple[bool, str, str]:
    """Extract (is_article, title, full_body) if the tweet carries an X Article."""
    art = node.get("article")
    if not isinstance(art, dict):
        return False, "", ""
    res = ((art.get("article_results") or {}).get("result")) or art
    if not isinstance(res, dict):
        return False, "", ""
    title = str(res.get("title") or "")
    blocks = (((res.get("content_state") or res.get("content") or {}).get("blocks"))) or []
    paras = [str(b.get("text") or "").strip() for b in blocks if isinstance(b, dict) and b.get("text")]
    preview = str(res.get("preview_text") or "")
    body = "\n\n".join(paras) if paras else preview
    if not title and not body:
        return False, "", ""
    return True, title, body


def _extract_media_list(node: dict[str, Any], legacy: dict[str, Any]) -> list[dict[str, Any]]:
    raw_media = (
        node.get("media_entities2")
        or ((legacy.get("extended_entities") or {}).get("media"))
        or ((legacy.get("entities") or {}).get("media"))
        or []
    )
    items: list[dict[str, Any]] = []
    for m in raw_media:
        if not isinstance(m, dict):
            continue
        mtype = str(m.get("type") or "photo")
        preview = str(m.get("media_url_https") or m.get("url") or "")
        best_url = preview
        vinfo = m.get("video_info")
        if isinstance(vinfo, dict):
            mp4s = [
                v
                for v in (vinfo.get("variants") or [])
                if isinstance(v, dict) and v.get("content_type") == "video/mp4" and v.get("url")
            ]
            if mp4s:
                best = max(mp4s, key=lambda v: int(v.get("bitrate") or 0))
                best_url = str(best["url"])
        orig_info = m.get("original_info") if isinstance(m.get("original_info"), dict) else {}
        items.append(
            {
                "type": mtype,
                "url": best_url,
                "preview_url": preview,
                "alt_text": str(m.get("ext_alt_text") or ""),
                "width": orig_info.get("width"),
                "height": orig_info.get("height"),
            }
        )
    return items


def parse_tweet_node(node: dict[str, Any], _depth: int = 0) -> Optional[dict[str, Any]]:
    """Parse a 2026 or legacy GraphQL Tweet node into a rich normalized dict."""
    if not isinstance(node, dict) or _depth > 2:
        return None
    if node.get("__typename") == "TweetWithVisibilityResults" and isinstance(node.get("tweet"), dict):
        node = node["tweet"]
    if node.get("__typename") in {"TweetTombstone", "TweetUnavailable"}:
        return None

    details = node.get("details") if isinstance(node.get("details"), dict) else {}
    legacy = node.get("legacy") if isinstance(node.get("legacy"), dict) else {}

    tid = str(node.get("rest_id") or details.get("id_str") or legacy.get("id_str") or "")
    if not tid or not tid.isdigit():
        return None

    # Full text resolution: X Article > Note Tweet > 2026 details.full_text > legacy.full_text
    is_article, article_title, article_body = _extract_article_content(node)
    note_text = ((((node.get("note_tweet") or {}).get("note_tweet_results")) or {}).get("result") or {}).get("text")
    base_text = str(note_text or details.get("full_text") or legacy.get("full_text") or "")
    if is_article and article_body:
        text = f"{article_title}\n\n{article_body}".strip() if article_title else article_body
    else:
        text = base_text

    if not text and not is_article:
        return None

    # Author
    core = node.get("core") if isinstance(node.get("core"), dict) else {}
    ur = ((core.get("user_results") or {}).get("result")) if isinstance(core.get("user_results"), dict) else None
    author = parse_user_node(ur) if isinstance(ur, dict) else None
    username = (author or {}).get("username") or ""
    author_name = (author or {}).get("display_name") or ""
    author_id = (author or {}).get("user_id") or str(legacy.get("user_id_str") or "")

    # Timestamp (with Snowflake millisecond fallback when historical/compact nodes omit created_at)
    created_raw = details.get("created_at_ms") or details.get("created_at") or legacy.get("created_at")
    if not created_raw:
        created_raw = snowflake_to_ms(tid)
    created_iso, created_ts = normalize_datetime(created_raw)

    # Counts & views
    counts = node.get("counts") if isinstance(node.get("counts"), dict) else {}
    views_node = node.get("views")
    views_val: Optional[int] = None
    if isinstance(views_node, dict) and views_node.get("count") is not None:
        if str(views_node["count"]).isdigit():
            views_val = int(views_node["count"])
    elif isinstance(counts.get("views"), (int, str)) and str(counts.get("views")).isdigit():
        views_val = int(counts["views"])

    # Entities (2026 top-level/details arrays + legacy.entities fallback)
    leg_ents = legacy.get("entities") if isinstance(legacy.get("entities"), dict) else {}
    raw_hashtags = details.get("hashtag_entities") or node.get("hashtag_entities") or leg_ents.get("hashtags") or []
    raw_mentions = node.get("mention_entities") or details.get("mention_entities") or leg_ents.get("user_mentions") or []
    raw_urls = node.get("url_entities") or details.get("url_entities") or leg_ents.get("urls") or []

    hashtags = [str(h.get("text") or h.get("tag") or "") for h in raw_hashtags if isinstance(h, dict) and (h.get("text") or h.get("tag"))]
    mentions = [
        str(m.get("screen_name") or m.get("username") or "")
        for m in raw_mentions
        if isinstance(m, dict) and (m.get("screen_name") or m.get("username"))
    ]
    urls = [
        str(u.get("expanded_url") or u.get("url") or "")
        for u in raw_urls
        if isinstance(u, dict) and (u.get("expanded_url") or u.get("url"))
    ]

    # Expand t.co links inside text for cleaner AI consumption
    for u in raw_urls:
        if isinstance(u, dict) and u.get("url") and u.get("expanded_url"):
            text = text.replace(str(u["url"]), str(u["expanded_url"]))

    media = _extract_media_list(node, legacy)

    # Reply & Conversation metadata
    conv_id = str(
        details.get("conversation_id_str")
        or node.get("conversation_id_str")
        or legacy.get("conversation_id_str")
        or tid
    )
    reply_to_id = str(
        details.get("in_reply_to_status_id_str")
        or node.get("in_reply_to_status_id_str")
        or legacy.get("in_reply_to_status_id_str")
        or ""
    )
    reply_to_user = str(
        details.get("in_reply_to_screen_name")
        or node.get("in_reply_to_screen_name")
        or legacy.get("in_reply_to_screen_name")
        or ""
    )

    # Quoted tweet
    quoted_obj = None
    q_res = (
        ((node.get("quoted_status_result") or {}).get("result"))
        or ((node.get("quoted_tweet_results") or {}).get("result"))
    )
    if isinstance(q_res, dict):
        q_parsed = parse_tweet_node(q_res, _depth=_depth + 1)
        if q_parsed:
            quoted_obj = {
                "tweet_id": q_parsed["tweet_id"],
                "author_username": q_parsed["author_username"],
                "author_name": q_parsed["author_name"],
                "text": q_parsed["text"],
                "url": q_parsed["url"],
                "likes": q_parsed["metrics"]["likes"],
            }

    is_retweet = bool(
        node.get("retweeted_status_result")
        or node.get("retweeted_tweet_results")
        or legacy.get("retweeted_status_result")
        or text.startswith("RT @")
    )

    # Community Note (Birdwatch)
    community_note = None
    bw = node.get("birdwatch_pivot")
    if isinstance(bw, dict):
        sub = bw.get("subtitle")
        if isinstance(sub, dict) and sub.get("text"):
            community_note = str(sub["text"])

    return {
        "tweet_id": tid,
        "url": f"https://x.com/{username or 'i'}/status/{tid}",
        "text": text,
        "author_username": username,
        "author_name": author_name,
        "author_id": author_id,
        "author_followers": int((author or {}).get("followers_count") or 0),
        "author_verified": bool((author or {}).get("verified")),
        "author_avatar": str((author or {}).get("avatar_url") or ""),
        "author": author,
        "created_at": created_iso,
        "created_timestamp": created_ts,
        "lang": str(details.get("lang") or legacy.get("lang") or ""),
        "conversation_id": conv_id,
        "in_reply_to_tweet_id": reply_to_id,
        "in_reply_to_username": reply_to_user,
        "is_retweet": is_retweet,
        "is_quote": bool(quoted_obj or legacy.get("is_quote_status")),
        "is_reply": bool(reply_to_id),
        "is_article": is_article,
        "article_title": article_title,
        "metrics": {
            "likes": int(counts.get("favorite_count") if counts.get("favorite_count") is not None else (legacy.get("favorite_count") or 0)),
            "retweets": int(counts.get("retweet_count") if counts.get("retweet_count") is not None else (legacy.get("retweet_count") or 0)),
            "replies": int(counts.get("reply_count") if counts.get("reply_count") is not None else (legacy.get("reply_count") or 0)),
            "quotes": int(counts.get("quote_count") if counts.get("quote_count") is not None else (legacy.get("quote_count") or 0)),
            "bookmarks": int(counts.get("bookmark_count") if counts.get("bookmark_count") is not None else (legacy.get("bookmark_count") or 0)),
            "views": views_val,
        },
        "hashtags": list(dict.fromkeys(hashtags)),
        "mentions": list(dict.fromkeys(mentions)),
        "urls": list(dict.fromkeys(urls)),
        "media": media,
        "quoted_tweet": quoted_obj,
        "community_note": community_note,
    }


def extract_timeline_entries(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Find all Timeline `entries` arrays inside a GraphQL response."""
    entries: list[dict[str, Any]] = []
    for d in walk_nodes(data):
        if isinstance(d, dict) and d.get("__typename") in {"TimelineAddEntries", "TimelineReplaceEntry"}:
            if isinstance(d.get("entries"), list):
                entries.extend(e for e in d["entries"] if isinstance(e, dict))
            elif isinstance(d.get("entry"), dict):
                entries.append(d["entry"])
    return entries


def extract_cursors(data: dict[str, Any]) -> dict[str, str]:
    """Extract Top / Bottom / ShowMore pagination cursors across 2026 & legacy formats."""
    cursors: dict[str, str] = {}
    for d in walk_nodes(data):
        if not isinstance(d, dict):
            continue
        ctype = d.get("cursorType") or d.get("cursor_type")
        cval = d.get("value")
        if ctype and isinstance(cval, str) and cval:
            cursors.setdefault(str(ctype), cval)
        cur_sub = d.get("cursor")
        if isinstance(cur_sub, dict) and cur_sub.get("value"):
            ct = str(cur_sub.get("cursorType") or cur_sub.get("cursor_type") or "Bottom")
            cursors.setdefault(ct, str(cur_sub["value"]))
        eid = str(d.get("entryId") or d.get("entry_id") or "")
        if eid.startswith("cursor-bottom"):
            content = d.get("content") or {}
            val = content.get("value") or ((content.get("itemContent") or {}).get("value"))
            if isinstance(val, str) and val:
                cursors.setdefault("Bottom", val)
    return cursors


def extract_tweets_ordered(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract primary timeline tweets in order without flattening nested quoted_status_result as standalone items."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    entries = extract_timeline_entries(data)
    if entries:
        for entry in entries:
            content = entry.get("content") or {}
            typename = content.get("__typename")
            if typename == "TimelineTimelineItem":
                tr = (((content.get("itemContent") or {}).get("tweet_results")) or {}).get("result")
                if isinstance(tr, dict):
                    parsed = parse_tweet_node(tr)
                    if parsed and parsed["tweet_id"] not in seen:
                        seen.add(parsed["tweet_id"])
                        out.append(parsed)
            elif typename == "TimelineTimelineModule":
                for it in content.get("items") or []:
                    tr = (((((it or {}).get("item") or {}).get("itemContent")) or {}).get("tweet_results") or {}).get("result")
                    if isinstance(tr, dict):
                        parsed = parse_tweet_node(tr)
                        if parsed and parsed["tweet_id"] not in seen:
                            seen.add(parsed["tweet_id"])
                            out.append(parsed)

    if out:
        return out

    # Fallback for single-tweet queries (`TweetResultByRestId`, `ArticleByTweetId`, etc.)
    for d in walk_nodes(data):
        if isinstance(d, dict) and d.get("__typename") in {"Tweet", "TweetWithVisibilityResults"}:
            parsed = parse_tweet_node(d)
            if parsed and parsed["tweet_id"] not in seen:
                seen.add(parsed["tweet_id"])
                out.append(parsed)
    return out


_NEXT_DATA_RE = re.compile(r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)


def parse_syndication_timeline_html(html_text: str, fallback_handle: str = "") -> list[dict[str, Any]]:
    """Parse `syndication.twitter.com/srv/timeline-profile/screen-name/<h>?dnt=true&lang=en` HTML into normalized tweet dicts."""
    if not html_text:
        return []
    m = _NEXT_DATA_RE.search(html_text)
    if not m:
        return []
    try:
        payload = json.loads(m.group(1))
    except Exception:
        return []

    entries = (
        (((payload.get("props") or {}).get("pageProps") or {}).get("timeline") or {}).get("entries")
        or []
    )
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "tweet":
            continue
        tw = ((entry.get("content") or {}).get("tweet")) if isinstance(entry.get("content"), dict) else None
        if not isinstance(tw, dict):
            continue
        tid = str(tw.get("id_str") or tw.get("id") or "").strip()
        if not tid.isdigit() or tid in seen:
            continue

        u = tw.get("user") if isinstance(tw.get("user"), dict) else {}
        uname = str(u.get("screen_name") or fallback_handle or "").strip()
        created_iso, created_ts = normalize_datetime(tw.get("created_at"))
        text = str(tw.get("full_text") or tw.get("text") or "").strip()

        ents = tw.get("entities") if isinstance(tw.get("entities"), dict) else {}
        hashtags = [str(h["text"]) for h in (ents.get("hashtags") or []) if isinstance(h, dict) and h.get("text")]
        mentions = [
            str(um["screen_name"])
            for um in (ents.get("user_mentions") or [])
            if isinstance(um, dict) and um.get("screen_name")
        ]
        urls: list[str] = []
        for uo in ents.get("urls") or []:
            if isinstance(uo, dict):
                eu = str(uo.get("expanded_url") or uo.get("url") or "").strip()
                tu = str(uo.get("url") or "").strip()
                if eu:
                    urls.append(eu)
                    if tu and tu in text:
                        text = text.replace(tu, eu)

        media = _extract_media_list(
            {"media_entities2": tw.get("mediaDetails")} if isinstance(tw.get("mediaDetails"), list) else {},
            tw,
        )

        reply_to_id = str(tw.get("in_reply_to_status_id_str") or "").strip()
        reply_to_user = str(tw.get("in_reply_to_screen_name") or "").strip()
        quoted_raw = tw.get("quoted_tweet")
        quoted_obj: Optional[dict[str, Any]] = None
        if isinstance(quoted_raw, dict) and (quoted_raw.get("id_str") or quoted_raw.get("id")):
            q_tid = str(quoted_raw.get("id_str") or quoted_raw.get("id"))
            q_u = quoted_raw.get("user") if isinstance(quoted_raw.get("user"), dict) else {}
            q_handle = str(q_u.get("screen_name") or "")
            quoted_obj = {
                "tweet_id": q_tid,
                "author_username": q_handle,
                "author_name": str(q_u.get("name") or q_handle),
                "text": str(quoted_raw.get("full_text") or quoted_raw.get("text") or ""),
                "url": f"https://x.com/{q_handle or 'i'}/status/{q_tid}",
                "likes": int(quoted_raw.get("favorite_count") or 0),
            }

        seen.add(tid)
        out.append(
            {
                "tweet_id": tid,
                "url": f"https://x.com/{uname or 'i'}/status/{tid}",
                "text": text,
                "author_username": uname,
                "author_name": str(u.get("name") or uname),
                "author_id": str(u.get("id_str") or u.get("id") or ""),
                "author_followers": int(u.get("followers_count") or 0),
                "author_verified": bool(u.get("is_blue_verified") or u.get("verified")),
                "author_avatar": str(u.get("profile_image_url_https") or ""),
                "created_at": created_iso,
                "created_timestamp": created_ts,
                "lang": str(tw.get("lang") or ""),
                "conversation_id": str(tw.get("conversation_id_str") or tid),
                "in_reply_to_tweet_id": reply_to_id,
                "in_reply_to_username": reply_to_user,
                "is_retweet": text.startswith("RT @"),
                "is_quote": bool(quoted_obj),
                "is_reply": bool(reply_to_id),
                "is_article": False,
                "article_title": "",
                "metrics": {
                    "likes": int(tw.get("favorite_count") or 0),
                    "retweets": int(tw.get("retweet_count") or 0),
                    "replies": int(tw.get("reply_count") or 0),
                    "quotes": int(tw.get("quote_count") or 0),
                    "bookmarks": int(tw.get("bookmark_count") or 0),
                    "views": None,
                },
                "hashtags": list(dict.fromkeys(hashtags)),
                "mentions": list(dict.fromkeys(mentions)),
                "urls": list(dict.fromkeys(urls)),
                "media": media,
                "quoted_tweet": quoted_obj,
                "community_note": None,
            }
        )
    return out


def extract_users_ordered(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract ordered User profiles from People search, Followers/Following, or Retweeters timelines."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    entries = extract_timeline_entries(data)
    for entry in entries:
        content = entry.get("content") or {}
        ur = (((content.get("itemContent") or {}).get("user_results")) or {}).get("result")
        if isinstance(ur, dict):
            u = parse_user_node(ur)
            if u and (u["username"] or u["user_id"]):
                key = (u["username"] or u["user_id"]).lower()
                if key not in seen:
                    seen.add(key)
                    out.append(u)

    if out:
        return out

    for d in walk_nodes(data):
        if isinstance(d, dict) and d.get("__typename") == "User":
            u = parse_user_node(d)
            if u and (u["username"] or u["user_id"]):
                key = (u["username"] or u["user_id"]).lower()
                if key not in seen:
                    seen.add(key)
                    out.append(u)
    return out


def parse_thread_detail(data: dict[str, Any], focal_id: str) -> dict[str, Any]:
    """Parse `TweetDetail` response into structured focal tweet, author thread chain, and top replies."""
    all_tweets = extract_tweets_ordered(data)
    focal = next((t for t in all_tweets if t["tweet_id"] == str(focal_id)), all_tweets[0] if all_tweets else None)
    if not focal:
        return {"focal_tweet": None, "thread_tweets": [], "replies": [], "cursors": extract_cursors(data)}

    author_lower = (focal.get("author_username") or "").lower()
    thread_tweets: list[dict[str, Any]] = []
    replies: list[dict[str, Any]] = []

    for tw in all_tweets:
        tw_author = (tw.get("author_username") or "").lower()
        if author_lower and tw_author == author_lower:
            thread_tweets.append(tw)
        else:
            replies.append(tw)

    thread_tweets.sort(key=lambda t: (t["created_timestamp"], int(t["tweet_id"]) if t["tweet_id"].isdigit() else 0))
    replies.sort(key=lambda t: (t["metrics"]["likes"], t["metrics"]["retweets"], t["created_timestamp"]), reverse=True)

    return {
        "root_tweet_id": thread_tweets[0]["tweet_id"] if thread_tweets else focal["tweet_id"],
        "focal_tweet": focal,
        "thread_tweets": thread_tweets,
        "replies": replies,
        "cursors": extract_cursors(data),
    }


def extract_lists(data: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for d in walk_nodes(data):
        if not isinstance(d, dict):
            continue
        lid = str(d.get("id_str") or d.get("rest_id") or "")
        if d.get("__typename") == "List" and lid.isdigit():
            # 2026 List node (`TickerPostsQuery` product="Lists"): counts live in prose context fields
            if lid in seen:
                continue
            seen.add(lid)
            owner_res = (((d.get("owner_results") or {}).get("result"))) or {}
            owner = parse_user_node(owner_res) if isinstance(owner_res, dict) else None
            mc = re.search(r"([\d,]+)\s+members", str(d.get("members_context") or ""))
            fc = re.search(r"([\d,]+)\s+followers", str(d.get("followers_context") or ""))
            out.append(
                {
                    "list_id": lid,
                    "name": str(d.get("name") or ""),
                    "description": str(d.get("description") or ""),
                    "member_count": int(mc.group(1).replace(",", "")) if mc else 0,
                    "subscriber_count": int(fc.group(1).replace(",", "")) if fc else 0,
                    "mode": str(d.get("accessibility") or "Public"),
                    "owner_username": (owner or {}).get("username", ""),
                    "url": f"https://x.com/i/lists/{lid}",
                }
            )
            continue
        if (d.get("__typename") == "TwitterList" or ("member_count" in d and "name" in d)) and lid.isdigit():
            if lid in seen:
                continue
            seen.add(lid)
            owner_res = (((d.get("user_results") or {}).get("result"))) or {}
            owner = parse_user_node(owner_res) if isinstance(owner_res, dict) else None
            out.append(
                {
                    "list_id": lid,
                    "name": str(d.get("name") or ""),
                    "description": str(d.get("description") or ""),
                    "member_count": int(d.get("member_count") or 0),
                    "subscriber_count": int(d.get("subscriber_count") or 0),
                    "mode": str(d.get("mode") or "Public"),
                    "owner_username": (owner or {}).get("username", ""),
                    "url": f"https://x.com/i/lists/{lid}",
                }
            )
    return out


def extract_communities(data: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for d in walk_nodes(data):
        if isinstance(d, dict) and d.get("__typename") == "Community":
            cid = str(d.get("rest_id") or d.get("id_str") or "")
            if not cid or cid in seen:
                continue
            seen.add(cid)
            created_iso, _ = normalize_datetime(d.get("created_at"))
            creator_res = (((d.get("creator_results") or {}).get("result"))) or {}
            creator = parse_user_node(creator_res) if isinstance(creator_res, dict) else None
            topic_obj = d.get("primary_community_topic") if isinstance(d.get("primary_community_topic"), dict) else {}
            raw_rules = d.get("rules") if isinstance(d.get("rules"), list) else []
            rules = [
                {
                    "name": str(r.get("name") or "").strip(),
                    "description": str(r.get("description") or "").strip(),
                }
                for r in raw_rules
                if isinstance(r, dict) and (r.get("name") or r.get("description"))
            ]
            out.append(
                {
                    "community_id": cid,
                    "name": str(d.get("name") or ""),
                    "description": str(d.get("description") or ""),
                    "topic": str(topic_obj.get("topic_name") or ""),
                    "member_count": int(d.get("member_count") or 0),
                    "moderator_count": int(d.get("moderator_count") or 0),
                    "created_at": created_iso,
                    "creator_username": (creator or {}).get("username", ""),
                    "role": str(d.get("role") or ""),
                    "rules": rules,
                    "url": f"https://x.com/i/communities/{cid}",
                }
            )
    return out


# ==================== Async Native GraphQL Client ====================


class XGraphQLClient:
    """Async X.com Web GraphQL client supporting both Guest (zero-key) and Auth Cookie modes."""

    def __init__(
        self,
        *,
        auth_token: Optional[str] = None,
        ct0: Optional[str] = None,
        cookie_pool: Optional[list[dict[str, Any]]] = None,
        on_cookie_refresh: Optional[Callable[[dict[str, Any], list[dict[str, Any]]], None]] = None,
        proxy: Optional[str] = "auto",
        txid_mode: Literal["off", "on_demand", "always"] = "on_demand",
        explicit_txid: Optional[str] = None,
        prefer_guest: bool = True,
        timeout: float = 25.0,
        assets_dir: Optional[Path] = None,
        cache_dir: Optional[Path] = None,
    ) -> None:
        self.assets_dir = Path(assets_dir) if assets_dir else ASSETS_DIR
        self.cache_dir = Path(cache_dir) if cache_dir else CACHE_DIR
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.prefer_guest = prefer_guest

        pv_path = self.assets_dir / "pv_map.json"
        if not pv_path.is_file():
            raise FileNotFoundError(f"pv_map.json not found at {pv_path}")
        self.ops: dict[str, dict[str, Any]] = json.loads(pv_path.read_text(encoding="utf-8"))

        meta_path = self.assets_dir / "guest_ops_meta.json"
        if not meta_path.is_file():
            meta_path = ASSETS_DIR / "guest_ops_meta.json"
        self.op_args_map: dict[str, list[str]] = {}
        self.guest_200_ops: set[str] = set(GUEST_PREFERRED_OPS)
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(meta.get("op_args"), dict):
                    self.op_args_map = {str(k): list(v) for k, v in meta["op_args"].items() if isinstance(v, list)}
                if isinstance(meta.get("guest_200_ops"), list):
                    self.guest_200_ops.update(str(x) for x in meta["guest_200_ops"] if x)
            except Exception:
                pass

        self.traffic_stats: dict[str, int] = {
            "guest_calls": 0,
            "auth_calls": 0,
            "guest_rotations": 0,
            "auth_quota_saved_calls": 0,
        }

        self.auth_token = (auth_token if auth_token is not None else os.environ.get("X_AUTH_TOKEN", "")).strip()
        self.ct0 = (ct0 if ct0 is not None else os.environ.get("X_CT0", "")).strip()

        # Build deduplicated multi-account pool for round-robin, 429 failover & Set-Cookie auto-renewal
        self._accounts: list[dict[str, Any]] = []
        seen_toks: set[str] = set()
        for item in cookie_pool or []:
            tok = str(item.get("auth_token") or "").strip()
            if tok and tok not in seen_toks:
                seen_toks.add(tok)
                extra = dict(item.get("extra_cookies") or {}) if isinstance(item.get("extra_cookies"), dict) else {}
                self._accounts.append(
                    {
                        "label": str(item.get("label") or f"acc_{len(self._accounts)+1}"),
                        "auth_token": tok,
                        "ct0": str(item.get("ct0") or "").strip(),
                        "extra_cookies": extra,
                        "source": str(item.get("source") or "pool"),
                    }
                )
        if self.auth_token and self.auth_token not in seen_toks:
            self._accounts.append(
                {
                    "label": "primary",
                    "auth_token": self.auth_token,
                    "ct0": self.ct0,
                    "extra_cookies": {},
                    "source": "primary",
                }
            )
        self._pool_idx: int = 0
        self._cooldown_until: dict[str, float] = {}
        self._auth_failures: dict[str, dict[str, Any]] = {}
        self._last_persist_ts: dict[str, float] = {}
        self.on_cookie_refresh = on_cookie_refresh

        self.txid_mode = txid_mode
        self.explicit_txid = explicit_txid
        self.timeout = timeout

        if proxy is None or proxy.lower() == "none":
            self.resolved_proxy: Optional[str] = None
        elif proxy.lower() == "auto":
            self.resolved_proxy = detect_system_proxy()
        else:
            self.resolved_proxy = proxy

        self._http: Optional[httpx.AsyncClient] = None
        self._http_loop: Optional[asyncio.AbstractEventLoop] = None
        self._py_txid: Optional[Any] = None
        self._txid_daemon: Optional[TxIdDaemon] = None
        self._guest_token: Optional[str] = None
        self._guest_token_ts: float = 0.0

    @property
    def is_authenticated(self) -> bool:
        return bool(self._accounts)

    @property
    def pool_size(self) -> int:
        return len(self._accounts)

    def _build_cookie_header(self, acc: dict[str, Any]) -> str:
        jar: dict[str, str] = {}
        extra = acc.get("extra_cookies")
        if isinstance(extra, dict):
            for k, v in extra.items():
                if k and v:
                    jar[str(k)] = str(v)
        if acc.get("auth_token"):
            jar["auth_token"] = str(acc["auth_token"])
        if acc.get("ct0"):
            jar["ct0"] = str(acc["ct0"])
        return "; ".join(f"{k}={v}" for k, v in jar.items() if v)

    def _harvest_set_cookies(
        self,
        resp: httpx.Response,
        acc: Optional[dict[str, Any]],
        *,
        force_persist: bool = False,
    ) -> list[dict[str, Any]]:
        """Capture `Set-Cookie` rotation (`ct0`, `twid`, `att`, `kdt`, etc.) & rolling expiry extensions."""
        if acc is None:
            return []
        raw_headers = resp.headers.get_list("set-cookie")
        if not raw_headers:
            return []

        now = time.time()
        parsed_updates: list[dict[str, Any]] = []
        critical_value_changed = False
        expiry_extended = False
        extra = acc.setdefault("extra_cookies", {})

        for raw in raw_headers:
            parsed = parse_set_cookie_header(raw, now_ts=now)
            if not parsed:
                continue
            cname = parsed["name"]
            cval = parsed["value"]
            if cname not in TRACKED_SESSION_COOKIES:
                continue
            # Ignore cookie deletion directives (`value == ""` or `expires == 0`) so a transient error doesn't wipe disk auth_token
            if not cval or (parsed["expires"] is not None and parsed["expires"] <= 0):
                continue

            parsed_updates.append(parsed)
            if cname == "ct0" and cval != acc.get("ct0"):
                acc["ct0"] = cval
                critical_value_changed = True
            elif cname == "auth_token" and cval != acc.get("auth_token"):
                acc["auth_token"] = cval
                critical_value_changed = True
            else:
                if extra.get(cname) != cval and cname in {"twid", "kdt", "att"}:
                    critical_value_changed = True
                extra[cname] = cval

            if parsed["expires"] and parsed["expires"] > now + 86400:
                expiry_extended = True

        tok_key = str(acc.get("auth_token") or "")
        should_persist = bool(
            parsed_updates
            and self.on_cookie_refresh is not None
            and (
                force_persist
                or critical_value_changed
                or (expiry_extended and (now - self._last_persist_ts.get(tok_key, 0.0)) >= 60.0)
            )
        )
        if should_persist and self.on_cookie_refresh:
            self._last_persist_ts[tok_key] = now
            try:
                self.on_cookie_refresh(acc, parsed_updates)
            except Exception:
                pass
        return parsed_updates

    async def _bootstrap_or_renew_home(self, acc: dict[str, Any]) -> list[dict[str, Any]]:
        """Hit `https://x.com/home` with session cookies to trigger server-side rolling cookie renewal & fresh `ct0`."""
        client = self._client()
        resp = await client.get(
            "https://x.com/home",
            headers={
                "user-agent": DEFAULT_UA,
                "accept": "text/html,application/xhtml+xml,*/*",
                "cookie": self._build_cookie_header(acc),
                "referer": "https://x.com/",
            },
        )
        return self._harvest_set_cookies(resp, acc, force_persist=True)

    def _pick_account(self) -> Optional[dict[str, Any]]:
        if not self._accounts:
            return None
        now = time.time()
        n = len(self._accounts)
        for _ in range(n):
            acc = self._accounts[self._pool_idx % n]
            self._pool_idx = (self._pool_idx + 1) % n
            tok = acc["auth_token"]
            if self._cooldown_until.get(tok, 0.0) <= now and tok not in self._auth_failures:
                return acc
        # Second pass: allow accounts not known to be permanently expired
        healthy = [a for a in self._accounts if a["auth_token"] not in self._auth_failures]
        pool = healthy if healthy else self._accounts
        return min(pool, key=lambda a: self._cooldown_until.get(a["auth_token"], 0.0))

    def _client(self) -> httpx.AsyncClient:
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        loop_mismatch = (
            running_loop is not None
            and self._http_loop is not None
            and (self._http_loop is not running_loop or self._http_loop.is_closed())
        )
        if self._http is None or self._http.is_closed or loop_mismatch:
            kwargs: dict[str, Any] = {
                "headers": {
                    "user-agent": DEFAULT_UA,
                    "accept": "*/*",
                    "accept-language": "en-US,en;q=0.9,zh-CN;q=0.8",
                    "referer": "https://x.com/",
                    "content-type": "application/json",
                },
                "timeout": httpx.Timeout(self.timeout),
                "follow_redirects": True,
            }
            if self.resolved_proxy:
                kwargs["proxy"] = self.resolved_proxy
            self._http = httpx.AsyncClient(**kwargs)
            self._http_loop = running_loop
        return self._http

    async def close(self) -> None:
        if self._http and not self._http.is_closed:
            await self._http.aclose()
        self._http = None
        if self._txid_daemon:
            await self._txid_daemon.close()
            self._txid_daemon = None

    async def __aenter__(self) -> "XGraphQLClient":
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        await self.close()

    # ---------- Guest token persistence ----------

    def _guest_cache_file(self) -> Path:
        return self.cache_dir / "guest_token.json"

    async def get_guest_token(self, refresh: bool = False) -> str:
        now = time.time()
        if not refresh and self._guest_token and (now - self._guest_token_ts) < GUEST_TOKEN_TTL_SECONDS:
            return self._guest_token

        cache_file = self._guest_cache_file()
        if not refresh and cache_file.is_file():
            try:
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                tok = str(cached.get("guest_token") or "")
                ts = float(cached.get("ts") or 0)
                if tok and (now - ts) < GUEST_TOKEN_TTL_SECONDS:
                    self._guest_token = tok
                    self._guest_token_ts = ts
                    return tok
            except Exception:
                pass

        client = self._client()
        resp = await client.post(
            "https://api.x.com/1.1/guest/activate.json",
            headers={"authorization": f"Bearer {WEB_BEARER}"},
        )
        if resp.status_code != 200:
            raise XGraphQLError(resp.status_code, resp.text, "guest/activate")
        tok = str(resp.json()["guest_token"])
        self._guest_token = tok
        self._guest_token_ts = now
        try:
            cache_file.write_text(json.dumps({"guest_token": tok, "ts": now}), encoding="utf-8")
        except OSError:
            pass
        return tok

    async def _get_txid(self, path: str, method: str = "GET") -> Optional[str]:
        if self.explicit_txid:
            return self.explicit_txid
        # Priority 1: Pure-Python 0.006ms generator (zero Node/Chrome overhead, byte-verified against ca0cb9d7eb5e3.js)
        try:
            if self._py_txid is None:
                from .txid_pure import PyTxIdEngine

                seed_path = self.assets_dir / "txid_seed.html"
                if not seed_path.is_file():
                    seed_path = ASSETS_DIR / "txid_seed.html"
                self._py_txid = PyTxIdEngine(seed_html_path=seed_path)
            tx = self._py_txid.generate(path, method=method)
            if tx:
                return tx
        except Exception:
            self._py_txid = None

        # Priority 2: Fallback to Node/Chrome headless daemon
        if self._txid_daemon is None:
            candidate = self.assets_dir / "make_txid.mjs"
            if not candidate.is_file():
                candidate = self.assets_dir.parent / "tools" / "make_txid.mjs"
            self._txid_daemon = TxIdDaemon(candidate)
        return await self._txid_daemon.generate(path, method)

    async def call(
        self,
        op: str,
        variables: Optional[dict[str, Any]] = None,
        *,
        require_auth: bool = False,
        force_guest: bool = False,
        auto_heal_422: bool = False,
        _healed_422: bool = False,
    ) -> dict[str, Any]:
        if op not in self.ops:
            raise KeyError(f"Unknown GraphQL operation {op!r}")
        info = self.ops[op]
        if info.get("kind") == "mutation":
            raise PermissionError(f"Operation {op!r} is a write mutation; XGraphQLClient is strictly read-only.")

        # Guest-First quota saver: automatically route full-capable public reads through rotating guest_tokens!
        auto_guest = (
            self.prefer_guest
            and not require_auth
            and not force_guest
            and op in GUEST_PREFERRED_OPS
        )
        use_auth = self.is_authenticated and not (force_guest or auto_guest)
        if require_auth and not use_auth:
            raise XAuthRequiredError(
                401,
                f"Operation {op!r} requires logged-in cookies (X_AUTH_TOKEN + X_CT0).",
                op,
            )

        if auto_guest and self.is_authenticated:
            self.traffic_stats["auth_quota_saved_calls"] += 1
        if use_auth:
            self.traffic_stats["auth_calls"] += 1
        else:
            self.traffic_stats["guest_calls"] += 1

        vars_merged: dict[str, Any] = {pv_key: False for pv_key in info.get("pv", [])}
        if "__relay_internal__pv__xclientsfeaturesappviewerisloggedinrelayprovider" in vars_merged:
            vars_merged["__relay_internal__pv__xclientsfeaturesappviewerisloggedinrelayprovider"] = use_auth
        if auto_heal_422 and op in self.op_args_map:
            for known_arg in self.op_args_map[op]:
                if known_arg not in (variables or {}):
                    vars_merged.setdefault(known_arg, _default_value_for_missing_var(known_arg))
        if variables:
            vars_merged.update(variables)

        path = f"/i/api/graphql/{info['queryId']}/{op}"
        encoded_vars = urllib.parse.quote(json.dumps(vars_merged, separators=(",", ":")))
        url = f"https://x.com{path}?variables={encoded_vars}"

        headers: dict[str, str] = {
            "authorization": f"Bearer {WEB_BEARER}",
            "x-twitter-active-user": "yes",
            "x-twitter-client-language": "en",
        }
        active_acc: Optional[dict[str, Any]] = None
        if use_auth:
            active_acc = self._pick_account()
            assert active_acc is not None
            if not active_acc.get("ct0"):
                # Auto-bootstrap missing ct0 from x.com/home before issuing GraphQL call
                try:
                    await self._bootstrap_or_renew_home(active_acc)
                except Exception:
                    pass
            headers["x-twitter-auth-type"] = "OAuth2Session"
            headers["cookie"] = self._build_cookie_header(active_acc)
            if active_acc.get("ct0"):
                headers["x-csrf-token"] = str(active_acc["ct0"])
            if self.txid_mode == "always" or self.explicit_txid:
                txid = await self._get_txid(path)
                if txid:
                    headers["x-client-transaction-id"] = txid
        else:
            headers["x-guest-token"] = await self.get_guest_token()

        client = self._client()
        resp: Optional[httpx.Response] = None
        csrf_healed_once = False
        max_attempts = max(3, min(len(self._accounts) + 1, 6)) if use_auth else 5
        for attempt in range(max_attempts):
            resp = await client.get(url, headers=headers)
            if use_auth and active_acc is not None:
                prev_ct0 = active_acc.get("ct0")
                self._harvest_set_cookies(resp, active_acc)
                if resp.status_code == 200 and active_acc["auth_token"] in self._auth_failures:
                    self._auth_failures.pop(active_acc["auth_token"], None)

                # Self-heal 403 CSRF mismatch (code 353) via Set-Cookie rotation or x.com/home handshake
                if resp.status_code == 403 and not csrf_healed_once:
                    body_low = resp.text.lower()
                    if "csrf" in body_low or '"code":353' in body_low or active_acc.get("ct0") != prev_ct0:
                        csrf_healed_once = True
                        if active_acc.get("ct0") == prev_ct0:
                            try:
                                await self._bootstrap_or_renew_home(active_acc)
                            except Exception:
                                pass
                        headers["cookie"] = self._build_cookie_header(active_acc)
                        if active_acc.get("ct0"):
                            headers["x-csrf-token"] = str(active_acc["ct0"])
                        continue

                # Record genuine 401/403 auth expiration/lock & fail over to next account in pool if available
                if resp.status_code in {401, 403}:
                    self._auth_failures[active_acc["auth_token"]] = {
                        "status": resp.status_code,
                        "detail": resp.text[:240],
                        "ts": time.time(),
                    }
                    if len(self._accounts) > 1 and attempt < max_attempts - 1:
                        next_acc = self._pick_account()
                        if next_acc and next_acc["auth_token"] != active_acc["auth_token"]:
                            active_acc = next_acc
                            headers["cookie"] = self._build_cookie_header(active_acc)
                            if active_acc.get("ct0"):
                                headers["x-csrf-token"] = str(active_acc["ct0"])
                            continue

            # Guest-mode 401/403/429 are scoped per guest_token (not per IP): rotate guest_token immediately with zero sleep!
            if not use_auth and resp.status_code in {401, 403, 429} and attempt < max_attempts - 1:
                self.traffic_stats["guest_rotations"] += 1
                headers["x-guest-token"] = await self.get_guest_token(refresh=True)
                continue
            if resp.status_code == 429 and use_auth and active_acc and len(self._accounts) > 1 and attempt < max_attempts - 1:
                # Cool down rate-limited account for 15 minutes and immediately fail over to next account in pool
                self._cooldown_until[active_acc["auth_token"]] = time.time() + 900.0
                active_acc = self._pick_account()
                if active_acc:
                    headers["cookie"] = self._build_cookie_header(active_acc)
                    if active_acc.get("ct0"):
                        headers["x-csrf-token"] = str(active_acc["ct0"])
                    continue
            if resp.status_code in {429, 502, 503, 504} and attempt < 2:
                await asyncio.sleep(1.2 * (2**attempt))
                continue
            # On-demand txid retry when logged-in request gets empty 404 without txid
            if (
                use_auth
                and resp.status_code == 404
                and not resp.text.strip()
                and "x-client-transaction-id" not in headers
                and self.txid_mode == "on_demand"
                and attempt == 0
            ):
                txid = await self._get_txid(path)
                if txid:
                    headers["x-client-transaction-id"] = txid
                    continue
            break

        assert resp is not None
        # Seamless fallback: if an auto-guest read hit 401/403/404 (e.g. age-gated/protected post) and auth cookies exist, retry authenticated
        if auto_guest and not force_guest and self.is_authenticated and resp.status_code in {401, 403, 404}:
            return await self.call(
                op,
                variables,
                require_auth=True,
                force_guest=False,
                auto_heal_422=auto_heal_422,
                _healed_422=_healed_422,
            )

        # HTTP 422 missing-variable auto-healer (inspired by xrev enumerate_guest_ops.py)
        if auto_heal_422 and not _healed_422 and resp.status_code == 422:
            missing_vars: list[str] = []
            for m in re.finditer(r'Variable\s+"?\$([A-Za-z0-9_]+)"?', resp.text):
                missing_vars.append(m.group(1))
            try:
                err_json = resp.json()
                for err in err_json.get("errors") or []:
                    pth = err.get("path") or []
                    if isinstance(pth, list) and len(pth) >= 2 and pth[0] == "variables":
                        missing_vars.append(str(pth[1]))
            except Exception:
                pass
            patched = dict(variables or {})
            added_any = False
            for mv in missing_vars:
                if mv and mv not in patched:
                    patched[mv] = _default_value_for_missing_var(mv)
                    added_any = True
            if added_any:
                return await self.call(
                    op,
                    patched,
                    require_auth=require_auth,
                    force_guest=force_guest,
                    auto_heal_422=True,
                    _healed_422=True,
                )

        if resp.status_code == 404 and not use_auth:
            raise XAuthRequiredError(
                404,
                f"Operation {op!r} is restricted to logged-in sessions (provide X_AUTH_TOKEN + X_CT0).",
                op,
            )
        if resp.status_code != 200:
            raise XGraphQLError(resp.status_code, resp.text, op)
        return resp.json()

    async def probe_and_renew_account(self, acc: dict[str, Any], *, renew_home: bool = True) -> dict[str, Any]:
        """Verify live OAuth2Session validity for a specific account & trigger rolling Set-Cookie expiry extension."""
        renewed_names: list[str] = []
        if renew_home:
            try:
                updates = await self._bootstrap_or_renew_home(acc)
                renewed_names = [u["name"] for u in updates]
            except Exception:
                pass

        info = self.ops["BookmarkTimeline"]
        vars_merged: dict[str, Any] = {pv_key: False for pv_key in info.get("pv", [])}
        if "__relay_internal__pv__xclientsfeaturesappviewerisloggedinrelayprovider" in vars_merged:
            vars_merged["__relay_internal__pv__xclientsfeaturesappviewerisloggedinrelayprovider"] = True
        vars_merged.update({"count": 1, "cursor": None})
        path = f"/i/api/graphql/{info['queryId']}/BookmarkTimeline"
        encoded_vars = urllib.parse.quote(json.dumps(vars_merged, separators=(",", ":")))
        url = f"https://x.com{path}?variables={encoded_vars}"

        headers: dict[str, str] = {
            "authorization": f"Bearer {WEB_BEARER}",
            "x-twitter-active-user": "yes",
            "x-twitter-client-language": "en",
            "x-twitter-auth-type": "OAuth2Session",
            "cookie": self._build_cookie_header(acc),
        }
        if acc.get("ct0"):
            headers["x-csrf-token"] = str(acc["ct0"])

        resp = await self._client().get(url, headers=headers)
        gql_updates = self._harvest_set_cookies(resp, acc, force_persist=True)
        for u in gql_updates:
            if u["name"] not in renewed_names:
                renewed_names.append(u["name"])

        if resp.status_code == 404 and not resp.text.strip():
            txid = await self._get_txid(path)
            if txid:
                headers["x-client-transaction-id"] = txid
                resp = await self._client().get(url, headers=headers)
                for u in self._harvest_set_cookies(resp, acc, force_persist=True):
                    if u["name"] not in renewed_names:
                        renewed_names.append(u["name"])

        raw_twid = urllib.parse.unquote(str((acc.get("extra_cookies") or {}).get("twid") or ""))
        uid = raw_twid.lstrip("u=").strip() if raw_twid.startswith("u=") else (raw_twid if raw_twid.isdigit() else "")
        resolved_username = ""
        if resp.status_code == 200 and uid:
            try:
                prof = await self.get_user_by_rest_id(uid)
                if prof and prof.get("username"):
                    resolved_username = str(prof["username"])
            except Exception:
                pass

        online_valid = resp.status_code == 200
        if online_valid:
            self._auth_failures.pop(acc["auth_token"], None)
            verdict = "VALID"
        elif resp.status_code == 429:
            online_valid = True
            verdict = "VALID_RATE_LIMITED_429"
        elif resp.status_code == 401:
            self._auth_failures[acc["auth_token"]] = {"status": 401, "detail": resp.text[:240], "ts": time.time()}
            verdict = "EXPIRED_OR_REVOKED_401"
        elif resp.status_code == 403:
            self._auth_failures[acc["auth_token"]] = {"status": 403, "detail": resp.text[:240], "ts": time.time()}
            verdict = "FORBIDDEN_OR_LOCKED_403"
        else:
            verdict = f"HTTP_{resp.status_code}"

        return {
            "label": acc.get("label") or "account",
            "online_valid": online_valid,
            "verdict": verdict,
            "http_status": resp.status_code,
            "user_id": uid,
            "username": resolved_username,
            "renewed_cookies": renewed_names,
            "error_detail": "" if resp.status_code == 200 else resp.text[:200],
        }

    # ---------- Pagination helper ----------

    async def _paginate_items(
        self,
        fetch_page: Callable[[Optional[str]], Any],
        extractor: Callable[[dict[str, Any]], list[dict[str, Any]]],
        id_key: str,
        limit: int,
        max_pages: Optional[int] = None,
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        collected: list[dict[str, Any]] = []
        seen: set[str] = set()
        used_cursors: set[str] = set()
        cursor: Optional[str] = None
        last_cursors: dict[str, str] = {}
        effective_max_pages = max_pages if max_pages is not None else max(10, (limit + 14) // 15 + 4)

        for _ in range(effective_max_pages):
            if len(collected) >= limit:
                break
            data = await fetch_page(cursor)
            batch = extractor(data)
            last_cursors = extract_cursors(data)
            added = 0
            for item in batch:
                val = str(item.get(id_key) or "")
                if val and val not in seen:
                    seen.add(val)
                    collected.append(item)
                    added += 1
            next_cur = last_cursors.get("Bottom")
            if not next_cur or next_cur in used_cursors or added == 0:
                break
            used_cursors.add(next_cur)
            cursor = next_cur

        return collected[:limit], last_cursors

    # ==================== Guest-Capable Read Operations (Zero Cookie / Zero Key) ====================

    async def get_tweet(self, tweet_id: str) -> Optional[dict[str, Any]]:
        data = await self.call("TweetResultByRestId", {"restId": str(tweet_id), "withFocalTweet": True})
        items = extract_tweets_ordered(data)
        target = next((it for it in items if it["tweet_id"] == str(tweet_id)), items[0] if items else None)
        if target and (target.get("is_article") or any("/i/article/" in u for u in (target.get("urls") or []))):
            if len(str(target.get("text") or "")) < 400:
                art = await self.get_article(tweet_id)
                if art and len(str(art.get("text") or "")) > len(str(target.get("text") or "")):
                    target["text"] = art["text"]
                    target["is_article"] = True
                    target["article_title"] = art.get("article_title") or target.get("article_title") or ""
        return target

    async def get_article(self, tweet_id: str) -> Optional[dict[str, Any]]:
        """Dual-path X Longform Article extraction (`ArticleByTweetId` + `articleReaderModeByTweetIdQuery` fallback)."""
        tid = str(tweet_id).strip()
        best: Optional[dict[str, Any]] = None
        for op in ("ArticleByTweetId", "articleReaderModeByTweetIdQuery"):
            if op not in self.ops:
                continue
            try:
                data = await self.call(op, {"restId": tid})
                items = extract_tweets_ordered(data)
                cand = next((it for it in items if it["tweet_id"] == tid), items[0] if items else None)
                if cand:
                    if best is None or len(str(cand.get("text") or "")) > len(str(best.get("text") or "")):
                        best = cand
                    if best and best.get("is_article") and len(str(best.get("text") or "")) >= 400:
                        break
            except Exception:
                continue
        return best

    async def get_tweet_detail(
        self,
        tweet_id: str,
        *,
        cursor: Optional[str] = None,
        max_replies: int = 40,
    ) -> dict[str, Any]:
        data = await self.call(
            "TweetDetail",
            {
                "focalTweetId": str(tweet_id),
                "withFocalTweet": True,
                "withRuxInjections": False,
                "referrer": None,
                "controllerData": None,
                "cursor": cursor,
                "rankingMode": None,
                "ruxContext": None,
            },
        )
        parsed = parse_thread_detail(data, str(tweet_id))
        parsed["replies"] = parsed["replies"][:max_replies]
        return parsed

    async def get_user(self, screen_name: str) -> Optional[dict[str, Any]]:
        clean = screen_name.lstrip("@").strip()
        data = await self.call(
            "UserByScreenName",
            {
                "screenName": clean,
                "withIdentity": True,
                "__relay_internal__pv__xclientsfeaturesappviewerisloggedinrelayprovider": True,
            },
        )
        users = extract_users_ordered(data)
        return users[0] if users else None

    async def get_user_by_rest_id(self, user_id: str) -> Optional[dict[str, Any]]:
        """Resolve numeric X User Rest ID -> screen_name -> full User profile (works in Guest mode!)."""
        uid = str(user_id).strip()
        data = await self.call("userIdRedirectQuery", {"userId": uid})
        res = (((data.get("data") or {}).get("user_result_by_rest_id")) or {}).get("result") or {}
        screen_name = str(((res.get("core") or {}).get("screen_name")) or ((res.get("legacy") or {}).get("screen_name")) or "")
        if screen_name:
            full = await self.get_user(screen_name)
            if full:
                if not full.get("user_id"):
                    full["user_id"] = uid
                return full
            return {"user_id": uid, "username": screen_name, "profile_url": f"https://x.com/{screen_name}"}
        return None

    async def get_global_trending(self, *, limit: int = 25, search_tab: bool = False) -> list[dict[str, Any]]:
        """Fetch live global trending posts on X (works in Guest mode without login!)."""
        op = "GlobalTrendingSearchTimelineLoggedOut" if search_tab else "GlobalTrendingTimelineLoggedOut"
        tweets, _ = await self._paginate_items(
            lambda cur: self.call(op, {"count": min(40, max(20, limit)), "cursor": cur}, force_guest=not self.is_authenticated),
            extract_tweets_ordered,
            "tweet_id",
            limit=limit,
            max_pages=4,
        )
        return tweets

    async def get_community_info(self, community_id: str) -> Optional[dict[str, Any]]:
        """Fetch public X Community metadata, member count, topic, and rules in Guest mode (`CommunityByRestId`)."""
        cid = str(community_id).strip()
        if not cid or "CommunityByRestId" not in self.ops:
            return None
        try:
            data = await self.call("CommunityByRestId", {"communityId": cid})
            comms = extract_communities(data)
            return comms[0] if comms else None
        except Exception:
            return None

    async def get_community_tweets(
        self,
        community_id: str,
        *,
        limit: int = 20,
        mode: Literal["latest", "ranked", "media"] = "latest",
    ) -> list[dict[str, Any]]:
        """Fetch public X Community posts in Guest mode (`latest`, `ranked` top posts, or `media` demo videos/screenshots)."""
        cid = str(community_id).strip()
        max_p = max(5, (limit + 19) // 20 + 2)
        if mode == "media" and "communityTimelineMediaQuery" in self.ops:
            tweets, _ = await self._paginate_items(
                lambda cur: self.call(
                    "communityTimelineMediaQuery",
                    {"communityId": cid, "count": min(40, max(20, limit)), "cursor": cur},
                ),
                extract_tweets_ordered,
                "tweet_id",
                limit=limit,
                max_pages=max_p,
            )
            return tweets

        if mode == "ranked" and "communityTimelineRankedQuery" in self.ops:
            tweets, _ = await self._paginate_items(
                lambda cur: self.call(
                    "communityTimelineRankedQuery",
                    {
                        "communityId": cid,
                        "count": min(40, max(20, limit)),
                        "cursor": cur,
                        "rankingMode": "Relevance",
                        "displayLocation": "Community",
                    },
                ),
                extract_tweets_ordered,
                "tweet_id",
                limit=limit,
                max_pages=max_p,
            )
            return tweets

        tweets, _ = await self._paginate_items(
            lambda cur: self.call(
                "CommunityTweetsLoggedOutTimeline",
                {"communityId": cid, "count": min(40, max(20, limit)), "cursor": cur},
            ),
            extract_tweets_ordered,
            "tweet_id",
            limit=limit,
            max_pages=max_p,
        )
        if not tweets and "communityTimelineRankedQuery" in self.ops:
            tweets, _ = await self._paginate_items(
                lambda cur: self.call(
                    "communityTimelineRankedQuery",
                    {
                        "communityId": cid,
                        "count": min(40, max(20, limit)),
                        "cursor": cur,
                        "rankingMode": "Recency",
                        "displayLocation": "Community",
                    },
                ),
                extract_tweets_ordered,
                "tweet_id",
                limit=limit,
                max_pages=max_p,
            )
        return tweets

    async def get_users_by_rest_ids(
        self,
        user_ids: list[str],
        *,
        hydrate_full: bool = False,
    ) -> list[dict[str, Any]]:
        """Batch-resolve numeric X `user_ids` in zero-login Guest mode via `broadcastChatSessionSendersQuery`."""
        cleaned_ids = list(dict.fromkeys(str(x).strip() for x in user_ids if str(x).strip().isdigit()))
        if not cleaned_ids:
            return []

        results: list[dict[str, Any]] = []
        seen_uid: set[str] = set()
        for i in range(0, len(cleaned_ids), 50):
            chunk = cleaned_ids[i : i + 50]
            try:
                data = await self.call("broadcastChatSessionSendersQuery", {"userIds": chunk})
                for u in extract_users_ordered(data):
                    uid = str(u.get("user_id") or "")
                    key = uid or str(u.get("username") or "").lower()
                    if key and key not in seen_uid:
                        seen_uid.add(key)
                        results.append(u)
            except Exception:
                continue

        if hydrate_full and results:
            sem = asyncio.Semaphore(6)

            async def _enrich(stub: dict[str, Any]) -> dict[str, Any]:
                uname = str(stub.get("username") or "").strip()
                if not uname:
                    return stub
                async with sem:
                    try:
                        full = await self.get_user(uname)
                        return full if full else stub
                    except Exception:
                        return stub

            results = list(await asyncio.gather(*(_enrich(u) for u in results)))
        return results

    async def get_creator_monetization(self, username_or_id: str) -> dict[str, Any]:
        """Inspect a creator's real paid subscriber count & subscriber-only posts in Guest mode."""
        raw = str(username_or_id or "").strip().lstrip("@")
        if not raw:
            raise ValueError("username_or_id cannot be empty")
        profile = await (self.get_user_by_rest_id(raw) if raw.isdigit() else self.get_user(raw))
        uid = str((profile or {}).get("user_id") or (raw if raw.isdigit() else ""))
        if not uid:
            raise ValueError(f"Could not resolve numeric user_id for {username_or_id!r}")

        data = await self.call("creatorSubscribeLoggedOutQuery", {"restId": uid})
        sub_root = ((data.get("data") or {}).get("subscriptions_by_author_id")) or {}
        pref = sub_root.get("user_preference_subscribers_and_post_count") or {}
        sub_cnt = int(pref.get("subscriber_count") or 0) if str(pref.get("subscriber_count") or "").isdigit() else 0
        sub_posts = (
            int(pref.get("subscriber_only_post_count") or 0)
            if str(pref.get("subscriber_only_post_count") or "").isdigit()
            else 0
        )
        followers = int((profile or {}).get("followers_count") or 0)
        per_10k = round(sub_cnt / (followers / 10000.0), 2) if followers > 0 else 0.0

        if sub_cnt >= 500 or (sub_cnt >= 50 and per_10k >= 8.0):
            tier = "TOP_MONETIZER"
            verdict = f"真金白银头部变现大号：{sub_cnt} 位真掏钱付费订户（每万粉转化 {per_10k} 人），粉丝含金量极高"
        elif sub_cnt > 0 or sub_posts > 0:
            tier = "ACTIVE_PAID_CREATOR"
            verdict = f"已开通付费订阅且有真实付费粉：{sub_cnt} 位付费订户 / {sub_posts} 条专属帖（每万粉转化 {per_10k} 人）"
        else:
            tier = "NO_PAID_SUBSCRIBERS"
            verdict = "当前无付费订阅订户（未开通订阅或无公开付费粉丝计数）"

        return {
            "user_id": uid,
            "username": (profile or {}).get("username") or "",
            "display_name": (profile or {}).get("display_name") or "",
            "followers_count": followers,
            "verified": bool((profile or {}).get("verified")),
            "has_paid_subscriptions": bool(sub_cnt > 0 or sub_posts > 0),
            "subscriber_count": sub_cnt,
            "subscriber_only_post_count": sub_posts,
            "paid_subscribers_per_10k_followers": per_10k,
            "monetization_tier": tier,
            "verdict": verdict,
        }

    async def find_account_origin(
        self,
        username_or_id: str,
        *,
        max_highlight_pages: int = 35,
        use_auth_search: bool = True,
    ) -> dict[str, Any]:
        """Account Archeology: pinpoint exact millisecond signup time, earliest reachable/first tweet, and fake-old-account signals."""
        raw = str(username_or_id or "").strip().lstrip("@")
        if not raw:
            raise ValueError("username_or_id cannot be empty")
        profile = await (self.get_user_by_rest_id(raw) if raw.isdigit() else self.get_user(raw))
        if not profile or not profile.get("username"):
            raise ValueError(f"User not found: {username_or_id!r}")

        handle = str(profile["username"])
        created_ms = int(profile.get("created_at_ms") or 0)
        created_iso = str(profile.get("created_at") or "")
        now_ms = int(time.time() * 1000)
        account_age_days = round((now_ms - created_ms) / 86_400_000.0, 1) if created_ms > 0 else 0.0

        candidates: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        method_used = "guest_highlights_deep_scan"
        auth_window_exhausted = False

        def _add_candidates(batch: list[dict[str, Any]]) -> None:
            for item in batch:
                tid = str(item.get("tweet_id") or "")
                if not tid or tid in seen_ids:
                    continue
                seen_ids.add(tid)
                sf_ms = snowflake_to_ms(tid)
                ts_sec = int(item.get("created_timestamp") or 0)
                item_ms = sf_ms if sf_ms is not None else (ts_sec * 1000 if ts_sec > 0 else 0)
                enriched = dict(item)
                enriched["_resolved_ms"] = item_ms
                candidates.append(enriched)

        # Path 1: Auth-accelerated time-window sniper right after exact signup timestamp (1~3 queries!)
        if use_auth_search and self.is_authenticated and created_ms > 0 and not profile.get("protected"):
            join_dt = datetime.fromtimestamp(created_ms / 1000.0, tz=timezone.utc)
            since_str = (join_dt - timedelta(days=1)).strftime("%Y-%m-%d")
            for span_days in (30, 180, 730, 2190, 6000):
                until_dt = min(datetime.now(timezone.utc) + timedelta(days=1), join_dt + timedelta(days=span_days))
                until_str = until_dt.strftime("%Y-%m-%d")
                q = f"from:{handle} since:{since_str} until:{until_str}"
                try:
                    batch = await self.search_tweets(q, product="Latest", limit=40)
                except Exception:
                    break
                if batch:
                    method_used = f"auth_time_window_sniper(+{span_days}d)"
                    _add_candidates(batch)
                    # If window had >= 18 posts, binary-tighten `until:` to 2 days after earliest hit to guarantee true #1 post
                    if len(batch) >= 18 and candidates:
                        earliest_so_far = min(
                            candidates,
                            key=lambda x: (x["_resolved_ms"] or 10**18, int(x["tweet_id"]) if str(x["tweet_id"]).isdigit() else 10**22),
                        )
                        if earliest_so_far["_resolved_ms"] > 0:
                            tight_until = (
                                datetime.fromtimestamp(earliest_so_far["_resolved_ms"] / 1000.0, tz=timezone.utc)
                                + timedelta(days=2)
                            ).strftime("%Y-%m-%d")
                            if tight_until < until_str:
                                try:
                                    tight_batch = await self.search_tweets(
                                        f"from:{handle} since:{since_str} until:{tight_until}",
                                        product="Latest",
                                        limit=40,
                                    )
                                    _add_candidates(tight_batch)
                                    if len(tight_batch) < 38:
                                        auth_window_exhausted = True
                                except Exception:
                                    pass
                    else:
                        auth_window_exhausted = True
                    break
                if until_dt >= datetime.now(timezone.utc):
                    break

        # Path 2: Zero-cookie Guest deep Highlights bottom scan + syndication + originals fallback
        if not candidates:
            hl_limit = max(40, max_highlight_pages * 20)
            hl_task = self._paginate_items(
                lambda cur: self.call(
                    "UserHighlightsTweets",
                    {"screenName": handle, "count": 20, "cursor": cur},
                ),
                extract_tweets_ordered,
                "tweet_id",
                limit=hl_limit,
                max_pages=max_highlight_pages,
            )
            orig_task = self.call("UserOriginalsTimeline", {"screenName": handle, "count": 20, "cursor": None})
            synd_task = self.fetch_syndication_timeline(handle)
            hl_res, orig_res, synd_res = await asyncio.gather(hl_task, orig_task, synd_task, return_exceptions=True)
            if isinstance(hl_res, tuple):
                _add_candidates(hl_res[0])
            if isinstance(orig_res, dict):
                _add_candidates(extract_tweets_ordered(orig_res))
            if isinstance(synd_res, list):
                _add_candidates(synd_res)

        candidates.sort(
            key=lambda x: (
                x["_resolved_ms"] if x["_resolved_ms"] > 0 else 10**18,
                int(x["tweet_id"]) if str(x.get("tweet_id", "")).isdigit() else 10**22,
            )
        )
        earliest = candidates[0] if candidates else None
        earliest_ms = int(earliest.pop("_resolved_ms", 0)) if earliest else 0
        for c in candidates[1:]:
            c.pop("_resolved_ms", None)

        delta_sec: Optional[float] = None
        gap_days: Optional[float] = None
        exact_verified = False
        if earliest and earliest_ms > 0 and created_ms > 0:
            delta_sec = round((earliest_ms - created_ms) / 1000.0, 2)
            gap_days = round(max(0.0, delta_sec) / 86400.0, 2)
            exact_verified = bool(abs(delta_sec) <= 5.0 or auth_window_exhausted)

        # Fake / repurposed old-account heuristic assessment
        total_tweets = int(profile.get("tweet_count") or 0)
        age_years = round(account_age_days / 365.25, 2)
        flags: list[str] = []
        if age_years >= 3.0 and gap_days is not None and gap_days >= 730 and total_tweets < 80:
            flags.append("SUSPECTED_WIPED_OR_REPURPOSED_OLD_ACCOUNT")
            authenticity = (
                f"⚠️ 疑似清帖或改名买来的老号：注册已 {age_years} 年（{created_iso[:10]}），"
                f"但现存最早推文距建号空白长达 {gap_days} 天，且总推文仅 {total_tweets} 条。"
            )
        elif age_years >= 2.0 and gap_days is not None and gap_days <= 60:
            authenticity = f"✅ 原生连续活跃老号：建号 {age_years} 年，现存最早推文距注册仅 {gap_days} 天，历史轨迹连贯。"
        else:
            authenticity = f"ℹ️ 建号 {age_years} 年（总推文 {total_tweets} 条），已定位到现存最早可达推文。"

        return {
            "username": handle,
            "user_id": profile.get("user_id") or "",
            "display_name": profile.get("display_name") or "",
            "followers_count": int(profile.get("followers_count") or 0),
            "total_tweet_count": total_tweets,
            "account_created_at": created_iso,
            "account_created_at_ms": created_ms,
            "account_age_days": account_age_days,
            "account_age_years": age_years,
            "discovery_method": method_used,
            "candidates_scanned": len(candidates),
            "exact_first_tweet_verified": exact_verified,
            "delta_from_signup_seconds": delta_sec,
            "gap_days_after_signup": gap_days,
            "authenticity_flags": flags,
            "authenticity_verdict": authenticity,
            "earliest_tweet": earliest,
            "early_timeline_sample": candidates[:5],
        }

    # ==================== Auth-Session Read Operations (X_AUTH_TOKEN + X_CT0) ====================

    async def search_tweets(
        self,
        raw_query: str,
        *,
        product: Literal["Top", "Latest", "Media"] = "Top",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        tweets, _ = await self._paginate_items(
            lambda cur: self.call(
                "SearchByRawQuery",
                {
                    "rawQuery": raw_query,
                    "product": product,
                    "querySource": "typed_query",
                    "count": min(40, max(20, limit)),
                    "cursor": cur,
                    "withMediaGridTweet": False,
                },
                require_auth=True,
            ),
            extract_tweets_ordered,
            "tweet_id",
            limit=limit,
        )
        return tweets

    async def search_users(self, query: str, *, limit: int = 20, force_guest: bool = False) -> list[dict[str, Any]]:
        """Search creators by keyword/handle.

        Guest-capable breakthrough (`TickerPostsQuery` product="People"): returns paginated User nodes
        in Guest mode (0 cookie quota burned!). When authenticated and `force_guest=False`, merges
        Guest `TickerPostsQuery` with `SearchByRawQuery` if guest results are fewer than `limit`.
        """
        users: list[dict[str, Any]] = []
        seen: set[str] = set()
        if "TickerPostsQuery" in self.ops and (not self.is_authenticated or self.prefer_guest or force_guest):
            try:
                guest_batch, _ = await self._paginate_items(
                    lambda cur: self.call(
                        "TickerPostsQuery",
                        {"rawQuery": query, "product": "People", "count": min(40, max(20, limit)), "cursor": cur},
                        force_guest=True,
                    ),
                    extract_users_ordered,
                    "username",
                    limit=limit,
                )
                for u in guest_batch:
                    key = str(u.get("username") or u.get("user_id") or "").lower()
                    if key and key not in seen:
                        seen.add(key)
                        users.append(u)
            except Exception:
                if not self.is_authenticated or force_guest:
                    raise

        if len(users) < limit and self.is_authenticated and not force_guest:
            auth_batch, _ = await self._paginate_items(
                lambda cur: self.call(
                    "SearchByRawQuery",
                    {
                        "rawQuery": query,
                        "product": "People",
                        "querySource": "typed_query",
                        "count": min(40, max(20, limit)),
                        "cursor": cur,
                        "withMediaGridTweet": False,
                    },
                    require_auth=True,
                ),
                extract_users_ordered,
                "username",
                limit=limit,
            )
            for u in auth_batch:
                key = str(u.get("username") or u.get("user_id") or "").lower()
                if key and key not in seen:
                    seen.add(key)
                    users.append(u)
        return users[:limit]

    async def typeahead(self, query: str) -> dict[str, Any]:
        data = await self.call(
            "globalSearchTypeaheadQuery",
            {"query": query, "cashtagQuery": query, "withCashtag": True},
            require_auth=True,
        )
        users = extract_users_ordered(data)
        topics: list[str] = []
        for d in walk_nodes(data):
            if isinstance(d, dict) and isinstance(d.get("topic"), str) and d["topic"] not in topics:
                topics.append(d["topic"])
        return {"users": users, "topics": topics}

    async def fetch_syndication_timeline(self, screen_name: str, *, timeout_s: float = 3.5) -> list[dict[str, Any]]:
        """Best-effort guest fallback to `syndication.twitter.com` (~101 high-engagement cached tweets when CDN hits; silent `[]` on 429)."""
        clean = screen_name.lstrip("@").strip()
        if not clean:
            return []
        url = f"https://syndication.twitter.com/srv/timeline-profile/screen-name/{urllib.parse.quote(clean)}?dnt=true&lang=en"
        try:
            resp = await self._client().get(
                url,
                headers={"accept": "text/html,application/xhtml+xml,*/*", "referer": "https://x.com/"},
                timeout=timeout_s,
            )
            if resp.status_code != 200:
                return []
            return parse_syndication_timeline_html(resp.text, fallback_handle=clean)
        except Exception:
            return []

    async def get_user_timeline(
        self,
        screen_name: str,
        *,
        tab: Literal["tweets", "originals", "highlights", "articles", "photos", "videos"] = "tweets",
        limit: int = 20,
        sort_by_most_liked: bool = False,
    ) -> list[dict[str, Any]]:
        clean = screen_name.lstrip("@").strip()
        # Note: In guest (no-cookie) mode, `UserTweets` returns an empty shell, whereas
        # `UserOriginalsTimeline` (latest & most-liked) and `UserHighlightsTweets` (with deep Bottom cursor!) work natively!
        effective_tab = tab
        if not self.is_authenticated and tab == "tweets":
            effective_tab = "originals"

        op_map = {
            "tweets": "UserTweets",
            "originals": "UserOriginalsTimeline",
            "highlights": "UserHighlightsTweets",
            "articles": "UserArticlesTweets",
            "photos": "UserPhotoTimeline",
            "videos": "UserVideoTimeline",
        }
        op = op_map.get(effective_tab, "UserOriginalsTimeline")
        needs_auth = op in {"UserArticlesTweets"}
        info = self.ops.get(op) or {}

        def _vars_for(target_op: str, cur: Optional[str], most_liked: bool) -> dict[str, Any]:
            op_info = self.ops.get(target_op) or {}
            v: dict[str, Any] = {k: True for k in op_info.get("pv", [])}
            use_logged_in = self.is_authenticated and target_op not in GUEST_PREFERRED_OPS
            v["__relay_internal__pv__xclientsfeaturesappviewerisloggedinrelayprovider"] = use_logged_in
            page_count = 20 if target_op == "UserHighlightsTweets" else min(40, max(20, limit))
            v.update({"screenName": clean, "count": page_count, "cursor": cur})
            # CRITICAL xrev §9.2 fix: passing `sortByMostLiked=True` to `UserHighlightsTweets` kills Bottom cursors (caps at 4 posts)!
            # Always paginate `UserHighlightsTweets` without `sortByMostLiked`, then sort locally after deep-paginating!
            if target_op in {"UserTweets", "UserOriginalsTimeline"}:
                v["sortByMostLiked"] = most_liked
            return v

        fetch_limit = max(limit, 60) if (effective_tab == "highlights" and sort_by_most_liked and limit < 60) else limit
        tweets, _ = await self._paginate_items(
            lambda cur: self.call(op, _vars_for(op, cur, sort_by_most_liked), require_auth=needs_auth),
            extract_tweets_ordered,
            "tweet_id",
            limit=fetch_limit,
        )
        if effective_tab == "highlights" and sort_by_most_liked and tweets:
            tweets.sort(
                key=lambda x: (
                    int((x.get("metrics") or {}).get("likes") or 0),
                    int((x.get("metrics") or {}).get("views") or 0),
                    int(x.get("created_timestamp") or 0),
                ),
                reverse=True,
            )

        # In guest mode, `UserOriginalsTimeline` does not emit a Bottom cursor (capped at ~4 posts per sort order).
        # When caller asks for more than what single-shot `UserOriginalsTimeline` returned, enrich concurrently with
        # the complementary sort order, deep `UserHighlightsTweets` (cursor-intact!), and `syndication` cached ~101 posts!
        if not self.is_authenticated and effective_tab == "originals" and len(tweets) < limit and limit > 4:
            extra_tasks: list[Any] = [
                self._paginate_items(
                    lambda cur: self.call(
                        "UserOriginalsTimeline",
                        _vars_for("UserOriginalsTimeline", cur, not sort_by_most_liked),
                    ),
                    extract_tweets_ordered,
                    "tweet_id",
                    limit=min(limit, 20),
                    max_pages=1,
                ),
                self.fetch_syndication_timeline(clean),
            ]
            if tab == "tweets" or sort_by_most_liked or limit > 15:
                extra_tasks.append(
                    self._paginate_items(
                        lambda cur: self.call(
                            "UserHighlightsTweets",
                            _vars_for("UserHighlightsTweets", cur, False),
                        ),
                        extract_tweets_ordered,
                        "tweet_id",
                        limit=max(limit, 40),
                    )
                )

            results = await asyncio.gather(*extra_tasks, return_exceptions=True)
            seen_ids = {str(t.get("tweet_id")) for t in tweets}
            supplements: list[dict[str, Any]] = []
            for res in results:
                if isinstance(res, Exception):
                    continue
                batch = res[0] if isinstance(res, tuple) else res
                if isinstance(batch, list):
                    for item in batch:
                        tid = str(item.get("tweet_id") or "")
                        if tid and tid not in seen_ids:
                            seen_ids.add(tid)
                            supplements.append(item)

            if supplements:
                if sort_by_most_liked:
                    combined = tweets + supplements
                    combined.sort(
                        key=lambda x: (
                            int((x.get("metrics") or {}).get("likes") or 0),
                            int((x.get("metrics") or {}).get("views") or 0),
                            int(x.get("created_timestamp") or 0),
                        ),
                        reverse=True,
                    )
                    tweets = combined
                else:
                    supplements.sort(
                        key=lambda x: (
                            int(x.get("created_timestamp") or 0),
                            int(x["tweet_id"]) if str(x.get("tweet_id", "")).isdigit() else 0,
                        ),
                        reverse=True,
                    )
                    tweets = tweets + supplements

        return tweets[:limit]

    async def get_list_info(self, list_id: str) -> Optional[dict[str, Any]]:
        data = await self.call("ListByIdQuery", {"listId": str(list_id).strip()}, require_auth=True)
        lists = extract_lists(data)
        return lists[0] if lists else None

    async def get_list_tweets(self, list_id: str, *, limit: int = 30) -> list[dict[str, Any]]:
        lid = str(list_id).strip()
        tweets, _ = await self._paginate_items(
            lambda cur: self.call(
                "ListTimeline",
                {"listId": lid, "count": min(40, max(20, limit)), "cursor": cur},
                require_auth=True,
            ),
            extract_tweets_ordered,
            "tweet_id",
            limit=limit,
        )
        return tweets

    async def search_lists(self, query: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """Search public X Lists by keyword (works in zero-login Guest mode via `TickerPostsQuery` product="Lists"!)."""
        if "TickerPostsQuery" in self.ops and (not self.is_authenticated or self.prefer_guest):
            try:
                lists, _ = await self._paginate_items(
                    lambda cur: self.call(
                        "TickerPostsQuery",
                        {"rawQuery": query, "product": "Lists", "count": min(40, max(20, limit)), "cursor": cur},
                        force_guest=True,
                    ),
                    extract_lists,
                    "list_id",
                    limit=limit,
                )
                if lists or not self.is_authenticated:
                    return lists[:limit]
            except Exception:
                if not self.is_authenticated:
                    raise
        data = await self.call(
            "listsSearchQuery",
            {"query": query, "count": min(40, max(20, limit)), "cursor": None},
            require_auth=True,
        )
        return extract_lists(data)[:limit]

    async def get_user_lists(self, screen_name: str, *, limit: int = 20) -> list[dict[str, Any]]:
        data = await self.call(
            "userListsQuery",
            {"screenName": screen_name.lstrip("@").strip(), "count": limit, "cursor": None},
            require_auth=True,
        )
        return extract_lists(data)[:limit]

    async def search_communities(self, query: str) -> list[dict[str, Any]]:
        data = await self.call("communitiesSearchResultsQuery", {"query": query}, require_auth=True)
        return extract_communities(data)

    async def get_retweeters(self, tweet_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        users, _ = await self._paginate_items(
            lambda cur: self.call(
                "tweetRetweetersQuery",
                {"tweetId": str(tweet_id), "count": min(40, max(20, limit)), "cursor": cur, "enableRanking": True},
                require_auth=True,
            ),
            extract_users_ordered,
            "username",
            limit=limit,
        )
        return users

    async def get_tweet_quotes(self, tweet_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        return await self.search_tweets(f"quoted_tweet_id:{tweet_id}", product="Top", limit=limit)

    async def get_bookmarks(self, *, query: str = "", limit: int = 30) -> list[dict[str, Any]]:
        if query.strip():
            tweets, _ = await self._paginate_items(
                lambda cur: self.call(
                    "bookmarkSearchQuery",
                    {"rawQuery": query.strip(), "count": min(40, max(20, limit)), "cursor": cur},
                    require_auth=True,
                ),
                extract_tweets_ordered,
                "tweet_id",
                limit=limit,
            )
        else:
            tweets, _ = await self._paginate_items(
                lambda cur: self.call(
                    "BookmarkTimeline",
                    {"count": min(40, max(20, limit)), "cursor": cur},
                    require_auth=True,
                ),
                extract_tweets_ordered,
                "tweet_id",
                limit=limit,
            )
        return tweets

    async def get_home_timeline(
        self,
        *,
        latest: bool = False,
        limit: int = 20,
        cursor: Optional[str] = None,
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        op = "HomeLatestTimelineQuery" if latest else "HomeTimeline"

        def _vars(cur: Optional[str]) -> dict[str, Any]:
            if latest:
                return {
                    "count": min(40, max(20, limit)),
                    "cursor": cur,
                    "enableRanking": False,
                    "requestContext": "launch",
                    "seenTweetIds": [],
                }
            return {
                "count": min(40, max(20, limit)),
                "cursor": cur,
                "deviceStatus": "Desktop",
                "requestContext": "launch",
                "seenTweetIds": [],
                "tag": None,
                "topicIds": None,
            }

        if cursor:
            data = await self.call(op, _vars(cursor), require_auth=True)
            return extract_tweets_ordered(data)[:limit], extract_cursors(data)
        return await self._paginate_items(
            lambda cur: self.call(op, _vars(cur), require_auth=True),
            extract_tweets_ordered,
            "tweet_id",
            limit=limit,
        )

    async def get_followers_page(
        self,
        screen_name: str,
        *,
        limit: int = 20,
        cursor: Optional[str] = None,
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        clean = screen_name.lstrip("@").strip()
        if cursor:
            data = await self.call("followersQuery", {"screenName": clean, "count": limit, "cursor": cursor}, require_auth=True)
            return extract_users_ordered(data)[:limit], extract_cursors(data)
        return await self._paginate_items(
            lambda cur: self.call("followersQuery", {"screenName": clean, "count": min(40, max(20, limit)), "cursor": cur}, require_auth=True),
            extract_users_ordered,
            "username",
            limit=limit,
        )

    async def get_following_page(
        self,
        screen_name: str,
        *,
        limit: int = 20,
        cursor: Optional[str] = None,
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        clean = screen_name.lstrip("@").strip()
        if cursor:
            data = await self.call("followingQuery", {"screenName": clean, "count": limit, "cursor": cursor}, require_auth=True)
            return extract_users_ordered(data)[:limit], extract_cursors(data)
        return await self._paginate_items(
            lambda cur: self.call("followingQuery", {"screenName": clean, "count": min(40, max(20, limit)), "cursor": cur}, require_auth=True),
            extract_users_ordered,
            "username",
            limit=limit,
        )

    async def get_likes(
        self,
        user_id: str,
        *,
        limit: int = 20,
        cursor: Optional[str] = None,
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        uid = str(user_id).strip()
        if cursor:
            data = await self.call("likesQuery", {"userId": uid, "count": limit, "cursor": cursor}, require_auth=True)
            return extract_tweets_ordered(data)[:limit], extract_cursors(data)
        return await self._paginate_items(
            lambda cur: self.call("likesQuery", {"userId": uid, "count": min(40, max(20, limit)), "cursor": cur}, require_auth=True),
            extract_tweets_ordered,
            "tweet_id",
            limit=limit,
        )

    async def get_notifications(
        self,
        *,
        timeline_type: str = "All",
        limit: int = 20,
        cursor: Optional[str] = None,
    ) -> dict[str, Any]:
        data = await self.call(
            "NotificationsTimeline",
            {"timelineType": timeline_type, "count": limit, "cursor": cursor},
            require_auth=True,
        )
        return {
            "tweets": extract_tweets_ordered(data)[:limit],
            "users": extract_users_ordered(data)[:limit],
            "cursors": extract_cursors(data),
        }

    async def get_explore(self) -> dict[str, Any]:
        data = await self.call("explorePageQuery", {}, require_auth=True)
        return {
            "tweets": extract_tweets_ordered(data),
            "cursors": extract_cursors(data),
            "raw": data,
        }

    async def get_followers(self, screen_name: str, *, limit: int = 20) -> list[dict[str, Any]]:
        users, _ = await self.get_followers_page(screen_name, limit=limit)
        return users

    async def get_following(self, screen_name: str, *, limit: int = 20) -> list[dict[str, Any]]:
        users, _ = await self.get_following_page(screen_name, limit=limit)
        return users
