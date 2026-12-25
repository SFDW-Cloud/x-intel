"""Standard Model Context Protocol (MCP) JSON-RPC 2.0 server over stdio.

Powered by 6 pluggable providers including the native pure-HTTP `x_graphql` (`xrev`) engine.
Exposes 17 AI-native intelligence tools and 3 read-only resources over UTF-8 binary stdio.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import traceback
from typing import Any, Optional

from . import __version__
from .models import SearchSpec
from .service import IntelService

SUPPORTED_PROTOCOL_VERSION = "2024-11-05"
PROVIDER_ENUM = ["auto", "x_graphql", "x_api", "twitterapi_io", "apify", "browser", "public"]

TOOLS: list[dict[str, Any]] = [
    {
        "name": "x_status",
        "description": (
            "检查 X-Intel 全部 6 大数据源（含 x_graphql 原生纯 HTTP GraphQL 引擎、X API v2、TwitterAPI.io、Apify、"
            "Headless 浏览器会话、免 Key 公开水合）的健康状态、代理配置、本地 SQLite FTS5 知识库统计与最近采集记录。"
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "x_search",
        "description": (
            "在 X.com 搜索推文/帖子。支持任意关键词、限定博主、话题标签、最低点赞/转发/回复数、语言、起止日期、排序（top/latest），"
            "自动按最优数据源路由并去重写入本地 SQLite FTS5 知识库。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词或 X 高级语法"},
                "from_users": {"type": "array", "items": {"type": "string"}, "description": "限定博主用户名列表"},
                "hashtags": {"type": "array", "items": {"type": "string"}, "description": "限定话题标签列表"},
                "min_likes": {"type": "integer"},
                "min_retweets": {"type": "integer"},
                "min_replies": {"type": "integer"},
                "lang": {"type": "string", "description": "如 'en'、'zh'、'ja'"},
                "since": {"type": "string", "description": "起始日期 YYYY-MM-DD"},
                "until": {"type": "string", "description": "结束日期 YYYY-MM-DD"},
                "exclude_retweets": {"type": "boolean", "default": True},
                "exclude_replies": {"type": "boolean", "default": False},
                "only_links": {"type": "boolean", "default": False},
                "only_media": {"type": "boolean", "default": False},
                "sort": {"type": "string", "enum": ["top", "latest"], "default": "top"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 200},
                "provider": {"type": "string", "enum": PROVIDER_ENUM, "default": "auto"},
                "save": {"type": "boolean", "default": True},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "x_search_users",
        "description": "按关键词、领域或昵称前缀搜索 X.com 博主账号（登录态走原生 People + Typeahead 搜索；免登录自动通过精确探测与热门话题作者聚合发现博主）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "要查找的博主昵称、领域词或关键词"},
                "limit": {"type": "integer", "default": 15, "minimum": 1, "maximum": 100},
                "save": {"type": "boolean", "default": True},
            },
            "required": ["query"],
        },
    },
    {
        "name": "x_lookup_user",
        "description": "通过 @用户名、主页链接、或**纯数字 User Rest ID（如 4398626122）**精确查询/反查博主完整资料（免登录纯 HTTP 秒级直连）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "username_or_id": {"type": "string", "description": "@handle、主页 URL 或纯数字 user_id"},
                "provider": {"type": "string", "enum": PROVIDER_ENUM, "default": "auto"},
                "save": {"type": "boolean", "default": True},
            },
            "required": ["username_or_id"],
        },
    },
    {
        "name": "x_user_timeline",
        "description": (
            "拉取指定博主（支持传 @username、主页 URL 或纯数字 user_id）的档案与最新推文。"
            "支持分栏 tab：tweets（常规）、originals（纯原创主贴）、highlights（博主精选高光）、articles（X 长文专栏）、photos、videos。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "username": {"type": "string", "description": "博主用户名、主页 URL 或纯数字 user_id"},
                "tab": {
                    "type": "string",
                    "enum": ["tweets", "originals", "highlights", "articles", "photos", "videos"],
                    "default": "tweets",
                },
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 500},
                "sort_by_likes": {"type": "boolean", "default": False, "description": "按历史最高点赞热度排序拉取代表作"},
                "include_replies": {"type": "boolean", "default": False},
                "provider": {"type": "string", "enum": PROVIDER_ENUM, "default": "auto"},
                "save": {"type": "boolean", "default": True},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["username"],
        },
    },
    {
        "name": "x_trending",
        "description": "免登录一键获取 X.com 当下全球实时热榜爆款推文（基于原生 x_graphql GlobalTrending*LoggedOut 接口），支持自动去重入库。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 25, "minimum": 1, "maximum": 100},
                "search_tab": {"type": "boolean", "default": False, "description": "是否切换到热搜趋势 Tab"},
                "save": {"type": "boolean", "default": True},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "x_get_tweet",
        "description": "通过推文 URL 或纯数字 Tweet ID 抓取单条推文或 X Article 长文（免登录纯 HTTP 直连，含完整正文、互动指标、媒体直链、引用推文与 Community Note）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url_or_id": {"type": "string", "description": "推文 URL 或纯数字 Tweet ID"},
                "provider": {"type": "string", "enum": PROVIDER_ENUM, "default": "auto"},
                "save": {"type": "boolean", "default": True},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["url_or_id"],
        },
    },
    {
        "name": "x_get_thread",
        "description": "深挖推文对应的完整作者连载 Thread 以及评论区高赞回复（免登录即可通过原生 x_graphql TweetDetail 获取对话树与精选高赞评论，支持导出 Markdown）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url_or_id": {"type": "string", "description": "推文 URL 或纯数字 Tweet ID"},
                "max_replies": {"type": "integer", "default": 30, "minimum": 0, "maximum": 100},
                "provider": {"type": "string", "enum": PROVIDER_ENUM, "default": "auto"},
                "save": {"type": "boolean", "default": True},
                "export_markdown": {"type": "boolean", "default": False},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["url_or_id"],
        },
    },
    {
        "name": "x_list_tweets",
        "description": "通过 X List 链接或纯数字 List ID 抓取列表最新推文动态。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "list_url_or_id": {"type": "string"},
                "limit": {"type": "integer", "default": 30, "minimum": 1, "maximum": 100},
                "provider": {"type": "string", "enum": PROVIDER_ENUM, "default": "auto"},
                "save": {"type": "boolean", "default": True},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["list_url_or_id"],
        },
    },
    {
        "name": "x_community_tweets",
        "description": "免登录抓取公开 X 社群（Community）最新帖子（传社群 URL 或纯数字 Community ID）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "community_id": {"type": "string", "description": "公开社群 URL 或纯数字 Community ID"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                "save": {"type": "boolean", "default": True},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["community_id"],
        },
    },
    {
        "name": "x_bookmarks",
        "description": "同步或按关键词搜索个人 X 收藏夹（Bookmarks），自动去重沉淀到本地 SQLite FTS5 知识库（需配置 x_auth_token + x_ct0）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": "", "description": "可选：在书签中搜索关键词；留空则拉取最新收藏"},
                "limit": {"type": "integer", "default": 30, "minimum": 1, "maximum": 100},
                "save": {"type": "boolean", "default": True},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "x_home_timeline",
        "description": "获取当前登录账号首页时间线（mode='for_you' 推荐流 或 'following' 关注流，支持 count 与 cursor 分页；需登录 cookie）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["for_you", "following"], "default": "for_you"},
                "count": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                "cursor": {"type": "string"},
                "save": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "x_followers",
        "description": "获取指定博主的粉丝列表，返回 users[] 与分页 cursors（需登录 cookie）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "username": {"type": "string"},
                "count": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                "cursor": {"type": "string"},
            },
            "required": ["username"],
        },
    },
    {
        "name": "x_following",
        "description": "获取指定博主的关注列表，返回 users[] 与分页 cursors（需登录 cookie）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "username": {"type": "string"},
                "count": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                "cursor": {"type": "string"},
            },
            "required": ["username"],
        },
    },
    {
        "name": "x_likes",
        "description": "查询指定用户（支持 user_id 或 @username）点赞过的推文列表（需登录 cookie）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "user_id": {"type": "string", "description": "纯数字 user_id 或 @username"},
                "count": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                "cursor": {"type": "string"},
                "save": {"type": "boolean", "default": True},
            },
            "required": ["user_id"],
        },
    },
    {
        "name": "x_notifications",
        "description": "获取当前账号通知时间线（type 取值为 All、Verified、Mentions；需登录 cookie）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": ["All", "Verified", "Mentions"], "default": "All"},
                "count": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                "cursor": {"type": "string"},
            },
        },
    },
    {
        "name": "x_explore",
        "description": "获取登录态 Explore 页（趋势与推荐时间线；若免登录请用 x_trending）。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "x_raw_query",
        "description": "直接调用 xrev 操作表（603 个只读 query）中的任意 GraphQL operation，自动补齐 __relay_internal__pv__* 参数并拒绝一切写操作 mutation。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "operation": {"type": "string", "description": "ops.txt / pv_map.json 中的只读 operation 名称"},
                "variables": {"type": "object", "description": "普通业务变量字典"},
            },
            "required": ["operation"],
        },
    },
    {
        "name": "x_watchlist_manage",
        "description": "管理持久化监控目标清单（支持监控指定博主 user、列表 list、关键词 search）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "add", "toggle", "delete"]},
                "target_type": {"type": "string", "enum": ["user", "list", "search"]},
                "value": {"type": "string"},
                "label": {"type": "string"},
                "provider_override": {"type": "string", "default": "auto"},
                "interval_minutes": {"type": "integer", "default": 60},
                "tags": {"type": "array", "items": {"type": "string"}},
                "watch_id": {"type": "integer"},
                "enabled": {"type": "boolean"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "x_watchlist_sync",
        "description": "一键增量同步全部或指定监控清单，自动去重写入本地知识库。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "watch_id": {"type": "integer"},
                "limit_per_target": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
        },
    },
    {
        "name": "x_kb_search",
        "description": "在本地 SQLite + FTS5 知识库中零网络开销检索已收集的推文（支持中英文混合全文检索、按博主/标签/点赞/日期过滤）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "author": {"type": "string"},
                "tag": {"type": "string"},
                "min_likes": {"type": "integer"},
                "since": {"type": "string"},
                "until": {"type": "string"},
                "sort": {"type": "string", "enum": ["latest", "likes", "relevance"], "default": "latest"},
                "limit": {"type": "integer", "default": 30, "minimum": 1, "maximum": 200},
                "offset": {"type": "integer", "default": 0, "minimum": 0},
            },
        },
    },
    {
        "name": "x_kb_annotate",
        "description": "为本地知识库中的推文补充自定义标签或研究笔记。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tweet_id": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "notes": {"type": "string"},
            },
            "required": ["tweet_id"],
        },
    },
    {
        "name": "x_export_digest",
        "description": "从本地知识库聚合推文并导出为结构化 Markdown 情报简报（可选调用外部 LLM 生成中文摘要）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "default": "X.com 信息情报简报"},
                "query": {"type": "string", "default": ""},
                "author": {"type": "string", "default": ""},
                "tag": {"type": "string", "default": ""},
                "min_likes": {"type": "integer"},
                "since": {"type": "string", "default": ""},
                "until": {"type": "string", "default": ""},
                "sort": {"type": "string", "enum": ["likes", "latest", "relevance"], "default": "likes"},
                "limit": {"type": "integer", "default": 30, "minimum": 1, "maximum": 100},
                "use_llm": {"type": "boolean", "default": False},
                "llm_instruction": {"type": "string", "default": ""},
                "write_file": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "x_configure",
        "description": (
            "热更新 X-Intel 配置，包括默认数据源、代理地址、x_auth_token / x_ct0（同时激活纯 HTTP x_graphql 全量接口与无头浏览器）、"
            "以及 X API / TwitterAPI.io / Apify 密钥。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "default_provider": {"type": "string", "enum": PROVIDER_ENUM},
                "proxy_url": {"type": "string"},
                "xrev_dir": {"type": "string"},
                "x_auth_token": {"type": "string"},
                "x_ct0": {"type": "string"},
                "cookie_pool": {
                    "type": "array",
                    "description": "多账号 Cookie 号池，每项包含 label / auth_token / ct0，支持自动轮换与 429 冷却切号",
                    "items": {
                        "type": "object",
                        "properties": {
                            "label": {"type": "string"},
                            "auth_token": {"type": "string"},
                            "ct0": {"type": "string"},
                        },
                        "required": ["auth_token"],
                    },
                },
                "x_bearer_token": {"type": "string"},
                "twitterapi_io_key": {"type": "string"},
                "apify_token": {"type": "string"},
                "apify_actor_id": {"type": "string"},
                "browser_cdp_url": {"type": "string"},
                "browser_headless": {"type": "boolean"},
                "rss_instances": {"type": "array", "items": {"type": "string"}},
                "llm_base_url": {"type": "string"},
                "llm_api_key": {"type": "string"},
                "llm_model": {"type": "string"},
            },
        },
    },
]

RESOURCES: list[dict[str, Any]] = [
    {
        "uri": "xintel://status",
        "name": "X-Intel Status & Providers",
        "description": "当前 6 大数据源健康状态、代理状态与知识库统计快照",
        "mimeType": "application/json",
    },
    {
        "uri": "xintel://watchlist",
        "name": "X-Intel Watchlist",
        "description": "已保存的博主、List 与关键词监控目标列表",
        "mimeType": "application/json",
    },
    {
        "uri": "xintel://recent-tweets",
        "name": "Recent Collected Tweets",
        "description": "本地知识库最近入库的 25 条推文",
        "mimeType": "application/json",
    },
]


class StdioMCPServer:
    def __init__(self, data_dir: Optional[str] = None) -> None:
        self.service = IntelService(data_dir=data_dir)

    async def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        svc = self.service
        if name == "x_status":
            return svc.status()

        if name == "x_search":
            spec = SearchSpec(
                query=str(args.get("query") or ""),
                from_users=list(args.get("from_users") or []),
                hashtags=list(args.get("hashtags") or []),
                min_likes=args.get("min_likes"),
                min_retweets=args.get("min_retweets"),
                min_replies=args.get("min_replies"),
                lang=str(args.get("lang") or ""),
                since=str(args.get("since") or ""),
                until=str(args.get("until") or ""),
                exclude_retweets=bool(args.get("exclude_retweets", True)),
                exclude_replies=bool(args.get("exclude_replies", False)),
                only_links=bool(args.get("only_links", False)),
                only_media=bool(args.get("only_media", False)),
                sort=args.get("sort") or "top",
                limit=int(args.get("limit") or 20),
                provider=str(args.get("provider") or "auto"),
            )
            return await svc.search(spec, save=bool(args.get("save", True)), tags=list(args.get("tags") or []))

        if name == "x_search_users":
            return await svc.search_users(
                str(args["query"]),
                limit=int(args.get("limit") or 15),
                save=bool(args.get("save", True)),
            )

        if name == "x_lookup_user":
            return await svc.lookup_user(
                str(args["username_or_id"]),
                provider=str(args.get("provider") or "auto"),
                save=bool(args.get("save", True)),
            )

        if name == "x_user_timeline":
            return await svc.user_timeline(
                str(args["username"]),
                limit=int(args.get("limit") or 20),
                include_replies=bool(args.get("include_replies", False)),
                tab=str(args.get("tab") or "tweets"),
                sort_by_likes=bool(args.get("sort_by_likes", False)),
                provider=str(args.get("provider") or "auto"),
                save=bool(args.get("save", True)),
                tags=list(args.get("tags") or []),
            )

        if name == "x_trending":
            return await svc.trending(
                limit=int(args.get("limit") or 25),
                search_tab=bool(args.get("search_tab", False)),
                save=bool(args.get("save", True)),
                tags=list(args.get("tags") or []),
            )

        if name == "x_get_tweet":
            return await svc.get_tweet(
                str(args["url_or_id"]),
                provider=str(args.get("provider") or "auto"),
                save=bool(args.get("save", True)),
                tags=list(args.get("tags") or []),
            )

        if name == "x_get_thread":
            return await svc.get_thread(
                str(args["url_or_id"]),
                max_replies=int(args.get("max_replies") if args.get("max_replies") is not None else 30),
                provider=str(args.get("provider") or "auto"),
                save=bool(args.get("save", True)),
                export_markdown=bool(args.get("export_markdown", False)),
                tags=list(args.get("tags") or []),
            )

        if name == "x_list_tweets":
            return await svc.list_tweets(
                str(args["list_url_or_id"]),
                limit=int(args.get("limit") or 30),
                provider=str(args.get("provider") or "auto"),
                save=bool(args.get("save", True)),
                tags=list(args.get("tags") or []),
            )

        if name == "x_community_tweets":
            return await svc.community_tweets(
                str(args["community_id"]),
                limit=int(args.get("limit") or 20),
                save=bool(args.get("save", True)),
                tags=list(args.get("tags") or []),
            )

        if name == "x_bookmarks":
            return await svc.bookmarks(
                query=str(args.get("query") or ""),
                limit=int(args.get("limit") or 30),
                save=bool(args.get("save", True)),
                tags=list(args.get("tags") or []),
            )

        if name == "x_home_timeline":
            return await svc.home_timeline(
                mode=str(args.get("mode") or "for_you"),
                limit=int(args.get("count") or 20),
                cursor=args.get("cursor"),
                save=bool(args.get("save", True)),
            )

        if name == "x_followers":
            return await svc.followers(
                str(args["username"]),
                limit=int(args.get("count") or 20),
                cursor=args.get("cursor"),
            )

        if name == "x_following":
            return await svc.following(
                str(args["username"]),
                limit=int(args.get("count") or 20),
                cursor=args.get("cursor"),
            )

        if name == "x_likes":
            return await svc.likes(
                str(args["user_id"]),
                limit=int(args.get("count") or 20),
                cursor=args.get("cursor"),
                save=bool(args.get("save", True)),
            )

        if name == "x_notifications":
            return await svc.notifications(
                timeline_type=str(args.get("type") or "All"),
                limit=int(args.get("count") or 20),
                cursor=args.get("cursor"),
            )

        if name == "x_explore":
            return await svc.explore()

        if name == "x_raw_query":
            return await svc.raw_query(str(args["operation"]), args.get("variables") or {})

        if name == "x_watchlist_manage":
            action = str(args.get("action") or "list")
            if action == "list":
                return {"ok": True, "watches": svc.list_watches()}
            if action == "add":
                return svc.add_watch(
                    target_type=str(args["target_type"]),
                    value=str(args["value"]),
                    label=str(args.get("label") or ""),
                    provider_override=str(args.get("provider_override") or "auto"),
                    interval_minutes=int(args.get("interval_minutes") or 60),
                    tags=list(args.get("tags") or []),
                )
            if action == "toggle":
                return svc.toggle_watch(int(args["watch_id"]), bool(args["enabled"]))
            if action == "delete":
                return svc.delete_watch(int(args["watch_id"]))
            raise ValueError(f"不支持的 watchlist action: {action}")

        if name == "x_watchlist_sync":
            wid = int(args["watch_id"]) if args.get("watch_id") is not None else None
            return await svc.sync_watchlist(watch_id=wid, limit_per_target=int(args.get("limit_per_target") or 20))

        if name == "x_kb_search":
            return svc.kb_search(
                query=str(args.get("query") or ""),
                author=str(args.get("author") or ""),
                tag=str(args.get("tag") or ""),
                min_likes=args.get("min_likes"),
                since=str(args.get("since") or ""),
                until=str(args.get("until") or ""),
                sort=str(args.get("sort") or "latest"),
                limit=int(args.get("limit") or 30),
                offset=int(args.get("offset") or 0),
            )

        if name == "x_kb_annotate":
            return svc.kb_annotate(
                str(args["tweet_id"]),
                tags=list(args["tags"]) if "tags" in args and args["tags"] is not None else None,
                notes=str(args["notes"]) if "notes" in args and args["notes"] is not None else None,
            )

        if name == "x_export_digest":
            return await svc.export_digest(
                title=str(args.get("title") or "X.com 信息情报简报"),
                query=str(args.get("query") or ""),
                author=str(args.get("author") or ""),
                tag=str(args.get("tag") or ""),
                min_likes=args.get("min_likes"),
                since=str(args.get("since") or ""),
                until=str(args.get("until") or ""),
                sort=str(args.get("sort") or "likes"),
                limit=int(args.get("limit") or 30),
                use_llm=bool(args.get("use_llm", False)),
                llm_instruction=str(args.get("llm_instruction") or ""),
                write_file=bool(args.get("write_file", True)),
            )

        if name == "x_configure":
            if args.get("x_auth_token") or args.get("x_ct0"):
                svc.import_cookies(
                    auth_token=str(args.get("x_auth_token") or ""),
                    ct0=str(args.get("x_ct0") or ""),
                )
            return svc.configure(args)

        raise ValueError(f"未知 MCP 工具: {name}")

    def _read_resource(self, uri: str) -> dict[str, Any]:
        if uri == "xintel://status":
            payload = self.service.status()
        elif uri == "xintel://watchlist":
            payload = {"watches": self.service.list_watches()}
        elif uri == "xintel://recent-tweets":
            payload = self.service.kb_search(limit=25, sort="latest")
        else:
            raise ValueError(f"未知资源 URI: {uri}")
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(payload, ensure_ascii=False, indent=2),
                }
            ]
        }

    async def handle_message(self, msg: dict[str, Any]) -> Optional[dict[str, Any]]:
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        if msg_id is None:
            return None

        try:
            if method == "initialize":
                client_ver = str(params.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSION)
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": client_ver,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"subscribe": False, "listChanged": False},
                        },
                        "serverInfo": {"name": "x-intel", "version": __version__},
                    },
                }

            if method == "ping":
                return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}

            if method == "tools/call":
                tool_name = str(params.get("name") or "")
                tool_args = params.get("arguments") or {}
                try:
                    result = await self._call_tool(tool_name, tool_args)
                    return {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}],
                            "isError": False,
                        },
                    }
                except Exception as exc:
                    return {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)}],
                            "isError": True,
                        },
                    }

            if method == "resources/list":
                return {"jsonrpc": "2.0", "id": msg_id, "result": {"resources": RESOURCES}}

            if method == "resources/read":
                uri = str(params.get("uri") or "")
                return {"jsonrpc": "2.0", "id": msg_id, "result": self._read_resource(uri)}

            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except Exception as exc:
            sys.stderr.write(f"[x-intel mcp error] {traceback.format_exc()}\n")
            sys.stderr.flush()
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32603, "message": str(exc)},
            }


async def run_stdio_server(data_dir: Optional[str] = None) -> None:
    server = StdioMCPServer(data_dir=data_dir)
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer

    while True:
        raw_line = await asyncio.to_thread(stdin_buf.readline)
        if not raw_line:
            break
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err_resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            stdout_buf.write((json.dumps(err_resp, ensure_ascii=False) + "\n").encode("utf-8"))
            stdout_buf.flush()
            continue

        if isinstance(msg, dict):
            reply = await server.handle_message(msg)
            if reply is not None:
                stdout_buf.write((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
                stdout_buf.flush()


def main() -> None:
    data_dir = os.environ.get("X_INTEL_DATA_DIR") or None
    try:
        asyncio.run(run_stdio_server(data_dir=data_dir))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
