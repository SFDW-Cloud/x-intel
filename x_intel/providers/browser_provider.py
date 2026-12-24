"""Headless background browser session provider (Playwright Headless / Cookie Injection / CDP).

Design goals:
- Runs completely headless and silent in the background for AI agents (zero visible UI needed).
- Supports three authentication modes:
  1. Direct headless session cookies (`x_auth_token` + optional `x_ct0` or imported cookies.json) — fastest & 100% silent.
  2. Persistent local browser profile (`data/browser_profile`).
  3. Existing Chrome/Edge CDP endpoint (`browser_cdp_url`).
- Blocks unnecessary heavy assets (images/media/fonts) during headless capture for high speed and low memory.
- Intercepts X's own GraphQL JSON responses (`SearchTimeline`, `UserTweets`, `TweetDetail`, `ListLatestTweetsTimeline`)
  with automatic DOM fallback.

Compliance guardrail:
- Never attempts to bypass CAPTCHAs, anti-bot challenges, or authentication walls. If login or
  verification is required, raises ProviderAuthRequiredError with clear remediation guidance.
"""

from __future__ import annotations

import asyncio
import json
import urllib.parse
from pathlib import Path
from typing import Any, Optional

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
    ProviderAuthRequiredError,
    ProviderError,
    ProviderNotConfiguredError,
)


def _playwright_installed() -> bool:
    try:
        import playwright  # noqa: F401
        return True
    except ImportError:
        return False


def _cookies_file(profile_dir: Path) -> Path:
    return profile_dir / "x_cookies.json"


def _has_saved_profile_session(profile_dir: Path) -> bool:
    if not profile_dir.is_dir():
        return False
    if _cookies_file(profile_dir).is_file():
        return True
    if (profile_dir / ".x_intel_logged_in").is_file():
        return True
    for sub in ("Default/Network/Cookies", "Default/Cookies"):
        if (profile_dir / sub).is_file():
            return True
    return False


def _extract_graphql_tweets(obj: Any, sink: dict[str, TweetRecord], provider_name: str) -> None:
    """Recursively scan X GraphQL JSON payloads for tweet_results nodes."""
    if isinstance(obj, list):
        for item in obj:
            _extract_graphql_tweets(item, sink, provider_name)
        return
    if not isinstance(obj, dict):
        return

    candidate = None
    if obj.get("__typename") in {"Tweet", "TweetWithVisibilityResults"}:
        candidate = obj.get("tweet") if obj.get("__typename") == "TweetWithVisibilityResults" else obj
    elif "legacy" in obj and "core" in obj and ("rest_id" in obj or "id_str" in obj.get("legacy", {})):
        candidate = obj

    if isinstance(candidate, dict):
        parsed = _parse_graphql_tweet_node(candidate, provider_name)
        if parsed and parsed.tweet_id:
            existing = sink.get(parsed.tweet_id)
            if not existing or len(parsed.text) > len(existing.text):
                sink[parsed.tweet_id] = parsed

    for val in obj.values():
        if isinstance(val, (dict, list)):
            _extract_graphql_tweets(val, sink, provider_name)


def _parse_graphql_tweet_node(node: dict[str, Any], provider_name: str) -> Optional[TweetRecord]:
    legacy = node.get("legacy") or {}
    tid = str(node.get("rest_id") or legacy.get("id_str") or "")
    if not tid or not tid.isdigit():
        return None

    user_res = ((((node.get("core") or {}).get("user_results")) or {}).get("result")) or {}
    user_legacy = user_res.get("legacy") or {}
    user_core = user_res.get("core") or {}
    username = str(user_legacy.get("screen_name") or user_core.get("screen_name") or "")
    display_name = str(user_legacy.get("name") or user_core.get("name") or "")

    note_text = (
        ((((node.get("note_tweet") or {}).get("note_tweet_results")) or {}).get("result")) or {}
    ).get("text")
    text = str(note_text or legacy.get("full_text") or "")

    created_iso, created_ts = parse_any_datetime(legacy.get("created_at"))
    entities = legacy.get("entities") or {}
    hashtags = [h.get("text", "") for h in (entities.get("hashtags") or []) if isinstance(h, dict) and h.get("text")]
    mentions = [
        m.get("screen_name", "")
        for m in (entities.get("user_mentions") or [])
        if isinstance(m, dict) and m.get("screen_name")
    ]
    urls = [
        u.get("expanded_url") or u.get("url") or ""
        for u in (entities.get("urls") or [])
        if isinstance(u, dict) and (u.get("expanded_url") or u.get("url"))
    ]
    if not hashtags and not mentions and not urls:
        hashtags, mentions, urls = extract_entities_from_text(text)

    ext_media = (legacy.get("extended_entities") or {}).get("media") or (entities.get("media") or [])
    media_items: list[MediaItem] = []
    for m in ext_media:
        if isinstance(m, dict):
            mtype = str(m.get("type") or "photo")
            media_url = str(m.get("media_url_https") or "")
            if mtype in {"video", "animated_gif"}:
                variants = ((m.get("video_info") or {}).get("variants")) or []
                mp4s = [v for v in variants if isinstance(v, dict) and v.get("content_type") == "video/mp4"]
                if mp4s:
                    best = max(mp4s, key=lambda v: int(v.get("bitrate") or 0))
                    media_url = str(best.get("url") or media_url)
            media_items.append(
                MediaItem(
                    type=mtype,
                    url=media_url,
                    preview_url=str(m.get("media_url_https") or ""),
                    alt_text=str(m.get("ext_alt_text") or ""),
                )
            )

    quoted_obj = None
    q_res = ((node.get("quoted_status_result") or {}).get("result")) or {}
    if isinstance(q_res, dict):
        if q_res.get("__typename") == "TweetWithVisibilityResults":
            q_res = q_res.get("tweet") or {}
        q_parsed = _parse_graphql_tweet_node(q_res, provider_name) if q_res.get("rest_id") else None
        if q_parsed:
            quoted_obj = {
                "tweet_id": q_parsed.tweet_id,
                "author_username": q_parsed.author_username,
                "author_name": q_parsed.author_name,
                "text": q_parsed.text,
                "url": q_parsed.url,
                "likes": q_parsed.metrics.likes,
            }

    views_raw = (node.get("views") or {}).get("count")
    views = int(views_raw) if views_raw is not None and str(views_raw).isdigit() else None

    return TweetRecord(
        tweet_id=tid,
        url=f"https://x.com/{username or 'i'}/status/{tid}",
        text=text,
        author_username=username,
        author_name=display_name,
        author_id=str(user_res.get("rest_id") or legacy.get("user_id_str") or ""),
        author_followers=int(user_legacy.get("followers_count") or 0),
        author_verified=bool(user_res.get("is_blue_verified") or user_legacy.get("verified")),
        author_avatar=str(user_legacy.get("profile_image_url_https") or ""),
        created_at=created_iso,
        created_timestamp=created_ts,
        lang=str(legacy.get("lang") or ""),
        conversation_id=str(legacy.get("conversation_id_str") or tid),
        in_reply_to_tweet_id=str(legacy.get("in_reply_to_status_id_str") or ""),
        in_reply_to_username=str(legacy.get("in_reply_to_screen_name") or ""),
        is_retweet=bool(legacy.get("retweeted_status_result") or text.startswith("RT @")),
        is_quote=bool(quoted_obj or legacy.get("is_quote_status")),
        is_reply=bool(legacy.get("in_reply_to_status_id_str")),
        metrics=TweetMetrics(
            likes=int(legacy.get("favorite_count") or 0),
            retweets=int(legacy.get("retweet_count") or 0),
            replies=int(legacy.get("reply_count") or 0),
            quotes=int(legacy.get("quote_count") or 0),
            bookmarks=int(legacy.get("bookmark_count") or 0),
            views=views,
        ),
        hashtags=list(dict.fromkeys(hashtags)),
        mentions=list(dict.fromkeys(mentions)),
        urls=list(dict.fromkeys(urls)),
        media=media_items,
        quoted_tweet=quoted_obj,
        source_provider=provider_name,
        raw={"rest_id": tid, "legacy": legacy},
    )


def _extract_graphql_user(obj: Any, target_username: str, provider_name: str) -> Optional[AuthorProfile]:
    if isinstance(obj, list):
        for item in obj:
            found = _extract_graphql_user(item, target_username, provider_name)
            if found:
                return found
        return None
    if not isinstance(obj, dict):
        return None
    if obj.get("__typename") == "User" and isinstance(obj.get("legacy"), dict):
        leg = obj["legacy"]
        screen_name = str(leg.get("screen_name") or (obj.get("core") or {}).get("screen_name") or "")
        if screen_name and screen_name.lower() == target_username.lower():
            created_iso, _ = parse_any_datetime(leg.get("created_at"))
            return AuthorProfile(
                user_id=str(obj.get("rest_id") or ""),
                username=screen_name,
                display_name=str(leg.get("name") or (obj.get("core") or {}).get("name") or ""),
                description=str(leg.get("description") or ""),
                followers_count=int(leg.get("followers_count") or 0),
                following_count=int(leg.get("friends_count") or 0),
                tweet_count=int(leg.get("statuses_count") or 0),
                verified=bool(obj.get("is_blue_verified") or leg.get("verified")),
                avatar_url=str(leg.get("profile_image_url_https") or ""),
                banner_url=str(leg.get("profile_banner_url") or ""),
                location=str(leg.get("location") or ""),
                created_at=created_iso,
                profile_url=f"https://x.com/{screen_name}",
                source_provider=provider_name,
                raw=leg,
            )
    for val in obj.values():
        if isinstance(val, (dict, list)):
            found = _extract_graphql_user(val, target_username, provider_name)
            if found:
                return found
    return None


class BrowserSessionProvider(BaseProvider):
    name = "browser"
    display_name = "Headless Web Session (Playwright 静默无头采集)"
    requires_key = False

    def _build_injected_cookies(self) -> list[dict[str, Any]]:
        """Collect cookies from config (x_auth_token/x_ct0) or saved x_cookies.json."""
        cookies: list[dict[str, Any]] = []
        profile_dir = self.config.resolved_browser_profile_dir()
        cfile = _cookies_file(profile_dir)
        if cfile.is_file():
            try:
                loaded = json.loads(cfile.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    for item in loaded:
                        if isinstance(item, dict) and item.get("name") and item.get("value"):
                            cookies.append(
                                {
                                    "name": str(item["name"]),
                                    "value": str(item["value"]),
                                    "domain": str(item.get("domain") or ".x.com"),
                                    "path": str(item.get("path") or "/"),
                                    "secure": bool(item.get("secure", True)),
                                    "httpOnly": bool(item.get("httpOnly", False)),
                                }
                            )
            except (OSError, json.JSONDecodeError):
                pass

        # Explicit config tokens override saved file values
        auth_tok = self.config.x_auth_token.strip()
        ct0_tok = self.config.x_ct0.strip()
        if auth_tok:
            for domain in (".x.com", ".twitter.com"):
                cookies.append(
                    {
                        "name": "auth_token",
                        "value": auth_tok,
                        "domain": domain,
                        "path": "/",
                        "secure": True,
                        "httpOnly": True,
                    }
                )
        if ct0_tok:
            for domain in (".x.com", ".twitter.com"):
                cookies.append(
                    {
                        "name": "ct0",
                        "value": ct0_tok,
                        "domain": domain,
                        "path": "/",
                        "secure": True,
                        "httpOnly": False,
                    }
                )
        return cookies

    def save_cookies(self, auth_token: str = "", ct0: str = "", raw_cookies: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
        """Persist user-supplied session cookies locally so headless runs remain 100% silent."""
        profile_dir = self.config.resolved_browser_profile_dir()
        items: list[dict[str, Any]] = []
        if raw_cookies:
            for c in raw_cookies:
                if isinstance(c, dict) and c.get("name") and c.get("value"):
                    items.append(
                        {
                            "name": str(c["name"]),
                            "value": str(c["value"]),
                            "domain": str(c.get("domain") or ".x.com"),
                            "path": str(c.get("path") or "/"),
                            "secure": bool(c.get("secure", True)),
                            "httpOnly": bool(c.get("httpOnly", False)),
                        }
                    )
        if auth_token.strip():
            for domain in (".x.com", ".twitter.com"):
                items.append(
                    {
                        "name": "auth_token",
                        "value": auth_token.strip(),
                        "domain": domain,
                        "path": "/",
                        "secure": True,
                        "httpOnly": True,
                    }
                )
        if ct0.strip():
            for domain in (".x.com", ".twitter.com"):
                items.append(
                    {
                        "name": "ct0",
                        "value": ct0.strip(),
                        "domain": domain,
                        "path": "/",
                        "secure": True,
                        "httpOnly": False,
                    }
                )

        if not items:
            raise ProviderError("未提供有效的 auth_token 或 cookies 列表")

        cfile = _cookies_file(profile_dir)
        cfile.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        (profile_dir / ".x_intel_logged_in").write_text("cookies", encoding="utf-8")
        return {"saved_count": len(items), "cookies_file": str(cfile)}

    def health(self) -> ProviderHealth:
        installed = _playwright_installed()
        cdp = self.config.browser_cdp_url.strip()
        has_tokens = bool(self.config.x_auth_token.strip())
        profile_dir = self.config.resolved_browser_profile_dir()
        has_profile = _has_saved_profile_session(profile_dir)
        configured = installed and (has_tokens or bool(cdp) or has_profile)
        if not installed:
            detail = "未安装 playwright Python 包"
        elif has_tokens:
            detail = "已配置 auth_token（全静默 Headless 无头模式就绪，零弹窗运行）"
        elif cdp:
            detail = f"已配置 Chrome/Edge CDP 静默附着: {cdp}"
        elif has_profile:
            detail = f"已存在本地持久化 X 会话 ({profile_dir})，支持全静默 Headless 抓取"
        else:
            detail = "Playwright 无头引擎就绪，尚未注入会话：填入 auth_token/ct0 或执行一次 `xintel browser-login` 即可启用全静默深度采集"
        return ProviderHealth(
            name=self.name,
            display_name=self.display_name,
            configured=configured,
            available=installed,
            requires_key=False,
            supports_search=True,
            supports_user_timeline=True,
            supports_thread_replies=True,
            supports_list=True,
            detail=detail,
        )

    async def launch_login_session(self, wait_seconds: int = 180) -> dict[str, Any]:
        """One-time interactive login helper that saves cookies for subsequent 100% headless silent runs."""
        if not _playwright_installed():
            raise ProviderNotConfiguredError("未安装 playwright，请先执行 `pip install playwright`")

        from playwright.async_api import async_playwright

        profile_dir = self.config.resolved_browser_profile_dir()
        exe = self.config.resolved_browser_executable()
        proxy = self.config.resolved_proxy()

        launch_kwargs: dict[str, Any] = {
            "user_data_dir": str(profile_dir),
            "headless": False,
            "viewport": {"width": 1280, "height": 860},
        }
        if exe:
            launch_kwargs["executable_path"] = exe
        if proxy:
            launch_kwargs["proxy"] = {"server": proxy}

        async with async_playwright() as pw:
            context = await pw.chromium.launch_persistent_context(**launch_kwargs)
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto("https://x.com/i/flow/login", wait_until="domcontentloaded", timeout=30000)

            logged_in = False
            elapsed = 0
            while elapsed < wait_seconds:
                try:
                    cookies = await context.cookies("https://x.com")
                    if any(c.get("name") == "auth_token" and c.get("value") for c in cookies):
                        logged_in = True
                        # Export cookies for fast ephemeral headless contexts too
                        _cookies_file(profile_dir).write_text(
                            json.dumps(cookies, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
                        break
                    if "/home" in page.url:
                        logged_in = True
                        break
                except Exception:
                    break
                await asyncio.sleep(2)
                elapsed += 2

            if logged_in:
                (profile_dir / ".x_intel_logged_in").write_text("ok", encoding="utf-8")
            await context.close()

        return {
            "logged_in": logged_in,
            "profile_dir": str(profile_dir),
            "message": "已保存 X 会话 Cookie，后续将全程在 Headless 无头后台静默运行！" if logged_in else "等待超时或窗口已关闭，未检测到 auth_token。",
        }

    async def _collect_page_graphql(
        self,
        url: str,
        *,
        target_count: int = 25,
        max_scrolls: int = 7,
        capture_user: Optional[str] = None,
        allow_anonymous: bool = False,
    ) -> tuple[list[TweetRecord], Optional[AuthorProfile]]:
        """Run a silent headless capture against an X Web URL and intercept GraphQL JSON."""
        if not _playwright_installed():
            raise ProviderNotConfiguredError("未安装 playwright")

        cdp_url = self.config.browser_cdp_url.strip()
        profile_dir = self.config.resolved_browser_profile_dir()
        injected_cookies = self._build_injected_cookies()
        has_session = bool(cdp_url) or bool(injected_cookies) or _has_saved_profile_session(profile_dir)

        if not has_session and not allow_anonymous:
            raise ProviderNotConfiguredError(
                "无头 Web 会话尚未配置登录态：请通过 `x_configure` / `xintel import-cookies` 提供 auth_token+ct0，"
                "或运行一次 `xintel browser-login`，或填写 browser_cdp_url。"
            )

        from playwright.async_api import async_playwright

        tweets_map: dict[str, TweetRecord] = {}
        found_profile: dict[str, Optional[AuthorProfile]] = {"profile": None}
        pending_tasks: list[asyncio.Task[Any]] = []

        async def handle_response(resp: Any) -> None:
            try:
                rurl = resp.url
                if "/i/api/graphql/" not in rurl and "/i/api/2/" not in rurl:
                    return
                if resp.status in {401, 403}:
                    return
                ctype = resp.headers.get("content-type", "")
                if "application/json" not in ctype:
                    return
                data = await resp.json()
                _extract_graphql_tweets(data, tweets_map, self.name)
                if capture_user and found_profile["profile"] is None:
                    prof = _extract_graphql_user(data, capture_user, self.name)
                    if prof:
                        found_profile["profile"] = prof
            except Exception:
                pass

        async with async_playwright() as pw:
            browser = None
            context = None
            close_context = False
            close_browser = False
            page = None
            try:
                exe = self.config.resolved_browser_executable()
                proxy = self.config.resolved_proxy()

                if cdp_url:
                    browser = await pw.chromium.connect_over_cdp(cdp_url, timeout=15000)
                    context = browser.contexts[0] if browser.contexts else await browser.new_context()
                    page = await context.new_page()
                elif injected_cookies:
                    # Fastest, cleanest, 100% isolated headless browser instance with cookie injection
                    launch_args: dict[str, Any] = {
                        "headless": bool(self.config.browser_headless),
                        "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                    }
                    if exe:
                        launch_args["executable_path"] = exe
                    if proxy:
                        launch_args["proxy"] = {"server": proxy}
                    browser = await pw.chromium.launch(**launch_args)
                    close_browser = True
                    context = await browser.new_context(
                        viewport={"width": 1280, "height": 960},
                        user_agent=(
                            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                        ),
                    )
                    close_context = True
                    await context.add_cookies(injected_cookies)
                    page = await context.new_page()
                elif _has_saved_profile_session(profile_dir):
                    launch_kwargs: dict[str, Any] = {
                        "user_data_dir": str(profile_dir),
                        "headless": bool(self.config.browser_headless),
                        "viewport": {"width": 1280, "height": 960},
                    }
                    if exe:
                        launch_kwargs["executable_path"] = exe
                    if proxy:
                        launch_kwargs["proxy"] = {"server": proxy}
                    context = await pw.chromium.launch_persistent_context(**launch_kwargs)
                    close_context = True
                    page = context.pages[0] if context.pages else await context.new_page()
                else:
                    # Anonymous headless mode (works for selected public tweet/profile pages)
                    launch_args = {
                        "headless": True,
                        "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                    }
                    if exe:
                        launch_args["executable_path"] = exe
                    if proxy:
                        launch_args["proxy"] = {"server": proxy}
                    browser = await pw.chromium.launch(**launch_args)
                    close_browser = True
                    context = await browser.new_context(
                        viewport={"width": 1280, "height": 960},
                        user_agent=(
                            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                        ),
                    )
                    close_context = True
                    page = await context.new_page()

                # Block heavy static media assets so headless collection stays ultra-fast and lightweight
                async def _block_heavy(route: Any) -> None:
                    if route.request.resource_type in {"image", "media", "font"}:
                        await route.abort()
                    else:
                        await route.continue_()

                if not cdp_url:
                    await page.route("**/*", _block_heavy)

                page.on("response", lambda r: pending_tasks.append(asyncio.create_task(handle_response(r))))
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                except Exception as nav_exc:
                    if "ERR_HTTP_RESPONSE_CODE_FAILURE" in str(nav_exc):
                        raise ProviderAuthRequiredError(
                            "AUTH_REQUIRED: X.com 拒绝了匿名/无效会话的页面请求，请配置 x_auth_token+x_ct0 或运行 `xintel browser-login`。"
                        ) from nav_exc
                    raise
                await asyncio.sleep(3.2)

                current_url = page.url.lower()
                page_title = (await page.title()).lower()
                if "/i/flow/login" in current_url or "/login" in current_url:
                    raise ProviderAuthRequiredError(
                        "AUTH_REQUIRED: X.com 要求登录（会话未登录或 Cookie 已过期），请更新 auth_token/ct0 或运行 `xintel browser-login`。"
                    )
                if "account/access" in current_url or "captcha" in page_title or "verify" in current_url:
                    raise ProviderAuthRequiredError(
                        "CHALLENGE_REQUIRED: X.com 触发了账号安全验证/人机校验，请在可见浏览器中手动完成后再重试。"
                    )

                stagnant = 0
                prev_count = len(tweets_map)
                for _ in range(max_scrolls):
                    if len(tweets_map) >= target_count:
                        break
                    await page.evaluate("window.scrollBy(0, Math.max(900, document.body.scrollHeight * 0.85))")
                    await asyncio.sleep(1.6)
                    if pending_tasks:
                        await asyncio.gather(*pending_tasks, return_exceptions=True)
                        pending_tasks.clear()
                    cur_count = len(tweets_map)
                    if cur_count == prev_count:
                        stagnant += 1
                        if stagnant >= 2:
                            break
                    else:
                        stagnant = 0
                        prev_count = cur_count

                if pending_tasks:
                    await asyncio.gather(*pending_tasks, return_exceptions=True)
                    pending_tasks.clear()

                # DOM extraction fallback if GraphQL intercepted nothing
                if not tweets_map:
                    dom_items = await page.evaluate(
                        """() => {
                            const out = [];
                            for (const art of document.querySelectorAll('article[data-testid="tweet"]')) {
                                const timeEl = art.querySelector('time');
                                const linkEl = timeEl ? timeEl.closest('a') : null;
                                const href = linkEl ? linkEl.getAttribute('href') : '';
                                const textEl = art.querySelector('[data-testid="tweetText"]');
                                out.push({
                                    href: href || '',
                                    datetime: timeEl ? (timeEl.getAttribute('datetime') || '') : '',
                                    text: textEl ? textEl.innerText : ''
                                });
                            }
                            return out;
                        }"""
                    )
                    for item in dom_items or []:
                        href = str(item.get("href") or "")
                        parts = [p for p in href.split("/") if p]
                        if len(parts) >= 3 and parts[1] == "status" and parts[2].isdigit():
                            u, tid = parts[0], parts[2]
                            iso, ts = parse_any_datetime(item.get("datetime"))
                            txt = str(item.get("text") or "")
                            h, m, urls = extract_entities_from_text(txt)
                            tweets_map[tid] = TweetRecord(
                                tweet_id=tid,
                                url=f"https://x.com/{u}/status/{tid}",
                                text=txt,
                                author_username=u,
                                created_at=iso,
                                created_timestamp=ts,
                                hashtags=h,
                                mentions=m,
                                urls=urls,
                                source_provider=f"{self.name}:dom",
                            )
            finally:
                if page and not close_context:
                    try:
                        await page.close()
                    except Exception:
                        pass
                if close_context and context:
                    try:
                        await context.close()
                    except Exception:
                        pass
                if close_browser and browser:
                    try:
                        await browser.close()
                    except Exception:
                        pass

        return list(tweets_map.values()), found_profile["profile"]

    async def search(self, spec: SearchSpec) -> list[TweetRecord]:
        query = build_web_search_query(spec)
        if not query:
            raise ProviderError("搜索关键词不能为空")
        f_param = "&f=live" if spec.sort == "latest" else ""
        url = f"https://x.com/search?q={urllib.parse.quote(query)}&src=typed_query{f_param}"
        tweets, _ = await self._collect_page_graphql(url, target_count=max(spec.limit, 20), max_scrolls=8)
        return apply_local_filters(tweets, spec)

    async def get_user_profile(self, username: str) -> Optional[AuthorProfile]:
        handle = parse_username(username)
        _, profile = await self._collect_page_graphql(
            f"https://x.com/{handle}",
            target_count=5,
            max_scrolls=1,
            capture_user=handle,
        )
        return profile

    async def get_user_tweets(
        self,
        username: str,
        *,
        limit: int = 20,
        include_replies: bool = False,
    ) -> tuple[Optional[AuthorProfile], list[TweetRecord]]:
        handle = parse_username(username)
        suffix = "/with_replies" if include_replies else ""
        tweets, profile = await self._collect_page_graphql(
            f"https://x.com/{handle}{suffix}",
            target_count=limit,
            max_scrolls=8,
            capture_user=handle,
        )
        if not include_replies:
            tweets = [t for t in tweets if not t.is_reply or t.author_username.lower() == handle.lower()]
        tweets.sort(key=lambda t: t.created_timestamp, reverse=True)
        return profile, tweets[:limit]

    async def get_tweet(self, tweet_id: str, username: Optional[str] = None) -> Optional[TweetRecord]:
        url = f"https://x.com/{username or 'i'}/status/{tweet_id}"
        tweets, _ = await self._collect_page_graphql(url, target_count=5, max_scrolls=1, allow_anonymous=True)
        for tw in tweets:
            if tw.tweet_id == tweet_id:
                return tw
        return tweets[0] if tweets else None

    async def get_thread(
        self,
        tweet_id: str,
        *,
        username: Optional[str] = None,
        max_replies: int = 30,
    ) -> ThreadResult:
        url = f"https://x.com/{username or 'i'}/status/{tweet_id}"
        tweets, _ = await self._collect_page_graphql(
            url,
            target_count=max_replies + 15,
            max_scrolls=7,
            allow_anonymous=True,
        )
        if not tweets:
            raise ProviderError(f"无头 Web 会话未采集到推文 {tweet_id} 内容")

        focus = next((t for t in tweets if t.tweet_id == tweet_id), tweets[0])
        conv_id = focus.conversation_id or focus.tweet_id
        same_conv = [t for t in tweets if not t.conversation_id or t.conversation_id == conv_id]
        if not same_conv:
            same_conv = tweets

        author_lower = focus.author_username.lower()
        thread_tweets = [t for t in same_conv if author_lower and t.author_username.lower() == author_lower]
        thread_tweets.sort(key=lambda t: (t.created_timestamp, int(t.tweet_id) if t.tweet_id.isdigit() else 0))

        thread_ids = {t.tweet_id for t in thread_tweets}
        replies = [t for t in same_conv if t.tweet_id not in thread_ids]
        replies.sort(key=lambda t: (t.metrics.likes, t.metrics.retweets, t.created_timestamp), reverse=True)

        return ThreadResult(
            root_tweet_id=thread_tweets[0].tweet_id if thread_tweets else conv_id,
            focus_tweet=focus,
            thread_tweets=thread_tweets,
            replies=replies[:max_replies],
            total_collected=len(thread_tweets) + min(len(replies), max_replies),
            provider_used=self.name,
        )

    async def get_list_tweets(self, list_id: str, *, limit: int = 30) -> list[TweetRecord]:
        lid = parse_list_id(list_id)
        tweets, _ = await self._collect_page_graphql(
            f"https://x.com/i/lists/{lid}",
            target_count=limit,
            max_scrolls=8,
        )
        tweets.sort(key=lambda t: t.created_timestamp, reverse=True)
        return tweets[:limit]
