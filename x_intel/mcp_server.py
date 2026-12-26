"""Standard Model Context Protocol (MCP) JSON-RPC 2.0 server over stdio.

Powered by 6 pluggable providers including the native pure-HTTP `x_graphql` (`xrev`) engine with Guest-First quota saving.
Exposes 31 AI-native intelligence tools and 4 read-only resources over UTF-8 binary stdio.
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
            "检查 X-Intel 全部 6 大数据源健康状态、Twitter 登录态 Cookie 剩余有效天数、在线真实 OAuth2 鉴权探活（识别 401/403 失效告警）、"
            "Set-Cookie 自动滚动延期保活状态、代理配置与本地 SQLite FTS5 知识库统计。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "verify_online": {
                    "type": "boolean",
                    "default": False,
                    "description": "设为 true 时立即发起在线真实 Auth 探活并触发 x.com/home Set-Cookie 滚动续期落盘（未传时每 30 分钟也会自动静默探活续期一次）",
                },
                "renew_session": {
                    "type": "boolean",
                    "default": True,
                    "description": "在线探活时是否同步请求会话握手以顺延 Cookie 过期时间并落盘",
                },
            },
            "additionalProperties": False,
        },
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
        "description": "通过 @用户名、主页链接、或**纯数字 User Rest ID（如 4398626122）**精确查询/反查博主完整资料（免登录纯 HTTP 秒级直连，可选透视真实付费订阅粉丝数）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "username_or_id": {"type": "string", "description": "@handle、主页 URL 或纯数字 user_id"},
                "include_monetization": {
                    "type": "boolean",
                    "default": False,
                    "description": "设为 true 时同步免登录查询该博主的真实付费订阅粉丝数（subscriber_count）与付费专属帖数",
                },
                "provider": {"type": "string", "enum": PROVIDER_ENUM, "default": "auto"},
                "save": {"type": "boolean", "default": True},
            },
            "required": ["username_or_id"],
        },
    },
    {
        "name": "x_batch_users",
        "description": "免登录一次性批量反查多达百个纯数字 User ID 对应的博主账号档案（绕过官方 UsersByRestIds 登录限制，零采集号额度消耗）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "user_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "纯数字 X User Rest ID 数组（如 ['12', '44196397', '1605']）",
                },
                "hydrate_full": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否并发补全每个账号的完整粉丝数、简介与建号时间（默认快速返回用户名、昵称与头像）",
                },
                "save": {"type": "boolean", "default": True},
            },
            "required": ["user_ids"],
        },
    },
    {
        "name": "x_creator_monetization",
        "description": "创作者真假变现力透视（免登录零额度消耗）：直接查出任意博主有多少『真掏钱付费订阅粉丝』（subscriber_count）、付费专属帖数量与每万粉付费转化率，一眼识别刷数据水号与真赚钱大佬。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "username_or_id": {"type": "string", "description": "@handle、主页 URL 或纯数字 user_id"},
            },
            "required": ["username_or_id"],
        },
    },
    {
        "name": "x_account_archeology",
        "description": "账号考古与人生第一条推文挖掘机：精确到毫秒查出账号注册时间、定位该博主发的人生第一条推文（登录态时间窗极速狙击 + 免登录高光深翻双引擎），并自动鉴定清帖/买来改名的假老号。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "username_or_id": {"type": "string", "description": "@handle、主页 URL 或纯数字 user_id"},
                "max_highlight_pages": {
                    "type": "integer",
                    "default": 35,
                    "minimum": 1,
                    "maximum": 120,
                    "description": "免登录高光深翻最大页数（每页约 20 条，120 页可免登录回溯 2000+ 条高光帖）",
                },
                "use_auth_search": {
                    "type": "boolean",
                    "default": True,
                    "description": "若已配置登录态，是否启用建号时间窗极速狙击（1~3 次请求精准锁定不在高光里的真正第一条推文）",
                },
                "save": {"type": "boolean", "default": True},
            },
            "required": ["username_or_id"],
        },
    },
    {
        "name": "x_user_timeline",
        "description": (
            "拉取指定博主（支持传 @username、主页 URL 或纯数字 user_id）的档案与推文。"
            "支持分栏 tab：tweets（常规）、originals（纯原创主贴）、highlights（博主精选高光，支持免登录零配额一口气深翻 1000+ 条历史爆款！）、"
            "articles（X 长文专栏）、photos、videos。"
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
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 1500},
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
        "description": (
            "免登录零配额逛公开 X 垂直社群（Community）：支持查看社群人数/简介/群规（include_info=true），"
            "并可切换 mode='ranked'（热门排行帖）、'media'（专门只捞带演示视频/动图/截图的一手新工具作品！）或 'latest'（最新帖）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "community_id": {"type": "string", "description": "公开社群 URL 或纯数字 Community ID（如 Build in Public: 1493446837214187523）"},
                "mode": {
                    "type": "string",
                    "enum": ["latest", "ranked", "media"],
                    "default": "latest",
                    "description": "latest（最新流）、ranked（社群高热排行流）、media（纯视频/动图/截图演示流）",
                },
                "include_info": {
                    "type": "boolean",
                    "default": True,
                    "description": "是否同步返回社群名称、成员人数、主题及发帖版规（rules）",
                },
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 200},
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
    {
        "name": "x_radar_scan",
        "description": (
            "五维反信息茧房 × 中国区/日本区双账号爆款选题狩猎雷达：同时执行①零预设全网英/日/中高赞盲扫（抓名单外未知黑马流量池）、"
            "②Quote引用逆向溯源与高撬动比新池自动入库、③全球实时热榜与突发新模型代号挖掘、④硅谷核心主创+中日顶流括号暗桩彩蛋扫描"
            "（如 Tibo 括号剧透 reset button / 免费额度 / GitHub 首发）、⑤中⇄英⇄日跨语种搬运时间差蓝海检测（输出中国号与日本号双语切入策略）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_market": {
                    "type": "string",
                    "enum": ["both", "cn", "jp"],
                    "default": "both",
                    "description": "目标运营市场：both（中日双账号同时出策略）、cn（中国区简中）、jp（日本区日推）",
                },
                "mode": {
                    "type": "string",
                    "enum": ["fast", "deep"],
                    "default": "fast",
                    "description": "fast（轻量防429省配额巡检）或 deep（深度广谱拓荒）",
                },
                "layers": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["blind_sweep", "insider_micro", "quote_upstream", "trending", "community_demos"],
                    },
                    "description": "启用的探测层（默认 5 层全开，含零登录配额的海外社群 Demo 视频层 community_demos）",
                },
                "hours_window": {"type": "integer", "default": 24, "minimum": 3, "maximum": 168},
                "min_likes_en": {"type": "integer", "default": 200},
                "min_likes_jp": {"type": "integer", "default": 100},
                "min_likes_cn": {"type": "integer", "default": 40},
                "custom_keywords": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：额外追加的突发关键词或新模型代号",
                },
                "check_arbitrage": {
                    "type": "boolean",
                    "default": True,
                    "description": "自动检测 Top 源头信号在简中(zh)与日推(ja)的搬运饱和度，标出 JP_BLUE_OCEAN / CN_BLUE_OCEAN / DUAL_JACKPOT",
                },
                "auto_discover_pools": {
                    "type": "boolean",
                    "default": True,
                    "description": "自动把盲扫和引用溯源发现的『名单外高撬动比黑马博主』沉淀进 discovered_pools 表",
                },
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 60},
            },
        },
    },
    {
        "name": "x_discover_pools",
        "description": (
            "反信息茧房·未知野生流量池拓荒器：查看已自动捕获的『关注名单外』高撬动比黑马博主（list）、"
            "针对英/中/日市场发起纯陌生人高赞破圈探针（probe）、或将优质黑马一键转正加入长期 Watchlist（promote / dismiss）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "probe", "promote", "dismiss"],
                    "default": "list",
                },
                "market": {
                    "type": "string",
                    "enum": ["all", "en", "cn", "jp"],
                    "default": "all",
                },
                "status": {
                    "type": "string",
                    "enum": ["all", "new", "promoted", "dismissed"],
                    "default": "all",
                },
                "query": {"type": "string", "description": "action='probe' 时的可选拓荒方向词"},
                "username": {"type": "string", "description": "action='promote' 或 'dismiss' 时的目标 @username"},
                "min_likes": {"type": "integer", "default": 120},
                "limit": {"type": "integer", "default": 25, "minimum": 1, "maximum": 100},
            },
        },
    },
    {
        "name": "x_arbitrage_check",
        "description": (
            "中⇄英⇄日跨语种信息差套利验真器：输入任意海外原帖 URL/ID 或热点话题词，实时对比其在简中（lang:zh）与日推（lang:ja）"
            "的已有搬运帖数量与最高赞竞争态势，输出中国区/日本区 0~100 蓝海指数及双账号差异化 Quote 切入方案。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tweet_url_or_id": {"type": "string", "description": "源头推文 URL 或纯数字 Tweet ID"},
                "topic_query": {"type": "string", "description": "可选：自定义话题检索式（不传则自动从原帖提取核心实体与链接）"},
                "hours_window": {"type": "integer", "default": 36, "minimum": 6, "maximum": 168},
            },
        },
    },
    {
        "name": "x_seed_packs",
        "description": (
            "查看或一键挂载内置的四大核心情报源种子包：硅谷 AI 一手主创（global_ai_insiders）、中国区简中顶流对标（cn_ai_benchmarks）、"
            "日本区日推 AI 顶流对标（jp_ai_benchmarks）、以及反信息茧房全网盲扫探针（blind_sweep_queries）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "install"], "default": "list"},
                "packs": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": [
                            "global_ai_insiders",
                            "cn_ai_benchmarks",
                            "jp_ai_benchmarks",
                            "blind_sweep_queries",
                            "global_ai_communities",
                        ],
                    },
                },
            },
        },
    },
    {
        "name": "x_search_lists",
        "description": (
            "免登录按关键词搜索公开 X 行业列表（基于最新逆向的 TickerPostsQuery product='Lists' 免登录可翻页管道），"
            "返回列表 ID、名称、成员数（member_count）、关注人数（subscriber_count）、创建者与直达链接，零消耗登录号配额。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索列表的领域关键词，如 'AI'、'MCP'、'Claude'、'Crypto'"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
            "required": ["query"],
        },
    },
    {
        "name": "x_reply_radar",
        "description": (
            "🎯 蓝 V 抢前排神评与实时每小时曝光流速雷达（融合 x-blue-growth 核心模型）：免登录并发扫描对标大 V / 种子包 / 公开社群 / 全球热榜刚发出的新帖，"
            "实时测算每小时曝光（views_per_hour）、每分钟曝光（views_per_minute）、五档热度（🌱萌芽/🍃起风/🌊涌浪/🔥沸腾/🌋喷发）、SQLite 二阶瞬时加速度"
            "（📈加速起飞）与评论区前排空旷度，按『抢前排吸曝光性价比（0-100分）』排序输出当下最值得抢评的起飞热帖。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "accounts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：指定要盯防抢前排的博主 @username 列表（不传则自动使用 seed_pack）",
                },
                "seed_pack": {
                    "type": "string",
                    "enum": ["cn_ai_benchmarks", "jp_ai_benchmarks", "global_ai_insiders", ""],
                    "default": "cn_ai_benchmarks",
                    "description": "内置种子包（简中顶流 cn_ai_benchmarks / 日推顶流 jp_ai_benchmarks / 硅谷一手主创 global_ai_insiders）",
                },
                "include_trending": {"type": "boolean", "default": True, "description": "同时扫描全球实时热榜新起飞帖"},
                "community_id": {"type": "string", "default": "", "description": "可选：同时扫描指定公开社群 ID（如 Build in Public '1493446837214187523'）"},
                "query": {"type": "string", "default": "", "description": "可选：登录态下附加的实时关键词扫描"},
                "window_minutes": {"type": "integer", "default": 180, "minimum": 10, "maximum": 1440, "description": "发帖时间窗口（分钟）"},
                "min_followers": {"type": "integer", "default": 1000, "description": "作者最低粉丝数门槛"},
                "max_existing_replies": {"type": "integer", "default": 80, "description": "现有评论数上限（越少前排越空旷）"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 60},
                "save": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "x_growth_cockpit",
        "description": (
            "📊 蓝 V 增长驾驶舱（融合 x-blue-growth 全套看板）：一键对任意账号输出 ①每小时曝光流速最高爆帖复盘榜（含相对平时中位曝光倍数）、"
            "②蓝 V 创作者收益 500K / 5M（500万）曝光达标进度、日均流速与预计达标天数（eta_days）、③0-100 粉丝质量指数名片（13 大赛道识别 + 疑似互粉号鉴定）、"
            "④『回我 X · 我回 Y』双向互动关系透视 Dashboard（自动识别双向奔赴互回好友、高频回我的铁粉与单向未回名单）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "username_or_id": {"type": "string", "description": "目标 @username、主页 URL 或纯数字 user_id"},
                "target_impressions": {
                    "type": "integer",
                    "default": 5000000,
                    "description": "90 天目标曝光门槛（如 5000000 即 5M 创作者收益线，或 500000 即 500K 阶梯目标）",
                },
                "known_90d_impressions": {
                    "type": "integer",
                    "description": "可选：填入你在 X 后台看到的当前 90 天精确累计曝光数，用于精确计算剩余缺口与达标天数",
                },
                "sample_limit": {"type": "integer", "default": 80, "minimum": 10, "maximum": 400},
                "scan_interaction_threads": {
                    "type": "integer",
                    "default": 6,
                    "minimum": 0,
                    "maximum": 12,
                    "description": "免登录并发扫描最新多少条主贴的评论区来统计『谁常回我 / 双向互动』",
                },
                "save": {"type": "boolean", "default": True},
            },
            "required": ["username_or_id"],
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
    {
        "uri": "xintel://discovered-pools",
        "name": "Anti-Bubble Discovered Wild Pools",
        "description": "反信息茧房引擎在固定名单外自动发现的高撬动比野生流量池与上游一手源",
        "mimeType": "application/json",
    },
]


class StdioMCPServer:
    def __init__(self, data_dir: Optional[str] = None) -> None:
        self.service = IntelService(data_dir=data_dir)

    async def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        svc = self.service
        if name == "x_status":
            return await svc.status_async(
                verify_online=bool(args.get("verify_online", False)),
                renew_session=bool(args.get("renew_session", True)),
            )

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
                include_monetization=bool(args.get("include_monetization", False)),
                provider=str(args.get("provider") or "auto"),
                save=bool(args.get("save", True)),
            )

        if name == "x_batch_users":
            return await svc.batch_users(
                list(args.get("user_ids") or []),
                hydrate_full=bool(args.get("hydrate_full", False)),
                save=bool(args.get("save", True)),
            )

        if name == "x_creator_monetization":
            return await svc.creator_monetization(str(args["username_or_id"]))

        if name == "x_account_archeology":
            return await svc.account_archeology(
                str(args["username_or_id"]),
                max_highlight_pages=int(args.get("max_highlight_pages") or 35),
                use_auth_search=bool(args.get("use_auth_search", True)),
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
                mode=str(args.get("mode") or "latest"),
                include_info=bool(args.get("include_info", True)),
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

        if name == "x_radar_scan":
            return await svc.radar_scan(
                target_market=str(args.get("target_market") or "both"),
                mode=str(args.get("mode") or "fast"),
                layers=list(args["layers"]) if args.get("layers") else None,
                hours_window=int(args.get("hours_window") or 24),
                min_likes_en=int(args.get("min_likes_en") if args.get("min_likes_en") is not None else 200),
                min_likes_jp=int(args.get("min_likes_jp") if args.get("min_likes_jp") is not None else 100),
                min_likes_cn=int(args.get("min_likes_cn") if args.get("min_likes_cn") is not None else 40),
                custom_keywords=list(args["custom_keywords"]) if args.get("custom_keywords") else None,
                check_arbitrage=bool(args.get("check_arbitrage", True)),
                auto_discover_pools=bool(args.get("auto_discover_pools", True)),
                limit=int(args.get("limit") or 20),
            )

        if name == "x_discover_pools":
            return await svc.discover_pools(
                action=str(args.get("action") or "list"),
                market=str(args.get("market") or "all"),
                status=str(args.get("status") or "all"),
                query=str(args.get("query") or ""),
                username=str(args.get("username") or ""),
                min_likes=int(args.get("min_likes") if args.get("min_likes") is not None else 120),
                limit=int(args.get("limit") or 25),
            )

        if name == "x_arbitrage_check":
            return await svc.arbitrage_check(
                tweet_url_or_id=str(args.get("tweet_url_or_id") or ""),
                topic_query=str(args.get("topic_query") or ""),
                hours_window=int(args.get("hours_window") or 36),
            )

        if name == "x_seed_packs":
            return svc.seed_packs(
                action=str(args.get("action") or "list"),
                packs=list(args["packs"]) if args.get("packs") else None,
            )

        if name == "x_search_lists":
            return await svc.search_lists(
                str(args["query"]),
                limit=int(args.get("limit") or 20),
            )

        if name == "x_reply_radar":
            return await svc.reply_radar(
                accounts=list(args["accounts"]) if args.get("accounts") else None,
                seed_pack=str(args.get("seed_pack") if args.get("seed_pack") is not None else "cn_ai_benchmarks"),
                include_trending=bool(args.get("include_trending", True)),
                community_id=str(args.get("community_id") or ""),
                query=str(args.get("query") or ""),
                window_minutes=int(args.get("window_minutes") or 180),
                min_followers=int(args.get("min_followers") if args.get("min_followers") is not None else 1000),
                max_existing_replies=int(args.get("max_existing_replies") if args.get("max_existing_replies") is not None else 80),
                limit=int(args.get("limit") or 20),
                save=bool(args.get("save", True)),
            )

        if name == "x_growth_cockpit":
            return await svc.growth_cockpit(
                str(args["username_or_id"]),
                target_impressions=int(args.get("target_impressions") or 5_000_000),
                known_90d_impressions=int(args["known_90d_impressions"]) if args.get("known_90d_impressions") is not None else None,
                sample_limit=int(args.get("sample_limit") or 80),
                scan_interaction_threads=int(args.get("scan_interaction_threads") if args.get("scan_interaction_threads") is not None else 6),
                save=bool(args.get("save", True)),
            )

        raise ValueError(f"未知 MCP 工具: {name}")

    def _read_resource(self, uri: str) -> dict[str, Any]:
        if uri == "xintel://status":
            payload = self.service.status()
        elif uri == "xintel://watchlist":
            payload = {"watches": self.service.list_watches()}
        elif uri == "xintel://recent-tweets":
            payload = self.service.kb_search(limit=25, sort="latest")
        elif uri == "xintel://discovered-pools":
            payload = {"pools": self.service.storage.list_discovered_pools(limit=40)}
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
