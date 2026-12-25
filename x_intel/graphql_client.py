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
from datetime import datetime, timezone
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
        self._proc = await asyncio.create_subprocess_exec(
            "node",
            str(self.script_path),
            "--daemon",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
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
                raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=20.0)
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

    created_raw = core.get("created_at") or core.get("created_at_ms") or legacy.get("created_at")
    created_iso, _ = normalize_datetime(created_raw)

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

    # Timestamp
    created_raw = details.get("created_at_ms") or details.get("created_at") or legacy.get("created_at")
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
            out.append(
                {
                    "community_id": cid,
                    "name": str(d.get("name") or ""),
                    "description": str(d.get("description") or ""),
                    "member_count": int(d.get("member_count") or 0),
                    "role": str(d.get("role") or ""),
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
        cookie_pool: Optional[list[dict[str, str]]] = None,
        proxy: Optional[str] = "auto",
        txid_mode: Literal["off", "on_demand", "always"] = "on_demand",
        explicit_txid: Optional[str] = None,
        timeout: float = 25.0,
        assets_dir: Optional[Path] = None,
        cache_dir: Optional[Path] = None,
    ) -> None:
        self.assets_dir = Path(assets_dir) if assets_dir else ASSETS_DIR
        self.cache_dir = Path(cache_dir) if cache_dir else CACHE_DIR
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        pv_path = self.assets_dir / "pv_map.json"
        if not pv_path.is_file():
            raise FileNotFoundError(f"pv_map.json not found at {pv_path}")
        self.ops: dict[str, dict[str, Any]] = json.loads(pv_path.read_text(encoding="utf-8"))

        self.auth_token = (auth_token if auth_token is not None else os.environ.get("X_AUTH_TOKEN", "")).strip()
        self.ct0 = (ct0 if ct0 is not None else os.environ.get("X_CT0", "")).strip()

        # Build deduplicated multi-account pool for round-robin & 429 failover
        self._accounts: list[dict[str, str]] = []
        seen_toks: set[str] = set()
        for item in cookie_pool or []:
            tok = str(item.get("auth_token") or "").strip()
            if tok and tok not in seen_toks:
                seen_toks.add(tok)
                self._accounts.append(
                    {
                        "label": str(item.get("label") or f"acc_{len(self._accounts)+1}"),
                        "auth_token": tok,
                        "ct0": str(item.get("ct0") or "").strip(),
                    }
                )
        if self.auth_token and self.auth_token not in seen_toks:
            self._accounts.append({"label": "primary", "auth_token": self.auth_token, "ct0": self.ct0})
        self._pool_idx: int = 0
        self._cooldown_until: dict[str, float] = {}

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
        self._txid_daemon: Optional[TxIdDaemon] = None
        self._guest_token: Optional[str] = None
        self._guest_token_ts: float = 0.0

    @property
    def is_authenticated(self) -> bool:
        return bool(self._accounts)

    @property
    def pool_size(self) -> int:
        return len(self._accounts)

    def _pick_account(self) -> Optional[dict[str, str]]:
        if not self._accounts:
            return None
        now = time.time()
        n = len(self._accounts)
        for _ in range(n):
            acc = self._accounts[self._pool_idx % n]
            self._pool_idx = (self._pool_idx + 1) % n
            if self._cooldown_until.get(acc["auth_token"], 0.0) <= now:
                return acc
        # If all are in cooldown, pick the one whose cooldown expires soonest
        return min(self._accounts, key=lambda a: self._cooldown_until.get(a["auth_token"], 0.0))

    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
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

    async def _get_txid(self, path: str) -> Optional[str]:
        if self.explicit_txid:
            return self.explicit_txid
        if self._txid_daemon is None:
            candidate = self.assets_dir / "make_txid.mjs"
            if not candidate.is_file():
                candidate = self.assets_dir.parent / "tools" / "make_txid.mjs"
            self._txid_daemon = TxIdDaemon(candidate)
        return await self._txid_daemon.generate(path, "GET")

    async def call(
        self,
        op: str,
        variables: Optional[dict[str, Any]] = None,
        *,
        require_auth: bool = False,
        force_guest: bool = False,
    ) -> dict[str, Any]:
        if op not in self.ops:
            raise KeyError(f"Unknown GraphQL operation {op!r}")
        info = self.ops[op]
        if info.get("kind") == "mutation":
            raise PermissionError(f"Operation {op!r} is a write mutation; XGraphQLClient is strictly read-only.")

        use_auth = self.is_authenticated and not force_guest
        if require_auth and not use_auth:
            raise XAuthRequiredError(
                401,
                f"Operation {op!r} requires logged-in cookies (X_AUTH_TOKEN + X_CT0).",
                op,
            )

        vars_merged: dict[str, Any] = {pv_key: False for pv_key in info.get("pv", [])}
        if "__relay_internal__pv__xclientsfeaturesappviewerisloggedinrelayprovider" in vars_merged:
            vars_merged["__relay_internal__pv__xclientsfeaturesappviewerisloggedinrelayprovider"] = use_auth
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
        active_acc: Optional[dict[str, str]] = None
        if use_auth:
            active_acc = self._pick_account()
            assert active_acc is not None
            headers["x-twitter-auth-type"] = "OAuth2Session"
            headers["cookie"] = f"auth_token={active_acc['auth_token']}; ct0={active_acc['ct0']}"
            if active_acc["ct0"]:
                headers["x-csrf-token"] = active_acc["ct0"]
            if self.txid_mode == "always" or self.explicit_txid:
                txid = await self._get_txid(path)
                if txid:
                    headers["x-client-transaction-id"] = txid
        else:
            headers["x-guest-token"] = await self.get_guest_token()

        client = self._client()
        resp: Optional[httpx.Response] = None
        max_attempts = max(3, min(len(self._accounts) + 1, 6)) if use_auth else 4
        for attempt in range(max_attempts):
            resp = await client.get(url, headers=headers)
            # Guest-mode 401/403/429 are scoped per guest_token (not per IP): rotate guest_token immediately with zero sleep!
            if not use_auth and resp.status_code in {401, 403, 429} and attempt < max_attempts - 1:
                headers["x-guest-token"] = await self.get_guest_token(refresh=True)
                continue
            if resp.status_code == 429 and use_auth and active_acc and len(self._accounts) > 1 and attempt < max_attempts - 1:
                # Cool down rate-limited account for 15 minutes and immediately fail over to next account in pool
                self._cooldown_until[active_acc["auth_token"]] = time.time() + 900.0
                active_acc = self._pick_account()
                if active_acc:
                    headers["cookie"] = f"auth_token={active_acc['auth_token']}; ct0={active_acc['ct0']}"
                    if active_acc["ct0"]:
                        headers["x-csrf-token"] = active_acc["ct0"]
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
        if resp.status_code == 404 and not use_auth:
            raise XAuthRequiredError(
                404,
                f"Operation {op!r} is restricted to logged-in sessions (provide X_AUTH_TOKEN + X_CT0).",
                op,
            )
        if resp.status_code != 200:
            raise XGraphQLError(resp.status_code, resp.text, op)
        return resp.json()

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
        cursor: Optional[str] = None
        last_cursors: dict[str, str] = {}
        effective_max_pages = max_pages if max_pages is not None else max(8, (limit + 14) // 15 + 2)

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
            if not next_cur or next_cur == cursor or added == 0:
                break
            cursor = next_cur

        return collected[:limit], last_cursors

    # ==================== Guest-Capable Read Operations (Zero Cookie / Zero Key) ====================

    async def get_tweet(self, tweet_id: str) -> Optional[dict[str, Any]]:
        data = await self.call("TweetResultByRestId", {"restId": str(tweet_id), "withFocalTweet": True})
        items = extract_tweets_ordered(data)
        for it in items:
            if it["tweet_id"] == str(tweet_id):
                return it
        return items[0] if items else None

    async def get_article(self, tweet_id: str) -> Optional[dict[str, Any]]:
        data = await self.call("ArticleByTweetId", {"restId": str(tweet_id)})
        items = extract_tweets_ordered(data)
        return items[0] if items else None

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

    async def get_community_tweets(self, community_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        cid = str(community_id).strip()
        tweets, _ = await self._paginate_items(
            lambda cur: self.call(
                "CommunityTweetsLoggedOutTimeline",
                {"communityId": cid, "count": min(40, max(20, limit)), "cursor": cur},
            ),
            extract_tweets_ordered,
            "tweet_id",
            limit=limit,
            max_pages=5,
        )
        return tweets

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

    async def search_users(self, query: str, *, limit: int = 20) -> list[dict[str, Any]]:
        users, _ = await self._paginate_items(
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
        return users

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
            v["__relay_internal__pv__xclientsfeaturesappviewerisloggedinrelayprovider"] = self.is_authenticated
            v.update({"screenName": clean, "count": min(40, max(20, limit)), "cursor": cur})
            if target_op in {"UserTweets", "UserOriginalsTimeline", "UserHighlightsTweets"}:
                v["sortByMostLiked"] = most_liked
            return v

        tweets, _ = await self._paginate_items(
            lambda cur: self.call(op, _vars_for(op, cur, sort_by_most_liked), require_auth=needs_auth),
            extract_tweets_ordered,
            "tweet_id",
            limit=limit,
        )

        # In guest mode, `UserOriginalsTimeline` does not emit a Bottom cursor (capped at ~4 posts per sort order).
        # When caller asks for more than what single-shot `UserOriginalsTimeline` returned, enrich concurrently with
        # the complementary sort order, `UserHighlightsTweets`, and `syndication` cached ~101 high-engagement posts!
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
            if tab == "tweets" or sort_by_most_liked:
                extra_tasks.append(
                    self._paginate_items(
                        lambda cur: self.call(
                            "UserHighlightsTweets",
                            _vars_for("UserHighlightsTweets", cur, sort_by_most_liked),
                        ),
                        extract_tweets_ordered,
                        "tweet_id",
                        limit=min(limit, 40),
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
