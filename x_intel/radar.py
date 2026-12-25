"""Anti-Bubble 5-Layer Viral Topic Radar & CN/JP Cross-Lingual Arbitrage Engine.

Designed to solve the static-watchlist "echo chamber / filter bubble" problem when operating
dual X (Twitter) accounts across China (Simplified Chinese) and Japan (Japanese):

1. Layer 1 - Zero-Prior Global Velocity Blind Sweep (`blind_sweep`):
   Scans EN / JP / CN public viral pools WITHOUT any `from:user` constraint using broad domain
   anchors + high-engagement thresholds, catching unknown breakout creators & wild viral posts.
2. Layer 2 - Quote-Upstream Tracing & Viral Outlier Snowballing (`quote_upstream`):
   Peels back `quoted_tweet` roots from viral CN/JP/EN posts to uncover the true upstream
   first-hand source, computes `outlier_ratio = views / followers`, and persists newly discovered
   creators into SQLite `discovered_pools`.
3. Layer 3 - Live Global Trending & Emergent Entity Mining (`trending`):
   Combines live `GlobalTrending` posts with frequency extraction of brand-new model codenames,
   version tags (e.g. `6.3 Astra`), and `github.com/owner/repo` slugs not in any preset dictionary.
4. Layer 4 - First-Hand Insider Micro-Signal & Parenthetical Easter-Egg Scanner (`insider_micro`):
   Monitors Silicon Valley core builders (Tibo, Boris Cherny, Logan Kilpatrick, etc.) + CN top
   benchmarks + JP top AI benchmarks, specifically scanning parenthetical remarks `(...)` for
   hidden hints like `(generating one for my reset button right now)`.
5. Layer 5 - CN <-> EN <-> JP Cross-Lingual Information Arbitrage (`arbitrage`):
   Checks whether an upstream EN/JP/CN breakout has already been covered in `lang:zh` and `lang:ja`,
   flagging `JP_BLUE_OCEAN`, `CN_BLUE_OCEAN`, or `DUAL_JACKPOT` with ready-to-adapt angles for both accounts.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
import math
import re
from typing import Any, Optional

from .models import SearchSpec, TweetMetrics, TweetRecord, utc_now_iso
from .query_builder import TWEET_URL_RE, parse_tweet_ref, parse_username

# ============================================================================
# Curated Multi-Market Seed Packs (Layer 4 Core Sources + Blind-Sweep Queries)
# ============================================================================

SEED_PACKS: dict[str, dict[str, Any]] = {
    "global_ai_insiders": {
        "title": "硅谷 AI 一手主创与官方核心源（抢全球 0 秒首发 & 括号暗桩）",
        "market": "en",
        "accounts": [
            {"username": "thsottiaux", "label": "Tibo (OpenAI Codex & ChatGPT 负责人·额度重置一手源)"},
            {"username": "OpenAIDevs", "label": "OpenAI Developers 官方开发者动态"},
            {"username": "OpenAI", "label": "OpenAI 官方主号"},
            {"username": "sama", "label": "Sam Altman (OpenAI CEO)"},
            {"username": "gdb", "label": "Greg Brockman (OpenAI 总裁)"},
            {"username": "kevinweil", "label": "Kevin Weil (OpenAI CPO)"},
            {"username": "bcherny", "label": "Boris Cherny (Claude Code 负责人·一手更新源)"},
            {"username": "alexalbert__", "label": "Alex Albert (Anthropic Claude Relations 负责人)"},
            {"username": "trq212", "label": "Thariq (Anthropic Claude Code 核心工程)"},
            {"username": "AnthropicAI", "label": "Anthropic 官方主号"},
            {"username": "ClaudeDevs", "label": "Claude Developers 官方开发者号"},
            {"username": "OfficialLoganK", "label": "Logan Kilpatrick (Google AI Studio / Gemini 负责人)"},
            {"username": "demishassabis", "label": "Demis Hassabis (Google DeepMind CEO)"},
            {"username": "NewsFromGoogle", "label": "Google 官方新闻一手源"},
            {"username": "GoogleAI", "label": "Google AI 官方号"},
            {"username": "karpathy", "label": "Andrej Karpathy (AI 圈最高权重风向标)"},
            {"username": "elonmusk", "label": "Elon Musk (xAI / Grok 一手剧透)"},
            {"username": "xai", "label": "xAI 官方主号"},
            {"username": "cursor_ai", "label": "Cursor 官方主号"},
            {"username": "rauchg", "label": "Guillermo Rauch (Vercel / v0 CEO)"},
            {"username": "swyx", "label": "swyx (Latent Space / AI Engineer 前沿情报)"},
            {"username": "simonw", "label": "Simon Willison (LLM / MCP / 工具最早实测者)"},
        ],
    },
    "cn_ai_benchmarks": {
        "title": "中国区（简中）AI 顶流风向标（监控同行刚抢跑的热梗与上游引用源）",
        "market": "cn",
        "accounts": [
            {"username": "mylesBaiM", "label": "myles bsi (高频模型偷跑与额度快讯赛马标杆)"},
            {"username": "JJBondBuilds", "label": "JJBond (海外神帖 Quote + 喂饭提示词收藏王)"},
            {"username": "j4kcdq", "label": "j4kcdq (白嫖焚决与高互动评论区标杆)"},
            {"username": "YxzRainy", "label": "YxzRainy (AI 产品实录与圈层情绪吐槽标杆)"},
            {"username": "op7418", "label": "歸藏 (AI 视觉/新工具/提示词头部标杆)"},
            {"username": "dotey", "label": "宝玉 (硅谷一手长文编译与深度解读标杆)"},
            {"username": "vista8", "label": "向阳乔木 (高产 AI 工具与实用技巧标杆)"},
            {"username": "oran_ge", "label": "Orange (独立开发与出海 AI 工具风向标)"},
            {"username": "linxuKieran", "label": "Kieran (AI 独立开发与高频互评节点)"},
        ],
    },
    "jp_ai_benchmarks": {
        "title": "日本区（日推）AI 顶流风向标（监控日推百万级神プロンプト、图解与個人開発爆款）",
        "market": "jp",
        "accounts": [
            {"username": "masahirochaen", "label": "茶圓将裕 (日推 AI 资讯/海外工具搬运第一流量王)"},
            {"username": "shi3z", "label": "清水亮 (日本生成 AI 教父级极客玩家)"},
            {"username": "usutaku_channel", "label": "うすたく (日推 ChatGPT / 办公神プロンプト爆款王)"},
            {"username": "ai_database", "label": "AIデータベース (日本最快海外 AI 速报与论文整理)"},
            {"username": "kajikent", "label": "梶谷健人 (海外 AI Agent / 产品深度拆解高收藏号)"},
            {"username": "karaage0703", "label": "からあげ (日本 Claude Code / MCP / 個人開発实战标杆)"},
            {"username": "tetumemo", "label": "テツメモ (日推 NotebookLM / Gemini 图解收藏怪兽)"},
            {"username": "kinopee_ai", "label": "きのぴー (日推 AI 工具实测与喂饭教程标杆)"},
        ],
    },
    "blind_sweep_queries": {
        "title": "零预设反信息茧房全网盲扫探针（不限博主，直抓英/日/中未知黑马流量池）",
        "market": "all",
        "searches": [
            {
                "label": "英文全球 AI 高赞野生破圈盲扫",
                "query": "(AI OR LLM OR agent OR Claude OR Codex OR Gemini OR GPT OR MCP OR Cursor) lang:en min_faves:250 -filter:retweets -filter:replies",
                "tags": ["radar:blind_en"],
            },
            {
                "label": "全球额度重置/免费福利/新发布暗桩盲扫",
                "query": '(\"rate limit\" OR \"usage limit\" OR \"2x\" OR \"free tier\" OR \"rolling out\" OR \"just shipped\" OR \"無料\" OR \"制限解除\" OR \"重置\" OR \"翻倍\") min_faves:60 -filter:retweets -filter:replies',
                "tags": ["radar:blind_perk"],
            },
            {
                "label": "日本区 AI 神プロンプト与個人開発野生爆款盲扫",
                "query": "(AI OR 生成AI OR プロンプト OR 個人開発 OR Claude OR ChatGPT OR Gemini OR Cursor OR エージェント) lang:ja min_faves:120 -filter:retweets -filter:replies",
                "tags": ["radar:blind_jp"],
            },
            {
                "label": "中国区简中 AI 野生黑马高赞盲扫",
                "query": "(AI OR 提示词 OR 额度 OR 白嫖 OR 开源 OR Agent OR MCP OR Claude OR Codex OR Gemini) lang:zh min_faves:45 -filter:retweets -filter:replies",
                "tags": ["radar:blind_cn"],
            },
            {
                "label": "GitHub 暴涨开源 AI/MCP/Agent 首发盲扫",
                "query": '(\"github.com/\" (AI OR agent OR mcp OR llm OR cli OR prompt OR skill)) min_faves:75 -filter:retweets -filter:replies',
                "tags": ["radar:blind_github"],
            },
        ],
    },
    "global_ai_communities": {
        "title": "海外独立开发与 AI 创作者垂直社群（零登录配额直捞一手 Demo 演示视频与新工具原帖）",
        "market": "en",
        "communities": [
            {
                "community_id": "1493446837214187523",
                "name": "Build in Public",
                "label": "全球最大独立开发者/AI新产品晒 Demo 视频一手社群",
            },
        ],
    },
}

# ============================================================================
# Micro-Signal, Parenthetical Easter-Egg & Entity Regex Detectors
# ============================================================================

PAREN_SEGMENT_RE = re.compile(r"[\(（]([^\)）]{4,160})[\)）]")

# Strict insider easter-egg hints inside parentheses (avoids false positives on generic "(プロンプト公開中)")
EASTER_EGG_HINT_RE = re.compile(
    r"\b(?:reset\s*button|resetting|rate\s*limit|usage\s*limit|2x|3x|double|unlimited|rolling\s+out|"
    r"shipping\s+(?:tonight|soon|tomorrow)|tonight|tomorrow|sneak\s*peek|secret|preview|waitlist|"
    r"astra|sol\b|opus|codex|holiday\s+gift|surprise)\b|"
    r"(?:重置按钮|重置额度|翻倍|彩蛋|剧透|悄悄|暗改|解锁上限|"
    r"リセットボタン|制限解除|制限緩和|倍増|サプライズ|こっそり)",
    re.IGNORECASE,
)

# Split #1: Actual Perks / Rate-Limit Reset / Free Tier / Quota Boost
PERK_RESET_RE = re.compile(
    r"\b(?:rate\s*limits?|usage\s*limits?|reset\s+(?:rate|usage|my|the)|2x\s+(?:the\s+)?(?:usual|limits?|usage)|"
    r"2x\s+limit|free\s+tier|free\s+for\s+(?:all|college|students)|free\s+\d+\s+months|lifting\s+the\s+usage)\b|"
    r"(?:重置额度|额度重置|双倍额度|2\s*倍额度|免费开放|全员开放|限免|白嫖|"
    r"無料開放|回数制限|制限解除|制限緩和|上限倍増|無料で使える)",
    re.IGNORECASE,
)

# Split #2: New Model Release / Rumor / Codename Leak / Major Feature Ship
MODEL_RELEASE_LEAK_RE = re.compile(
    r"\b(?:gpt-\d+(?:\.\d+)?(?:\s+[a-z][a-z0-9-]+)?|claude\s+(?:opus|sonnet|haiku)?\s*\d+(?:\.\d+)?|"
    r"opus\s+\d+\.\d+|gemini\s+\d+(?:\.\d+)?(?:\s+neon)?|grok\s*-?\s*\d+(?:\.\d+)?|"
    r"rolling\s+out\s+now|just\s+shipped|rumors\s+i've\s+been\s+hearing|holiday\s+drops)\b|"
    r"(?:偷跑|新模型|内测资格|重磅更新|新モデル|神アプデ|先行公開)",
    re.IGNORECASE,
)

# Anti-Noise Guard: reject crypto/memecoin spam, giveaways, and completely off-topic lifestyle complaints
SPAM_OR_CRYPTO_NOISE_RE = re.compile(
    r"(?:\$(?:SOL|BTC|ETH|XRP|DOGE|PEPE|MEME)\b|\b(?:memecoin|airdrop|pump\.fun|presale|token\s+launch|"
    r"follow\s*&\s*rt|rt\s+to\s+win)\b|プレゼント企画|抽選で\d+名|フォロー[&＆]RT|フォロー＆リポスト|转发抽奖)",
    re.IGNORECASE,
)

AI_TECH_RELEVANCE_RE = re.compile(
    r"(?:\b(?:AI|LLM|LLMs|GPT|ChatGPT|Claude|Anthropic|OpenAI|Gemini|DeepMind|Codex|Grok|xAI|"
    r"Cursor|Windsurf|Antigravity|MCP|Agent|Agents|Prompt|Prompts|GitHub|API|SDK|Model|Models|"
    r"DeepSeek|NotebookLM|Muse|v0|Vercel|Rust|Python|Coding|Developer|Benchmark|SFT|RLHF|AGI)\b|"
    r"生成AI|プロンプト|個人開発|エージェント|開発|モデル|コード|自動化|チャットGPT|人工知能|"
    r"大模型|提示词|智能体|开源|代码|模型|额度|算力|编程)",
    re.IGNORECASE,
)

GITHUB_REPO_RE = re.compile(
    r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)",
    re.IGNORECASE,
)

PROMPT_BOX_RE = re.compile(
    r"(?:「[^」]{18,}」|```[\s\S]{18,}```|\b(?:system\s+prompt|mega\s+prompt|copy\s+this\s+prompt)\b|"
    r"提示词[:：]|喂饭提示词|神プロンプト|プロンプト[:：]|コピペで使える)",
    re.IGNORECASE,
)

CODENAME_ENTITY_RE = re.compile(
    r"\b(?:GPT-\d+(?:\.\d+)?(?:-[A-Za-z0-9]+|\s+[A-Z][a-zA-Z0-9]+)?|"
    r"Claude\s+(?:Code|\d+(?:\.\d+)?(?:\s+(?:Opus|Sonnet|Haiku))?)|"
    r"Gemini\s+\d+(?:\.\d+)?(?:\s+(?:Pro|Flash|Ultra))?|"
    r"Grok\s*-?\s*\d+(?:\.\d+)?|"
    r"Codex|NotebookLM|Antigravity|MCP|Cursor|Windsurf|v0|Devin|DeepSeek(?:-[A-Za-z0-9.]+)?|"
    r"\d+\.\d+\s+[A-Z][a-z]{2,14})\b"
)

STOP_ENTITIES = {
    "The", "This", "That", "With", "From", "Just", "What", "When", "Where",
    "Today", "Tomorrow", "Merry", "Christmas", "Happy", "Here", "There",
}


def get_all_known_seed_handles() -> dict[str, str]:
    """Return mapping of lowercase handle -> pack_name for all built-in seed accounts."""
    out: dict[str, str] = {}
    for pack_key, pack in SEED_PACKS.items():
        for acc in pack.get("accounts") or []:
            h = str(acc.get("username") or "").strip().lower()
            if h:
                out[h] = pack_key
    return out


def infer_market_from_tweet(tweet: TweetRecord) -> str:
    lang = (tweet.lang or "").lower()
    text = tweet.text or ""
    if lang == "ja" or re.search(r"[\u3040-\u30ff]", text):
        return "jp"
    if lang.startswith("zh") or re.search(r"[\u4e00-\u9fff]", text):
        return "cn"
    if lang == "en" or re.search(r"[A-Za-z]{4,}", text):
        return "en"
    return "other"


def extract_github_repos(tweet: TweetRecord) -> list[str]:
    blob = " ".join([tweet.text or "", *(tweet.urls or [])])
    if tweet.quoted_tweet and isinstance(tweet.quoted_tweet, dict):
        blob += " " + str(tweet.quoted_tweet.get("text") or "")
    repos: list[str] = []
    for raw in GITHUB_REPO_RE.findall(blob):
        cleaned = raw.rstrip(".,;:!?)】」'\"")
        if cleaned.lower().split("/")[0] not in {"orgs", "topics", "features", "settings", "sponsors"}:
            if cleaned not in repos:
                repos.append(cleaned)
    return repos


def is_relevant_ai_tech_post(tweet: TweetRecord, *, is_known_insider: bool = False) -> bool:
    """Filter out crypto/giveaway spam and off-topic lifestyle posts that slipped into broad searches."""
    quoted = tweet.quoted_tweet if isinstance(tweet.quoted_tweet, dict) else None
    quoted_text = str(quoted.get("text") or "") if quoted else ""
    blob = f"{tweet.text or ''}\n{quoted_text}\n{' '.join(tweet.urls or [])}"
    if SPAM_OR_CRYPTO_NOISE_RE.search(blob):
        return False
    if is_known_insider:
        return True
    return bool(AI_TECH_RELEVANCE_RE.search(blob))


def analyze_tweet_signals(
    tweet: TweetRecord,
    *,
    known_handles: set[str],
    now_ts: Optional[int] = None,
) -> dict[str, Any]:
    """Run micro-signal, parenthetical easter-egg, outlier ratio, and X-official ValueModel scoring."""
    now = now_ts or int(datetime.now(timezone.utc).timestamp())
    text = tweet.text or ""
    quoted = tweet.quoted_tweet if isinstance(tweet.quoted_tweet, dict) else None
    quoted_text = str(quoted.get("text") or "") if quoted else ""
    combined_text = f"{text}\n{quoted_text}".strip()

    author_lower = (tweet.author_username or "").lower()
    is_outside_watchlist = bool(author_lower and author_lower not in known_handles)

    # 1. Parenthetical Easter-Egg Detector (catches Tibo's `(generating one for my reset button right now)`)
    easter_eggs: list[str] = []
    for seg in PAREN_SEGMENT_RE.findall(combined_text):
        if EASTER_EGG_HINT_RE.search(seg):
            easter_eggs.append(seg.strip())
    if "👀" in text and EASTER_EGG_HINT_RE.search(text) and len(text) <= 260 and not easter_eggs:
        easter_eggs.append(text.replace("\n", " ")[:110])

    # 2A. Perks / Quota Reset / Free Tier
    perk_matches = list(dict.fromkeys(m.group(0) for m in PERK_RESET_RE.finditer(combined_text)))[:5]
    # 2B. Model Release / Codename Leak / Major Feature Rollout
    model_leak_matches = list(dict.fromkeys(m.group(0) for m in MODEL_RELEASE_LEAK_RE.finditer(combined_text)))[:5]

    # 3. GitHub Open-Source Repo Launch
    github_repos = extract_github_repos(tweet)

    # 4. Prompt Box / Bookmark Magnet Gene
    likes = max(0, int(tweet.metrics.likes or 0))
    retweets = max(0, int(tweet.metrics.retweets or 0))
    replies = max(0, int(tweet.metrics.replies or 0))
    quotes = max(0, int(tweet.metrics.quotes or 0))
    bookmarks = max(0, int(tweet.metrics.bookmarks or 0))
    views = int(tweet.metrics.views or 0)
    bookmark_like_ratio = round(bookmarks / max(likes, 1), 3) if bookmarks > 0 else 0.0
    has_prompt_box = bool(PROMPT_BOX_RE.search(combined_text))
    is_bookmark_magnet = has_prompt_box or (bookmarks >= 15 and bookmark_like_ratio >= 0.35)

    # 5. Viral Outlier Ratio (breaks filter bubble by spotting small/medium accounts exploding in reach)
    followers = max(0, int(tweet.author_followers or 0))
    estimated_views = views if views > 0 else (likes * 48 + retweets * 90 + replies * 60)
    outlier_denom = max(followers, 250)
    outlier_ratio = round(estimated_views / outlier_denom, 2) if estimated_views > 0 else 0.0

    # 6. Age & X Official `xai-value-model` (2026-12-23) Weighted Velocity
    created_ts = int(tweet.created_timestamp or 0)
    age_hours = round(max(0.15, (now - created_ts) / 3600.0), 2) if created_ts > 0 else 6.0
    has_video = any(m.type in {"video", "animated_gif"} for m in (tweet.media or []))

    # Official ValueModelWeights: fav=0.708, retweet=1.0, reply=5.0, quote=7.0, share/bookmark=2.118, video=25.0
    official_weighted_eng = (
        likes * 0.708
        + retweets * 1.0
        + replies * 5.0
        + quotes * 7.0
        + bookmarks * 2.118
        + (25.0 if has_video else 0.0)
    )
    eng_velocity = round(official_weighted_eng / max(age_hours, 0.35), 2)

    signal_tags: list[str] = []
    if easter_eggs:
        signal_tags.append("easter_egg_parenthetical")
    if perk_matches:
        signal_tags.append("perk_quota_reset")
    if model_leak_matches:
        signal_tags.append("model_release_or_leak")
    if github_repos:
        signal_tags.append("github_open_source")
    if is_bookmark_magnet:
        signal_tags.append("prompt_or_bookmark_magnet")
    if is_outside_watchlist and (outlier_ratio >= 6.0 or likes >= 180):
        signal_tags.append("wild_breakout_pool")
    if quoted and quoted.get("author_username"):
        q_author = str(quoted.get("author_username") or "").lower()
        if q_author and q_author not in known_handles:
            signal_tags.append("new_upstream_quoted_source")

    # Composite Radar Priority Score (balances fresh insider scoops with wild high-outlier breakouts)
    base_score = math.log10(max(1.0, official_weighted_eng) + 1.0) * 28.0 + min(140.0, eng_velocity * 0.35)
    if views > 0:
        base_score += math.log10(views + 10.0) * 16.0
    if easter_eggs:
        base_score *= 1.58
    if perk_matches:
        base_score *= 1.35
    if model_leak_matches:
        base_score *= 1.26
    if github_repos:
        base_score *= 1.25
    if is_bookmark_magnet:
        base_score *= 1.22
    if is_outside_watchlist and outlier_ratio >= 8.0:
        base_score *= 1.24
    # First-mover freshness boost for core Silicon Valley / CN / JP insiders posting within the last 4 hours
    if not is_outside_watchlist and age_hours <= 4.0 and (easter_eggs or perk_matches or model_leak_matches or github_repos):
        base_score = max(base_score, 320.0) * 1.32
    elif age_hours <= 3.0:
        base_score *= 1.28
    elif age_hours > 30.0:
        base_score *= 0.65

    entities = [
        e.strip()
        for e in CODENAME_ENTITY_RE.findall(combined_text)
        if e.strip() not in STOP_ENTITIES and len(e.strip()) >= 3
    ]
    for repo in github_repos:
        entities.append(repo)

    return {
        "market": infer_market_from_tweet(tweet),
        "age_hours": age_hours,
        "is_outside_watchlist": is_outside_watchlist,
        "outlier_ratio": outlier_ratio,
        "bookmark_like_ratio": bookmark_like_ratio,
        "eng_velocity": eng_velocity,
        "radar_score": round(base_score, 1),
        "signal_tags": signal_tags,
        "easter_eggs": easter_eggs,
        "perk_matches": perk_matches,
        "model_leak_matches": model_leak_matches,
        "github_repos": github_repos,
        "entities": list(dict.fromkeys(entities))[:6],
    }


def resolve_upstream_original_target(tweet: TweetRecord) -> dict[str, Any]:
    """Always trace back to the true first-hand upstream original post (Quote root or embedded X status URL)."""
    quoted = tweet.quoted_tweet if isinstance(tweet.quoted_tweet, dict) else None
    if quoted and quoted.get("url") and quoted.get("author_username"):
        q_author = str(quoted.get("author_username") or "")
        q_url = str(quoted["url"])
        is_self_quote = q_author.lower() == (tweet.author_username or "").lower()
        return {
            "upstream_original_url": q_url,
            "upstream_original_author": f"@{q_author}",
            "discovered_via_url": tweet.url,
            "is_secondhand_relay": not is_self_quote,
        }

    # Check if text or expanded URLs embed an upstream x.com/<author>/status/<id> link
    blob = " ".join([tweet.text or "", *(tweet.urls or [])])
    for m in TWEET_URL_RE.finditer(blob):
        u_author, u_tid = m.group(1), m.group(2)
        if u_tid != tweet.tweet_id and u_author.lower() not in {"i", "i/web", (tweet.author_username or "").lower()}:
            return {
                "upstream_original_url": f"https://x.com/{u_author}/status/{u_tid}",
                "upstream_original_author": f"@{u_author}",
                "discovered_via_url": tweet.url,
                "is_secondhand_relay": True,
            }

    return {
        "upstream_original_url": tweet.url,
        "upstream_original_author": f"@{tweet.author_username}",
        "discovered_via_url": tweet.url,
        "is_secondhand_relay": False,
    }


def build_dual_market_pitches(
    tweet: TweetRecord,
    signals: dict[str, Any],
    arbitrage: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Generate actionable, zero-AI-cliche Quote/Post playbooks for both China (CN) and Japan (JP) accounts."""
    upstream = resolve_upstream_original_target(tweet)
    quote_target_url = upstream["upstream_original_url"]
    quote_target_author = upstream["upstream_original_author"]

    easter_eggs = signals.get("easter_eggs") or []
    github_repos = signals.get("github_repos") or []
    perk_matches = signals.get("perk_matches") or []
    model_leak_matches = signals.get("model_leak_matches") or []
    entities = signals.get("entities") or []
    focus_entity = (
        github_repos[0]
        if github_repos
        else (model_leak_matches[0] if model_leak_matches else (entities[0] if entities else quote_target_author))
    )

    arb_tag = (arbitrage or {}).get("opportunity_tag", "UNCHECKED")

    # China Account (Simplified Chinese) Pitch — strictly distinct per signal category!
    if easter_eggs:
        cn_angle = (
            f"【暗桩彩蛋 Quote 破冰法】直接 Quote {quote_target_author} 原帖 ({quote_target_url})，"
            f"首行点破大多数人滑过去没注意到的括号细节「{easter_eggs[0][:65]}」，"
            "控制在 130~170 字、空行呼吸率 40%，结尾抛 1/2 二选一竞猜钩住同行评论盖楼（禁 🚨/🙄/🤡）。"
        )
    elif github_repos:
        cn_angle = (
            f"【开源神器 + 喂饭提示词框收割收藏】配 15 秒终端/界面实录视频或 Quote 原帖 ({quote_target_url})，"
            f"3 条短要点讲清 `{github_repos[0]}` 省了什么钱/时间，正文末尾附一段 `「阅读这个仓库 README 帮我本地自动配置...」` "
            "喂饭提示词框（吃满 10x 收藏率），GitHub 链接放评论区 1 楼第 0 秒同步发出！"
        )
    elif perk_matches:
        cn_angle = (
            f"【一手白嫖/额度重置速报】直接 Quote {quote_target_author} ({quote_target_url})，"
            f"首句亮出福利数字（{' / '.join(perk_matches[:2])}），短句分段讲清领取门槛与截止时间，"
            "结尾反问一句“你们的账号额度刷出来了吗？”骗实测评论。"
        )
    elif model_leak_matches:
        cn_angle = (
            f"【新模型偷跑/前沿爆料快讯】Quote {quote_target_author} ({quote_target_url})，"
            f"首句直接点名焦点模型（{' / '.join(model_leak_matches[:2])}），用 3 条呼吸感短句拆出最炸裂的爆料细节或翻车点，"
            "结尾抛二选一投票（“你们觉得这波年底前真能放出来吗？”）或召唤 @grok 交叉核实。"
        )
    else:
        cn_angle = (
            f"【海外高收藏干货信息差】Quote {quote_target_author} ({quote_target_url})，"
            f"围绕 `{focus_entity}` 提炼最反直觉的 1 个实操结论 + 1 段可直接复制的 `「...」` 喂饭提示词框，严控 200 字以内。"
        )

    # Japan Account (Idiomatic Japanese X / 日推) Pitch — strictly distinct per signal category!
    if easter_eggs:
        jp_angle = (
            f"【日推速報・隠し伏線 Quote】{quote_target_author} の元ポスト ({quote_target_url}) を引用RP。"
            f"1行目は「【速報】これ本文のカッコ内にヤバい伏線入ってる…」で始め、「{easter_eggs[0][:55]}」を指摘し、"
            "予想を「・」3行の箇条書きで整理。最後は「みんなはどっちが来ると思う？👀」でリプ欄を活性化。"
        )
    elif perk_matches:
        jp_angle = (
            f"【日推朗報・無料枠/制限緩和 Quote】{quote_target_author} ({quote_target_url}) を引用RP。"
            f"「【朗報】{focus_entity} ユーザー歓喜（{' / '.join(perk_matches[:2])}）」から入り、対象プラン・期間を3行の箇条書きで整理。"
            "「自分の環境でも反映されたかリプで教えて！」でエンゲージメント獲得。"
        )
    elif model_leak_matches:
        jp_angle = (
            f"【日推海外リーク/最新動向まとめ】{quote_target_author} ({quote_target_url}) を引用RP。"
            f"「海外Xで話題になってる『{' / '.join(model_leak_matches[:2])}』の最新情報まとめ👇」から入り、"
            "核心ポイントを「・」3〜4行で端的に翻訳要約（日推は海外一次情報の簡潔な日本語要約が圧倒的に伸びる）。"
        )
    elif github_repos:
        jp_angle = (
            f"【日推ブクマ爆増・GitHub神ツール紹介】元ポスト ({quote_target_url}) を引用または15秒デモ動画を添付。"
            f"「GitHubで急上昇中の『{github_repos[0]}』が便利すぎる…」から入り、何が解決できるかを3行でまとめ、"
            "「コピペで導入できるプロンプトはリプ欄に置きました👇」で1コメ目にリンク＋プロンプトを配置。"
        )
    else:
        jp_angle = (
            f"【日推保存版・神プロンプト/活用術】{quote_target_author} ({quote_target_url}) を引用RP。"
            f"『{focus_entity}』の結論を端的に1行＋「コピペで使えるプロンプト」を「」枠で掲載（日推は有益プロンプトのブクマ率が極めて高い）。"
        )

    return {
        "upstream_original_url": quote_target_url,
        "upstream_original_author": quote_target_author,
        "discovered_via_url": upstream["discovered_via_url"],
        "is_secondhand_relay": upstream["is_secondhand_relay"],
        "quote_rule": "【全局硬规范】凡可带原帖或 Quote 效果更好的选题，一律直接 Quote 最上游一手原帖链接（或附在成稿末尾），严禁引用二道搬运号！",
        "recommended_quote_url": quote_target_url,
        "recommended_quote_author": quote_target_author,
        "arbitrage_badge": arb_tag,
        "pitch_cn": cn_angle,
        "pitch_jp": jp_angle,
    }


def build_arbitrage_probe_query(tweet: TweetRecord, signals: dict[str, Any]) -> str:
    """Construct an anti-copycat entity+URL query to catch both direct Quotes AND uncredited translations."""
    repos = signals.get("github_repos") or []
    if repos:
        repo_name = repos[0].split("/")[-1]
        return f'"{repos[0]}" OR "{repo_name}"'

    quoted = tweet.quoted_tweet if isinstance(tweet.quoted_tweet, dict) else None
    target_tid = str(quoted.get("tweet_id") or "") if (quoted and quoted.get("tweet_id")) else tweet.tweet_id
    target_author = str(quoted.get("author_username") or "") if (quoted and quoted.get("author_username")) else tweet.author_username

    generic = {"ai", "llm", "mcp", "gpt", "claude", "gemini", "codex", "cursor"}
    specific_entities = [e for e in (signals.get("entities") or []) if e.lower() not in generic]
    for m in (signals.get("model_leak_matches") or []):
        if m.lower() not in generic and m not in specific_entities and len(m) >= 4:
            specific_entities.append(m)

    # Also detect distinctive proper nouns in text like Muse, Proteo-R2, NotebookLM
    extra_proper = re.findall(r"\b(?:Muse|Proteo-[A-Za-z0-9]+|Astra|Sol|Neon\s*2|Smooth)\b", tweet.text or "")
    for ep in extra_proper:
        if ep not in specific_entities:
            specific_entities.append(ep)

    parts: list[str] = []
    if target_tid:
        parts.append(f"url:{target_tid}")
    if len(specific_entities) >= 2:
        parts.append(f'("{specific_entities[0]}" "{specific_entities[1]}")')
    elif len(specific_entities) == 1:
        parts.append(f'"{specific_entities[0]}"')
    elif target_author:
        parts.append(f'"{target_author}"')
    return " OR ".join(parts[:2])


class AntiBubbleRadarEngine:
    """Executes the 5-layer anti-bubble discovery & CN/JP cross-lingual arbitrage workflow."""

    def __init__(self, service: Any) -> None:
        self.service = service

    def _known_handles_set(self) -> set[str]:
        known = set(get_all_known_seed_handles().keys())
        for w in self.service.storage.list_watch_targets(enabled_only=False):
            if w.target_type == "user" and w.value:
                known.add(w.value.strip().lstrip("@").lower())
        return known

    async def _safe_search(self, spec: SearchSpec, warnings: list[str], tag: str) -> list[TweetRecord]:
        try:
            tweets, _, _, w = await self.service.router.search(spec)
            for msg in w:
                if msg not in warnings:
                    warnings.append(msg)
            if tweets:
                self.service.storage.upsert_tweets(tweets, extra_tags=["radar", tag])
            await asyncio.sleep(0.18)  # Gentle pacing to protect rate-limit budget
            return tweets
        except Exception as exc:
            warnings.append(f"[{tag}] 探测受限: {exc}")
            return []

    async def check_topic_arbitrage(
        self,
        *,
        tweet_url_or_id: str = "",
        topic_query: str = "",
        hours_window: int = 36,
    ) -> dict[str, Any]:
        """Measure CN (`lang:zh`) vs JP (`lang:ja`) coverage saturation to uncover cross-lingual blue oceans."""
        warnings: list[str] = []
        focal_tweet: Optional[TweetRecord] = None
        known = self._known_handles_set()

        if tweet_url_or_id.strip():
            _, tid = parse_tweet_ref(tweet_url_or_id.strip())
            if tid:
                res = await self.service.get_tweet(tid, save=True, tags=["arbitrage_check"])
                focal_tweet = TweetRecord(**res["tweet"])

        signals: dict[str, Any] = {}
        if focal_tweet:
            signals = analyze_tweet_signals(focal_tweet, known_handles=known)
            probe_q = topic_query.strip() or build_arbitrage_probe_query(focal_tweet, signals)
        else:
            probe_q = topic_query.strip()

        if not probe_q:
            raise ValueError("请提供 tweet_url_or_id 或 topic_query 以检测中日跨区时间差")

        since_date = (datetime.now(timezone.utc) - timedelta(hours=max(12, hours_window))).strftime("%Y-%m-%d")

        cn_tweets = await self._safe_search(
            SearchSpec(
                query=probe_q,
                lang="zh",
                since=since_date,
                exclude_retweets=True,
                sort="top",
                limit=15,
            ),
            warnings,
            "arb:cn",
        )
        jp_tweets = await self._safe_search(
            SearchSpec(
                query=probe_q,
                lang="ja",
                since=since_date,
                exclude_retweets=True,
                sort="top",
                limit=15,
            ),
            warnings,
            "arb:jp",
        )

        cn_viral = [t for t in cn_tweets if (t.metrics.likes or 0) >= 15]
        jp_viral = [t for t in jp_tweets if (t.metrics.likes or 0) >= 15]
        cn_max_likes = max([(t.metrics.likes or 0) for t in cn_tweets], default=0)
        jp_max_likes = max([(t.metrics.likes or 0) for t in jp_tweets], default=0)

        # Compute 0~100 Blue-Ocean Score (100 = completely untapped blue ocean!)
        cn_blue_score = max(0, 100 - len(cn_viral) * 22 - min(45, cn_max_likes // 15))
        jp_blue_score = max(0, 100 - len(jp_viral) * 22 - min(45, jp_max_likes // 20))

        if cn_blue_score >= 70 and jp_blue_score >= 70:
            opp_tag = "DUAL_JACKPOT"
            verdict = "🔥 中日双区均处于未饱和蓝海期！建议中国号与日本号同时抢发首发 Quote！"
        elif jp_blue_score >= 70 and cn_blue_score < 70:
            opp_tag = "JP_BLUE_OCEAN"
            verdict = "🟢 日本区（日推）蓝海时间差！简中已有人抢跑，但日推几乎无人搬运，立刻发日本号通吃！"
        elif cn_blue_score >= 70 and jp_blue_score < 70:
            opp_tag = "CN_BLUE_OCEAN"
            verdict = "🟢 中国区（简中）蓝海时间差！日推/海外已热，简中尚无高赞搬运，立刻发中国号抢首发！"
        else:
            opp_tag = "HOT_COMPETITIVE"
            verdict = "⚡ 中日双区均已进入高热讨论期，适合用『独家括号细节 / 喂饭提示词框 / 实测对比』打差异化二创。"

        arb_summary = {
            "probe_query": probe_q,
            "opportunity_tag": opp_tag,
            "verdict": verdict,
            "cn_blue_ocean_score": cn_blue_score,
            "jp_blue_ocean_score": jp_blue_score,
            "cn_coverage": {
                "total_posts": len(cn_tweets),
                "viral_posts_15plus_likes": len(cn_viral),
                "max_likes": cn_max_likes,
                "top_competitors": [
                    {"author": f"@{t.author_username}", "likes": t.metrics.likes, "views": t.metrics.views, "url": t.url}
                    for t in cn_tweets[:3]
                ],
            },
            "jp_coverage": {
                "total_posts": len(jp_tweets),
                "viral_posts_15plus_likes": len(jp_viral),
                "max_likes": jp_max_likes,
                "top_competitors": [
                    {"author": f"@{t.author_username}", "likes": t.metrics.likes, "views": t.metrics.views, "url": t.url}
                    for t in jp_tweets[:3]
                ],
            },
        }

        pitches = build_dual_market_pitches(focal_tweet, signals, arb_summary) if focal_tweet else None
        return {
            "ok": True,
            "focal_tweet": focal_tweet.compact_dict() if focal_tweet else None,
            "signals": signals or None,
            "arbitrage": arb_summary,
            "dual_account_playbook": pitches,
            "warnings": warnings,
        }

    async def scan(
        self,
        *,
        target_market: str = "both",
        mode: str = "fast",
        layers: Optional[list[str]] = None,
        hours_window: int = 24,
        min_likes_en: int = 200,
        min_likes_jp: int = 100,
        min_likes_cn: int = 40,
        custom_keywords: Optional[list[str]] = None,
        check_arbitrage: bool = True,
        auto_discover_pools: bool = True,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Run multi-layer anti-bubble discovery + CN/JP dual-market topic hunting."""
        active_layers = set(
            layers or ["blind_sweep", "insider_micro", "quote_upstream", "trending", "community_demos"]
        )
        deep = mode == "deep"
        now_dt = datetime.now(timezone.utc)
        now_ts = int(now_dt.timestamp())
        cutoff_ts = int((now_dt - timedelta(hours=max(3, hours_window))).timestamp())
        since_date = (now_dt - timedelta(hours=max(24, hours_window + 6))).strftime("%Y-%m-%d")

        known_handles = self._known_handles_set()
        warnings: list[str] = []
        collected_by_id: dict[str, TweetRecord] = {}
        layer_origins: dict[str, set[str]] = {}
        upstream_quote_counter: Counter[str] = Counter()
        upstream_quote_samples: dict[str, dict[str, Any]] = {}
        api_calls_used = 0

        def _ingest(tweets: list[TweetRecord], origin_label: str) -> None:
            is_insider_layer = "insider" in origin_label or "benchmarks" in origin_label
            for tw in tweets:
                if not tw.tweet_id or tw.is_retweet:
                    continue
                author_is_known = (tw.author_username or "").lower() in known_handles
                if not is_relevant_ai_tech_post(tw, is_known_insider=(is_insider_layer or author_is_known)):
                    continue
                if tw.created_timestamp and tw.created_timestamp < cutoff_ts:
                    # Keep slightly older posts only if they are massive breakouts or carry easter eggs
                    if (tw.metrics.likes or 0) < 400:
                        continue
                prev = collected_by_id.get(tw.tweet_id)
                if not prev or (tw.metrics.likes or 0) >= (prev.metrics.likes or 0):
                    collected_by_id[tw.tweet_id] = tw
                layer_origins.setdefault(tw.tweet_id, set()).add(origin_label)

                # Track upstream quoted tweets (Layer 2 Quote-Upstream Snowballing)
                if isinstance(tw.quoted_tweet, dict) and tw.quoted_tweet.get("tweet_id"):
                    q_tid = str(tw.quoted_tweet["tweet_id"])
                    q_user = str(tw.quoted_tweet.get("author_username") or "").strip()
                    if q_user:
                        upstream_quote_counter[q_user.lower()] += 1
                        upstream_quote_samples[q_user.lower()] = {
                            "tweet_id": q_tid,
                            "username": q_user,
                            "url": str(tw.quoted_tweet.get("url") or f"https://x.com/{q_user}/status/{q_tid}"),
                            "text": str(tw.quoted_tweet.get("text") or ""),
                            "likes": int(tw.quoted_tweet.get("likes") or 0),
                            "quoted_by": tw.author_username,
                        }

        has_search_auth = self.service.router.graphql_provider().has_auth_cookies()

        # --------------------------------------------------------------------
        # Layer 1: Zero-Prior Global Velocity Blind Sweep (Breaks Account Bubble!)
        # --------------------------------------------------------------------
        if "blind_sweep" in active_layers:
            probes: list[tuple[str, SearchSpec]] = [
                (
                    "L1:blind_en_breakout",
                    SearchSpec(
                        query="(AI OR LLM OR agent OR Claude OR Codex OR Gemini OR GPT OR MCP OR Cursor)",
                        lang="en",
                        min_likes=min_likes_en,
                        since=since_date,
                        exclude_retweets=True,
                        exclude_replies=True,
                        sort="top",
                        limit=25 if deep else 18,
                    ),
                ),
                (
                    "L1:blind_perk_secret",
                    SearchSpec(
                        query='("rate limit" OR "usage limit" OR "2x" OR "free tier" OR "rolling out" OR "just shipped" OR "無料" OR "制限解除" OR "重置" OR "翻倍")',
                        min_likes=max(35, min_likes_cn),
                        since=since_date,
                        exclude_retweets=True,
                        exclude_replies=True,
                        sort="top",
                        limit=20 if deep else 15,
                    ),
                ),
                (
                    "L1:blind_github_launch",
                    SearchSpec(
                        query='("github.com/" (AI OR agent OR mcp OR llm OR cli OR prompt OR skill))',
                        min_likes=max(50, min_likes_jp // 2),
                        since=since_date,
                        exclude_retweets=True,
                        exclude_replies=True,
                        sort="top",
                        limit=18 if deep else 12,
                    ),
                ),
            ]
            if target_market in {"both", "jp"}:
                probes.append(
                    (
                        "L1:blind_jp_pool",
                        SearchSpec(
                            query="(AI OR 生成AI OR プロンプト OR 個人開発 OR Claude OR ChatGPT OR Gemini OR Cursor OR エージェント)",
                            lang="ja",
                            min_likes=min_likes_jp,
                            since=since_date,
                            exclude_retweets=True,
                            exclude_replies=True,
                            sort="top",
                            limit=22 if deep else 15,
                        ),
                    )
                )
            if target_market in {"both", "cn"}:
                probes.append(
                    (
                        "L1:blind_cn_pool",
                        SearchSpec(
                            query="(AI OR 提示词 OR 额度 OR 白嫖 OR 开源 OR Agent OR MCP OR Claude OR Codex OR Gemini)",
                            lang="zh",
                            min_likes=min_likes_cn,
                            since=since_date,
                            exclude_retweets=True,
                            exclude_replies=True,
                            sort="top",
                            limit=20 if deep else 14,
                        ),
                    )
                )
            if custom_keywords:
                clean_kws = [k.strip() for k in custom_keywords if k and k.strip()]
                if clean_kws:
                    kw_or = "(" + " OR ".join(f'"{k}"' if " " in k else k for k in clean_kws[:8]) + ")"
                    probes.append(
                        (
                            "L1:custom_keywords",
                            SearchSpec(
                                query=kw_or,
                                min_likes=25,
                                since=since_date,
                                exclude_retweets=True,
                                sort="top",
                                limit=18,
                            ),
                        )
                    )

            for tag, spec in probes:
                api_calls_used += 1
                _ingest(await self._safe_search(spec, warnings, tag), tag)

        # --------------------------------------------------------------------
        # Layer 4: Insider Micro-Signal & CN/JP Benchmark Batched Scan
        # (Catches low-like/early posts & parenthetical easter eggs like Tibo!)
        # --------------------------------------------------------------------
        if "insider_micro" in active_layers:
            insider_handles = [a["username"] for a in SEED_PACKS["global_ai_insiders"]["accounts"]]
            cn_handles = [a["username"] for a in SEED_PACKS["cn_ai_benchmarks"]["accounts"]]
            jp_handles = [a["username"] for a in SEED_PACKS["jp_ai_benchmarks"]["accounts"]]

            if has_search_auth:
                # In fast mode combine 22 Silicon Valley insiders into 1~2 compact queries to conserve 15-min rate limits
                batches: list[tuple[str, list[str]]] = (
                    [
                        ("L4:silicon_valley_insiders_1", insider_handles[:11]),
                        ("L4:silicon_valley_insiders_2", insider_handles[11:]),
                    ]
                    if deep
                    else [("L4:silicon_valley_insiders", insider_handles[:14])]
                )
                if target_market in {"both", "cn"}:
                    batches.append(("L4:cn_top_benchmarks", cn_handles))
                if target_market in {"both", "jp"}:
                    batches.append(("L4:jp_top_benchmarks", jp_handles))

                for b_label, handles in batches:
                    if not handles:
                        continue
                    api_calls_used += 1
                    _ingest(
                        await self._safe_search(
                            SearchSpec(
                                from_users=handles,
                                since=since_date,
                                exclude_retweets=True,
                                exclude_replies=True,
                                sort="latest" if "insiders" in b_label else "top",
                                limit=25 if deep else 18,
                            ),
                            warnings,
                            b_label,
                        ),
                        b_label,
                    )
            else:
                # Guest-mode zero-cookie fallback: directly inspect top bellwether timelines
                guest_sample = ["thsottiaux", "bcherny", "OfficialLoganK", "OpenAIDevs", "mylesBaiM", "masahirochaen"]
                for h in guest_sample:
                    try:
                        _, tws = await self.service.router.graphql_provider().get_user_tweets(
                            h, limit=6, include_replies=False, tab="originals"
                        )
                        _ingest(tws, f"L4:guest_insider:@{h}")
                    except Exception:
                        continue

        # --------------------------------------------------------------------
        # Layer 3: Live Global Trending (Catches Zero-Keyword Black-Swan Events)
        # --------------------------------------------------------------------
        if "trending" in active_layers:
            try:
                trend_tweets = await self.service.router.graphql_provider().get_trending(limit=20)
                ai_or_tech_trends = [
                    t
                    for t in trend_tweets
                    if re.search(
                        r"\b(?:AI|GPT|Claude|Gemini|Grok|OpenAI|Elon|Apple|Google|Nvidia|Agent|Robot|Tech|Code)\b|"
                        r"(?:生成AI|プロンプト|大模型|开源|人工智能)",
                        t.text or "",
                        re.IGNORECASE,
                    )
                ]
                _ingest(ai_or_tech_trends, "L3:global_trending")
            except Exception as exc:
                warnings.append(f"[L3:trending] 热榜读取受限: {exc}")

        # --------------------------------------------------------------------
        # Layer 6: Zero-Quota Overseas Community Demo Media & Ranked Stream
        # (Uses Guest `communityTimelineMediaQuery` + `communityTimelineRankedQuery`: 0 Auth quota!)
        # --------------------------------------------------------------------
        if "community_demos" in active_layers:
            comm_seeds = (SEED_PACKS.get("global_ai_communities") or {}).get("communities") or []
            gql_prov = self.service.router.graphql_provider()
            for cmeta in comm_seeds:
                cid = str(cmeta.get("community_id") or "").strip()
                cname = str(cmeta.get("name") or cid)
                if not cid:
                    continue
                for cmode in (("media", "ranked") if deep else ("media",)):
                    try:
                        comm_tws = await gql_prov.get_community_tweets(
                            cid,
                            limit=20 if deep else 12,
                            mode=cmode,  # type: ignore[arg-type]
                        )
                        _ingest(comm_tws, f"L6:community_{cmode}:{cname}")
                    except Exception as exc:
                        warnings.append(f"[L6:community:{cname}] 读取受限: {exc}")

        # --------------------------------------------------------------------
        # Layer 2: Quote-Upstream Root Hydration & Wild Pool Auto-Discovery
        # --------------------------------------------------------------------
        newly_discovered_pools: list[dict[str, Any]] = []
        if "quote_upstream" in active_layers and upstream_quote_samples:
            # Hydrate top upstream quoted tweets whose full metrics aren't in collected_by_id yet
            candidates_to_hydrate = [
                sample
                for handle_low, sample in upstream_quote_samples.items()
                if sample["tweet_id"] not in collected_by_id
                and (upstream_quote_counter[handle_low] >= 2 or sample["likes"] >= 300 or handle_low not in known_handles)
            ]
            candidates_to_hydrate.sort(
                key=lambda s: (upstream_quote_counter[s["username"].lower()] * 1000 + s["likes"]),
                reverse=True,
            )
            for sample in candidates_to_hydrate[: (6 if deep else 3)]:
                try:
                    tw_res = await self.service.get_tweet(sample["tweet_id"], save=True, tags=["radar:upstream_root"])
                    up_tw = TweetRecord(**tw_res["tweet"])
                    _ingest([up_tw], f"L2:quote_upstream(via @{sample['quoted_by']})")
                    await asyncio.sleep(0.12)
                except Exception:
                    continue

        # Score all collected posts & persist newly discovered wild pools
        scored_items: list[dict[str, Any]] = []
        entity_counter: Counter[str] = Counter()

        for tid, tw in collected_by_id.items():
            sig = analyze_tweet_signals(tw, known_handles=known_handles, now_ts=now_ts)
            for ent in sig["entities"]:
                entity_counter[ent] += 1

            origins = sorted(layer_origins.get(tid, set()))
            quoted_cnt = upstream_quote_counter.get((tw.author_username or "").lower(), 0)

            if auto_discover_pools and sig["is_outside_watchlist"]:
                is_worthy_pool = (
                    sig["outlier_ratio"] >= 6.0
                    or (tw.metrics.likes or 0) >= 220
                    or quoted_cnt >= 2
                    or "easter_egg_parenthetical" in sig["signal_tags"]
                    or "github_open_source" in sig["signal_tags"]
                )
                if is_worthy_pool and tw.author_username:
                    reasons: list[str] = []
                    if sig["outlier_ratio"] >= 6.0:
                        reasons.append(f"粉丝撬动比 {sig['outlier_ratio']}x")
                    if quoted_cnt >= 1:
                        reasons.append(f"被 {quoted_cnt} 条热帖引用溯源")
                    if sig["signal_tags"]:
                        reasons.append(",".join(sig["signal_tags"][:2]))
                    pool_rec = self.service.storage.upsert_discovered_pool(
                        username=tw.author_username,
                        display_name=tw.author_name,
                        followers_count=tw.author_followers,
                        market=sig["market"],
                        discovery_reason=" | ".join(reasons) or "全网高赞盲扫破圈命中",
                        sample_tweet_id=tw.tweet_id,
                        sample_tweet_url=tw.url,
                        sample_text=(tw.text or "")[:240],
                        sample_likes=int(tw.metrics.likes or 0),
                        sample_views=int(tw.metrics.views or 0),
                        outlier_ratio=float(sig["outlier_ratio"]),
                        quoted_by_count=quoted_cnt,
                    )
                    newly_discovered_pools.append(pool_rec)

            scored_items.append(
                {
                    "tweet": tw,
                    "signals": sig,
                    "discovery_layers": origins,
                }
            )

        scored_items.sort(key=lambda x: x["signals"]["radar_score"], reverse=True)
        top_slice = scored_items[: max(1, min(limit, 60))]

        # --------------------------------------------------------------------
        # Layer 5: Cross-Lingual Arbitrage Check on Top Upstream Candidates
        # --------------------------------------------------------------------
        arb_budget = (4 if deep else 2) if (check_arbitrage and has_search_auth) else 0
        arb_checked = 0
        final_cards: list[dict[str, Any]] = []

        for item in top_slice:
            tw: TweetRecord = item["tweet"]
            sig = item["signals"]
            arb_info: Optional[dict[str, Any]] = None

            if arb_budget > 0 and arb_checked < arb_budget and sig["market"] in {"en", "jp", "cn"}:
                probe_q = build_arbitrage_probe_query(tw, sig)
                if probe_q:
                    arb_checked += 1
                    cn_v = 0
                    jp_v = 0
                    if target_market in {"both", "cn"}:
                        api_calls_used += 1
                        cn_hits = await self._safe_search(
                            SearchSpec(query=probe_q, lang="zh", since=since_date, exclude_retweets=True, limit=8),
                            warnings,
                            "L5:arb_cn",
                        )
                        cn_v = len([x for x in cn_hits if (x.metrics.likes or 0) >= 15])
                    if target_market in {"both", "jp"}:
                        api_calls_used += 1
                        jp_hits = await self._safe_search(
                            SearchSpec(query=probe_q, lang="ja", since=since_date, exclude_retweets=True, limit=8),
                            warnings,
                            "L5:arb_jp",
                        )
                        jp_v = len([x for x in jp_hits if (x.metrics.likes or 0) >= 15])

                    if target_market == "jp":
                        opp = "JP_BLUE_OCEAN" if jp_v == 0 else "HOT_COMPETITIVE"
                    elif target_market == "cn":
                        opp = "CN_BLUE_OCEAN" if cn_v == 0 else "HOT_COMPETITIVE"
                    elif cn_v == 0 and jp_v == 0:
                        opp = "DUAL_JACKPOT"
                    elif jp_v == 0:
                        opp = "JP_BLUE_OCEAN"
                    elif cn_v == 0:
                        opp = "CN_BLUE_OCEAN"
                    else:
                        opp = "HOT_COMPETITIVE"
                    arb_info = {
                        "probe_query": probe_q,
                        "opportunity_tag": opp,
                        "cn_viral_posts": cn_v if target_market in {"both", "cn"} else None,
                        "jp_viral_posts": jp_v if target_market in {"both", "jp"} else None,
                    }

            pitches = build_dual_market_pitches(tw, sig, arb_info)
            final_cards.append(
                {
                    "radar_score": sig["radar_score"],
                    "discovery_layers": item["discovery_layers"],
                    "is_outside_watchlist": sig["is_outside_watchlist"],
                    "market": sig["market"],
                    "age_hours": sig["age_hours"],
                    "outlier_ratio": sig["outlier_ratio"],
                    "signal_tags": sig["signal_tags"],
                    "easter_eggs": sig["easter_eggs"],
                    "perk_matches": sig["perk_matches"],
                    "model_leak_matches": sig["model_leak_matches"],
                    "github_repos": sig["github_repos"],
                    "arbitrage": arb_info,
                    "dual_account_playbook": pitches,
                    "tweet": tw.compact_dict(),
                }
            )

        emergent_entities = [
            {"entity": k, "mentions": v}
            for k, v in entity_counter.most_common(15)
        ]

        # Deduplicate newly discovered pools summary by username
        dedup_pools: dict[str, dict[str, Any]] = {}
        for p in newly_discovered_pools:
            u = p["username"].lower()
            if u not in dedup_pools or p["outlier_ratio"] > dedup_pools[u]["outlier_ratio"]:
                dedup_pools[u] = p
        top_new_pools = sorted(
            dedup_pools.values(),
            key=lambda x: (x["quoted_by_count"] * 20 + x["outlier_ratio"]),
            reverse=True,
        )[:15]

        outside_cnt = sum(1 for c in final_cards if c["is_outside_watchlist"])

        # Dedicated non-drowned views: guarantee fresh insider scoops & CN/JP blue-ocean picks always surface
        insider_fresh_alerts = [
            {
                "author": f"@{it['tweet'].author_username}",
                "age_hours": it["signals"]["age_hours"],
                "radar_score": it["signals"]["radar_score"],
                "signal_tags": it["signals"]["signal_tags"],
                "easter_eggs": it["signals"]["easter_eggs"],
                "url": it["tweet"].url,
                "text_preview": (it["tweet"].text or "")[:180],
            }
            for it in scored_items
            if not it["signals"]["is_outside_watchlist"]
            and it["signals"]["age_hours"] <= 18.0
            and (
                it["signals"]["easter_eggs"]
                or it["signals"]["perk_matches"]
                or it["signals"]["model_leak_matches"]
                or it["signals"]["github_repos"]
            )
        ][:8]

        jp_top_picks = [
            {
                "url": c["dual_account_playbook"]["recommended_quote_url"],
                "source_author": c["dual_account_playbook"]["recommended_quote_author"],
                "market": c["market"],
                "arbitrage_badge": c["dual_account_playbook"]["arbitrage_badge"],
                "signal_tags": c["signal_tags"],
                "pitch_jp": c["dual_account_playbook"]["pitch_jp"],
            }
            for c in final_cards
            if c["dual_account_playbook"]["arbitrage_badge"] in {"JP_BLUE_OCEAN", "DUAL_JACKPOT"}
            or c["market"] in {"en", "jp"}
        ][:5]

        cn_top_picks = [
            {
                "url": c["dual_account_playbook"]["recommended_quote_url"],
                "source_author": c["dual_account_playbook"]["recommended_quote_author"],
                "market": c["market"],
                "arbitrage_badge": c["dual_account_playbook"]["arbitrage_badge"],
                "signal_tags": c["signal_tags"],
                "pitch_cn": c["dual_account_playbook"]["pitch_cn"],
            }
            for c in final_cards
            if c["dual_account_playbook"]["arbitrage_badge"] in {"CN_BLUE_OCEAN", "DUAL_JACKPOT"}
            or c["market"] in {"en", "jp"}
        ][:5]

        return {
            "ok": True,
            "target_market": target_market,
            "mode": mode,
            "search_requests_used": api_calls_used,
            "layers_executed": sorted(active_layers),
            "total_candidates_evaluated": len(collected_by_id),
            "returned_count": len(final_cards),
            "outside_watchlist_breakouts_in_top": outside_cnt,
            "emergent_entities": emergent_entities,
            "insider_fresh_alerts": insider_fresh_alerts,
            "jp_account_top_picks": jp_top_picks,
            "cn_account_top_picks": cn_top_picks,
            "newly_discovered_wild_pools": top_new_pools,
            "warnings": warnings,
            "cards": final_cards,
        }
